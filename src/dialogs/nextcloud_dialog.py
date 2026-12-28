# SPDX-License-Identifier: GPL-3.0-or-later
"""Review a one-shot, opt-in WebDAV synchronization before making changes."""

from http.client import HTTPException
from locale import gettext as _

from gi.repository import Adw, GLib, Gtk

from .. import shared
from ..providers.library_compare import SyncConflict
from ..providers.nextcloud import NextcloudSync, RemoteChanged, UnsupportedServer, WebDAV, WebDAVError


class NextcloudDialog(Adw.Dialog):
    def __init__(self, window):
        super().__init__(title=_('Nextcloud Sync'), content_width=460, content_height=540)
        self.window = window
        self.sync = None
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        page = Adw.PreferencesPage()
        view.set_content(page)
        self.account = Adw.PreferencesGroup(
            description=_('Paste the HTTPS WebDAV address from Nextcloud Files. '
                          'Use an app password. Login details are not saved.'))
        self.folder = Adw.EntryRow(title=_('WebDAV folder URL'))
        self.user = Adw.EntryRow(title=_('Username'))
        self.password = Adw.PasswordEntryRow(title=_('App password'))
        for entry in (self.folder, self.user, self.password):
            self.account.add(entry)
        page.add(self.account)
        review = Adw.PreferencesGroup()
        self.status = Gtk.Label(wrap=True, xalign=0, label=_(
            'Preview reads TicketBooth.zip without uploading anything. '
            'This ZIP includes private notes, watch history and artwork. It is not encrypted.'))
        review.add(self.status)
        self.spinner = Gtk.Spinner(visible=False)
        review.add(self.spinner)
        self.action = Gtk.Button(label=_('Preview Changes'), margin_top=16)
        self.action.add_css_class('suggested-action')
        self.action.add_css_class('pill')
        self.action.connect('clicked', self._start)
        review.add(self.action)
        page.add(review)
        self.connect('closed', self._cleanup)

    def _cleanup(self, *_):
        self.password.set_text('')
        if self.sync:
            self.sync.close()
            self.sync = None

    def _busy(self, busy):
        self.set_can_close(not busy)
        self.action.set_sensitive(not busy)
        self.spinner.set_visible(busy)
        self.spinner.set_spinning(busy)

    def _start(self, _button):
        if shared.network_settings.get_boolean('offline-mode'):
            self.status.set_text(_('Turn off offline mode to sync.'))
            return
        preview = self.sync is None
        if preview:
            try:
                client = WebDAV(self.folder.get_text().strip(), self.user.get_text().strip(),
                                self.password.get_text())
                self.sync = NextcloudSync(client, shared.data_dir, shared.PREFIX,
                                          state=shared.location.default / 'nextcloud',
                                          identity=shared.library_identity)
            except ValueError:
                self.status.set_text(_('Enter an HTTPS folder URL, username and app password. '
                                       'Do not put credentials or a query in the URL.'))
                return
            except OSError:
                self.status.set_text(_('Could not prepare a temporary folder. Check free space.'))
                return
            self.password.set_text('')
            self.account.set_sensitive(False)
            self.status.set_text(_('Comparing libraries…'))
            operation = self.sync.preview
        else:
            self.status.set_text(_('Syncing libraries…'))
            operation = self.sync.commit
        self._busy(True)
        future = shared.API_EXECUTOR.submit(operation)
        future.add_done_callback(lambda result: GLib.idle_add(self._finish, result, preview))

    def _finish(self, result, preview):
        self._busy(False)
        try:
            result.result()
        except UnsupportedServer:
            message = _('This folder does not advertise the required Nextcloud WebDAV features. '
                        'Use the direct address from Nextcloud Files.')
        except RemoteChanged:
            message = _('The Nextcloud file changed, is locked or has no strong ETag. '
                        'Preview again before syncing.')
        except SyncConflict as error:
            if error.title:
                field = _('notes') if error.field == 'notes' else _('watch status')
                message = _('Conflict in %(field)s for “%(title)s”. Reconcile this on both devices, '
                            'then preview again.') % {'title': error.title, 'field': field}
            else:
                message = _('The library changed. Preview again before syncing.')
        except WebDAVError as error:
            message = _('WebDAV returned HTTP %d. Check the folder, username and app password.') % error.args[0]
        except (ConnectionError, TimeoutError, HTTPException):
            message = _('Connection interrupted. Preview again to check the server copy.')
        except Exception:
            # Exceptions can include credentials, filenames or private metadata.
            message = _('Sync could not finish. Check the HTTPS connection, ZIP format and free space. '
                        'Preview again before retrying.')
        else:
            if preview:
                self._show_preview()
                return
            self.window.activate_action('win.refresh', None)
            self.status.set_text(_('Sync complete.'))
            self.action.set_visible(False)
            self._cleanup()
            return
        self._cleanup()
        self.account.set_sensitive(True)
        self.status.set_text(message)
        self.action.set_label(_('Preview Changes'))

    def _show_preview(self):
        send, receive = self.sync.send, self.sync.receive
        counts = _('This device receives: titles %(titles)d, edits %(edits)d') % {
            'titles': len(receive.additions), 'edits': len(receive.updates)}
        counts += '\n' + _('Nextcloud receives: titles %(titles)d, edits %(edits)d') % {
            'titles': len(send.additions), 'edits': len(send.updates)}
        if self.sync.etag is None:
            action = _('Create TicketBooth.zip')
        elif self.sync.upload:
            action = _('Apply and Upload')
        elif receive.additions or receive.updates:
            action = _('Apply to This Device')
        else:
            action = _('Save Shared Version')
        self.status.set_text(counts + '\n\n' + _(
            'Missing titles are copied back, not deleted. For existing titles, only notes, '
            'movie watch status and TMDB episode progress sync.'))
        self.action.set_label(action)
