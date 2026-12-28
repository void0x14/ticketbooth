# SPDX-License-Identifier: GPL-3.0-or-later
"""Foreground, opt-in watch sync. Opening this dialog never contacts Trakt."""

from gettext import gettext as _
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from .. import shared
from ..providers import trakt_sync
from ..providers.trakt_client import TraktClient, TraktError


class TraktDialog(Adw.Dialog):
    def __init__(self):
        super().__init__(title=_('Trakt Watch History'), content_width=560, content_height=580)
        self._client = self._file = self._plan = self._task = None
        self._closed = False
        self.connect('closed', self._close)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_start=18, margin_end=18, margin_top=12, margin_bottom=18)
        view.set_content(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))

        self._setup = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.append(self._setup)
        online = Adw.PreferencesGroup(title=_('Connect for this session'),
                                     description=_('Approve access on Trakt to read your history. '
                                                   'Nothing is sent to your history until you choose Send. '
                                                   'Closing this dialog forgets the token.'))
        self._id = Adw.EntryRow(title=_('Trakt Client ID (not the secret)'))
        online.add(self._id)
        self._setup.append(online)
        register = Gtk.LinkButton.new_with_label('https://app.trakt.tv/settings/apps',
                                                 _('Get a client ID on Trakt'))
        self._setup.append(register)
        connect = Gtk.Button(label=_('Connect to Trakt'))
        connect.connect('clicked', self._connect)
        self._setup.append(connect)
        if shared.network_settings.get_boolean('offline-mode'):
            online.set_sensitive(False)
            register.set_visible(False)
            connect.set_sensitive(False)
            connect.set_label(_('Offline mode is on'))
        load = Gtk.Button(label=_('Open Trakt history JSON instead…'))
        load.connect('clicked', self._open)
        self._setup.append(load)

        self._status = Gtk.Label(wrap=True, xalign=0, selectable=True)
        body.append(self._status)
        self._activate = Gtk.LinkButton(visible=False)
        body.append(self._activate)
        self._review = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, visible=False)
        body.append(self._review)
        self._summary = Gtk.Label(wrap=True, xalign=0)
        self._review.append(self._summary)
        self._rows = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                  top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
        self._review.append(Gtk.ScrolledWindow(child=self._rows, min_content_height=190,
                                              hscrollbar_policy=Gtk.PolicyType.NEVER))
        self._receive = Gtk.Button()
        self._receive.connect('clicked', self._confirm, False)
        self._review.append(self._receive)
        self._send = Gtk.Button()
        self._send.connect('clicked', self._confirm, True)
        self._review.append(self._send)
        self._refresh = Gtk.Button(label=_('Refresh comparison'), visible=False)
        self._refresh.connect('clicked', self._compare)
        body.append(self._refresh)
        body.append(Gtk.Label(wrap=True, xalign=0, label=_(
            'Only matching TMDB IDs count. Manual entries, notes, existing watches and '
            'unmatched items stay as they are. No titles are added or removed.')))

    def _close(self, dialog):
        self._closed = True
        if self._client:
            self._client.disconnect()
        if self._task:
            self._task.cancel()

    def _open(self, button):
        chooser = Gtk.FileDialog(title=_('Open Trakt history JSON'))
        chooser.open(self.get_root(), None, self._selected)

    def _selected(self, chooser, result):
        try:
            path = chooser.open_finish(result).get_path()
        except GLib.Error:
            return
        if not path or self._closed:
            return
        self._file = Path(path)
        self._compare()

    def _connect(self, button):
        if shared.network_settings.get_boolean('offline-mode'):
            self._status.set_text(_('Offline mode is on'))
            return
        try:
            self._client = TraktClient(self._id.get_text().strip(), shared.VERSION)
        except TraktError as error:
            self._status.set_text(str(error))
            return
        self._run(_('Connecting…'), lambda: self._client.connect(
            lambda url, code: GLib.idle_add(self._show_code, url, code)), self._compare)

    def _show_code(self, url, code):
        if not self._closed:
            self._status.set_text(_('Enter this code on Trakt: %s') % code)
            self._activate.set_uri(url)
            self._activate.set_label(url)
            self._activate.set_visible(True)

    def _run(self, message, work, done, writing=False):
        self._setup.set_visible(False)
        self._review.set_visible(False)
        self._refresh.set_visible(False)
        self._status.set_text(message)
        self.set_can_close(not writing)
        self._task = shared.API_EXECUTOR.submit(work)
        self._task.add_done_callback(lambda task: GLib.idle_add(self._finish, task, done))

    def _finish(self, task, done):
        if self._closed:
            return
        self._task = None
        self.set_can_close(True)
        self._activate.set_visible(False)
        try:
            result = task.result()
        except Exception as error:
            if self._client:
                self._client.disconnect()
            self._client = self._file = self._plan = None
            self._status.set_text(str(error) if isinstance(error, TraktError)
                                  else _('Could not compare or save progress. Check the library and try again.'))
            self._setup.set_visible(True)
            return
        done(result)

    def _events(self):
        if self._file:
            return trakt_sync.read_history(self._file)
        if shared.network_settings.get_boolean('offline-mode'):
            raise TraktError(_('Offline mode is on'))
        return self._client.history()

    def _compare(self, *args):
        self._run(_('Reading watch history…'), lambda: trakt_sync.preview(shared.db, self._events()),
                  self._display)

    def _display(self, plan):
        self._plan = plan
        self._status.set_text(_('File preview · No network requests') if self._file
                              else _('Trakt preview · No changes yet'))
        self._summary.set_text(_('Already watched: %(same)d · Outside library: %(other)d · '
                                 'Missing IDs: %(missing)d') %
                               dict(same=plan.unchanged, other=plan.unmatched, missing=plan.excluded))
        lines = []
        if plan.incoming:
            lines.extend([_('Mark watched here'), *plan.incoming.values(), ''])
        batch = list(plan.outgoing.values())[:100] if self._client else []
        if batch:
            lines.extend([_('Send to Trakt (next batch)'), *batch, ''])
        if plan.not_aired:
            lines.extend([_('Skipped: episodes not yet aired'), *plan.not_aired, ''])
        if plan.conflicts:
            lines.extend([_('Skipped: conflicting or incomplete IDs'), *plan.conflicts])
        self._rows.get_buffer().set_text('\n'.join(lines) or _('No matching changes.'))
        self._receive.set_visible(bool(plan.incoming))
        self._receive.set_label(_('Mark watched here (%d)') % len(plan.incoming))
        self._send.set_visible(bool(batch))
        self._send.set_label(_('Send to Trakt (%d)') % len(batch))
        self._review.set_visible(True)
        self._refresh.set_visible(True)

    def _confirm(self, button, sending):
        detail = (_('This adds the listed TMDB IDs to your Trakt history without dates. '
                    'Trakt may remove watched items from your watchlist. No notes are sent.')
                  if sending else _('This marks only the listed matches as watched in Ticket Booth. '
                                     'It does not send your progress to Trakt.'))
        dialog = Adw.AlertDialog.new(button.get_label(), detail)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('apply', _('Send') if sending else _('Mark Watched'))
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self._apply, sending)
        dialog.present(self)

    def _apply(self, dialog, response, sending):
        if response != 'apply' or self._task or self._closed:
            return
        if sending:
            if shared.network_settings.get_boolean('offline-mode'):
                self._status.set_text(_('Offline mode is on'))
                return
            work = lambda: trakt_sync.send(shared.db, self._client, self._plan)
        else:
            work = lambda: trakt_sync.receive(shared.db, self._events(), self._plan)
        self._run(_('Rechecking the comparison and saving…'), work, self._saved, writing=True)

    def _saved(self, result):
        if isinstance(result, int):
            self._status.set_text(_('Plays added to Trakt: %d') % result)
        else:
            self._status.set_text(_('Marked watched here: %d') % len(result.incoming))
            self.activate_action('win.refresh', None)
        self._plan = None
        self._refresh.set_visible(True)
