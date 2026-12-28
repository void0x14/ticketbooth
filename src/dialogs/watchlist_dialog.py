# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, preview-first TMDB account sync."""

from locale import gettext as _

from gi.repository import Adw, GLib, Gtk

from .. import shared
from ..providers.local_provider import LocalProvider
from ..providers.tmdb_client import TMDBKeyError
from ..providers.tmdb_provider import TMDBProvider
from ..providers.tmdb_watchlist import Addition


def _button(label, callback, *, primary=False):
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
    if primary:
        button.add_css_class('suggested-action')
    button.connect('clicked', callback)
    return button


def _label(text):
    return Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER)


class WatchlistDialog(Adw.Dialog):
    __gtype_name__ = 'WatchlistDialog'
    PAGE_SIZE = 30

    def __init__(self, window):
        super().__init__(title=_('Sync TMDB Watchlist'), content_width=520, content_height=600)
        self._window = window
        self._account = TMDBProvider.watchlist()
        self._closed = False
        self._job = None
        self._view = Adw.ToolbarView()
        self._view.add_top_bar(Adw.HeaderBar())
        self.set_child(self._view)
        self.connect('closed', self._end)
        self._shutdown = window.app.connect('shutdown', self._end)
        self._welcome()

    def _screen(self, *widgets, center=True):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18,
                      margin_end=18, margin_top=12, margin_bottom=18)
        if center:
            box.set_valign(Gtk.Align.CENTER)
        for widget in widgets:
            box.append(widget)
        self._view.set_content(box)

    def _welcome(self):
        self._screen(
            Gtk.Image(icon_name='view-refresh-symbolic', pixel_size=48),
            _label(_('Connect in your browser to compare your TMDB watchlist with this library.')),
            _label(_('Only titles you choose will be added. Nothing is deleted. Notes and watch history stay here.')),
            _label(_('Closing this dialog ends the connection.')),
            _button(_('Connect to TMDB'), self._authorize, primary=True))

    def _run(self, work, done, message):
        if self._job is not None or self._closed:
            return
        self._account.stop.clear()
        self._status = _label(message)
        self._screen(Gtk.Spinner(spinning=True), self._status)
        self._job = shared.API_EXECUTOR.submit(work)
        self._job.add_done_callback(lambda task: GLib.idle_add(self._finish, task, done))

    def _finish(self, task, done):
        self._job = None
        if self._closed:
            return
        self.set_can_close(True)
        if task.exception() is not None:
            # Do not show raw exceptions: the request URL can contain a session.
            message = _('Could not compare watchlists. Check your connection, API key and browser approval.')
            if isinstance(task.exception(), TMDBKeyError) and not TMDBProvider.get_key().strip():
                message = _('Set your TMDB API key in Preferences, then reconnect.')
            self._screen(_label(message), _button(_('Close'), lambda button: self.close()))
            return
        done(task.result())

    def _authorize(self, button):
        self._run(self._account.authorize, self._open_browser, _('Connecting to TMDB…'))

    def _open_browser(self, url):
        Gtk.UriLauncher.new(url).launch(self._window, None, self._browser_ready)

    def _browser_ready(self, launcher, result):
        if self._closed:
            return
        try:
            launcher.launch_finish(result)
        except GLib.Error:
            self._screen(_label(_('Could not open your browser.')),
                         _button(_('Try Again'), self._authorize))
            return
        self._screen(
            _label(_('Approve Ticket Booth on TMDB, then return here. No changes will be made yet.')),
            _button(_('I Approved Access'), self._connect, primary=True))

    def _connect(self, button):
        self._run(self._account.connect, self._compare, _('Connecting to TMDB…'))

    def _compare(self, unused):
        self._run(lambda: self._account.preview(shared.db), self._preview,
                  _('Comparing both watchlists…'))

    def _preview(self, additions: list[Addition]):
        self._changes = additions
        self._who = _label(_('TMDB account: %s') % self._account.username)
        if not additions:
            self._screen(self._who, _label(_('No missing titles to add.')),
                         _button(_('Close'), lambda button: self.close()))
            return
        incoming = sum(item.destination == 'local' for item in additions)
        self._direction = Gtk.DropDown.new_from_strings([
            _('Add to Ticket Booth (%d)') % incoming,
            _('Add to TMDB (%d)') % (len(additions) - incoming),
        ])
        self._direction.set_selected(0 if incoming else 1)
        self._direction.connect('notify::selected', self._switch)
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._list.add_css_class('boxed-list')
        self._scroll = Gtk.ScrolledWindow(child=self._list, vexpand=True,
                                          hscrollbar_policy=Gtk.PolicyType.NEVER)
        self._back = _button(_('Previous'), lambda button: self._page(self._offset - self.PAGE_SIZE))
        self._next = _button(_('Next'), lambda button: self._page(self._offset + self.PAGE_SIZE))
        self._range = _label('')
        controls = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        for widget in (self._back, self._range, self._next):
            controls.append(widget)
        self._select = _button(_('Select All'), self._toggle_all)
        self._apply = _button('', self._apply_selection, primary=True)
        # The account and direction controls stay above the scrollable list.
        self._screen(self._who, self._direction,
                     _label(_('Only missing titles are shown. Manual and watched titles are not sent to TMDB.')),
                     self._select, self._scroll, controls, self._apply, center=False)
        self._switch()

    def _switch(self, *_args):
        self._destination = 'tmdb' if self._direction.get_selected() else 'local'
        self._choices = [item for item in self._changes if item.destination == self._destination]
        self._selected = set()
        self._page(0)

    def _page(self, offset):
        self._offset = offset
        total = len(self._choices)
        end = min(offset + self.PAGE_SIZE, total)
        self._list.remove_all()
        for item in self._choices[offset:end]:
            check = Gtk.CheckButton(active=item in self._selected, valign=Gtk.Align.CENTER)
            check.connect('toggled', self._toggle, item)
            kind = _('Movie') if item.source.kind == 'movie' else _('Series')
            row = Adw.ActionRow(title=item.title, title_lines=2, use_markup=False,
                                subtitle=f'{kind} · TMDB {item.source.external_id}')
            row.add_prefix(check)
            row.set_activatable_widget(check)
            self._list.append(row)
        self._back.set_sensitive(offset > 0)
        self._next.set_sensitive(end < total)
        self._range.set_text(f'{offset + 1}–{end} / {total}' if total else '0')
        self._scroll.get_vadjustment().set_value(0)
        self._selection_changed()

    def _toggle(self, button, item):
        if button.get_active():
            self._selected.add(item)
        else:
            self._selected.discard(item)
        self._selection_changed()

    def _toggle_all(self, button):
        self._selected = set() if len(self._selected) == len(self._choices) else set(self._choices)
        self._page(self._offset)

    def _selection_changed(self):
        self._select.set_sensitive(bool(self._choices))
        self._select.set_label(_('Clear Selection') if len(self._selected) == len(self._choices)
                               else _('Select All'))
        self._apply.set_sensitive(bool(self._selected))
        label = _('Add %d to TMDB') if self._destination == 'tmdb' else _('Add %d to Ticket Booth')
        self._apply.set_label(label % len(self._selected))

    def _apply_selection(self, button):
        chosen = [item for item in self._choices if item in self._selected]
        if not chosen:
            return
        self.set_can_close(False)
        self._run(lambda: self._sync(chosen), self._result, _('Checking for changes…'))
        self._view.get_content().append(_button(_('Stop'), self._stop))

    def _stop(self, button):
        button.set_sensitive(False)
        self._account.stop.set()
        self._status.set_text(_('Stopping…'))

    def _progress(self, message):
        if not self._closed and not self._account.stop.is_set():
            self._status.set_text(message)

    def _sync(self, chosen):
        # Refresh the remote lists once. The provider rechecks each outgoing
        # title against the approved local snapshot immediately before sending.
        skipped = []
        confirmed = 0
        try:
            pending = set(self._account.preview(shared.db))
        except ConnectionError:
            if self._account.stop.is_set():
                return _('Stopped. Confirmed additions: %d.') % confirmed, skipped
            raise
        for index, item in enumerate(chosen):
            if self._account.stop.is_set():
                return _('Stopped. Confirmed additions: %d.') % confirmed, skipped
            GLib.idle_add(self._progress, f'{index + 1} / {len(chosen)} · {item.title}')
            try:
                if item not in pending or not self._account.add(item, shared.db, LocalProvider.add_content):
                    skipped.append(item)
                    continue
                confirmed += 1
            except Exception:
                # A network failure may hide a successful POST. Compare again
                # instead of automatically repeating account writes.
                message = _('Confirmed additions: %(count)d. Could not confirm “%(title)s”.') % {
                    'count': confirmed, 'title': item.title}
                return message, skipped
        return _('Confirmed additions: %d.') % confirmed, skipped

    def _result(self, result):
        message, skipped = result
        if self._destination == 'local':
            self._window.activate_action('win.refresh', None)
        widgets = [_label(message)]
        if skipped:
            widgets.append(_label(_('Skipped after the lists changed: %d') % len(skipped)))
            labels = []
            for item in skipped:
                kind = _('Movie') if item.source.kind == 'movie' else _('Series')
                labels.append(f'{item.title} · {kind} · TMDB {item.source.external_id}')
            widgets.append(Gtk.ScrolledWindow(
                child=_label('\n'.join(labels)), min_content_height=64, max_content_height=220,
                propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self._screen(*widgets, _button(_('Compare Again'), self._compare, primary=True),
                     _button(_('Close'), lambda button: self.close()))

    def _end(self, widget):
        if self._closed:
            return
        self._closed = True
        self._window.app.disconnect(self._shutdown)
        self._account.stop.set()
        # Serialize logout after any outstanding session exchange.
        if self._job is not None:
            self._job.add_done_callback(lambda task: self._revoke())
        else:
            self._revoke()

    def _revoke(self):
        task = shared.API_EXECUTOR.submit(self._account.disconnect)
        task.add_done_callback(lambda future: GLib.idle_add(self._revoked, future))

    def _revoked(self, task):
        if task.exception() is not None and self._window.get_mapped():
            alert = Adw.AlertDialog.new(_('Check Your TMDB Account'),
                                        _('The session was forgotten locally, but TMDB did not confirm sign-out. Revoke access in your TMDB settings.'))
            alert.add_response('close', _('Close'))
            alert.present(self._window)
