# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import locale
import logging
from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .. import shared  # type: ignore
from ..providers.local_provider import LocalProvider as local
from ..providers.tmdb_client import TMDBKeyError


@Gtk.Template(resource_path=shared.PREFIX + '/ui/views/first_run_view.ui')
class FirstRunView(Adw.Bin):
    """
    This class represents the initial setup the app needs to offer full fuctionality.

    Properties:
        None

    Methods:
        None

    Signals:
        exit: emited when the view has completed its operations, either the required data was successfully downloaded \
              or the user requested "offline mode"
    """

    __gtype_name__ = 'FirstRunView'

    _spinner = Gtk.Template.Child()
    _heading_lbl = Gtk.Template.Child()
    _status_lbl = Gtk.Template.Child()
    _retry_btn = Gtk.Template.Child()
    _offline_btn = Gtk.Template.Child()
    _retry_check_btn = Gtk.Template.Child()

    __gsignals__ = {
        'exit': (GObject.SIGNAL_RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self._request = None
        self._monitor = Gio.NetworkMonitor.get_default()
        self._handler = None
        self.connect('unmap', self._cancel_setup)

    @Gtk.Template.Callback('_on_map')
    def _on_map(self, widget) -> None:
        for path in (shared.background_dir, shared.poster_dir, shared.series_dir):
            path.mkdir(parents=True, exist_ok=True)
        local.create_tables()
        language = (locale.getlocale()[0] or 'en')[:2].lower()
        shared.schema.set_string('tmdb-lang', language)

        # Let the user skip setup even when DNS or the provider is slow.
        self._offline_btn.set_visible(True)
        self._retry_check_btn.set_visible(True)
        self._handler = self._monitor.connect('network-changed', self._network_changed)
        self._download_languages()

    def _network_changed(self, monitor, available) -> None:
        if available and self._retry_btn.get_visible():
            self._download_languages()

    @Gtk.Template.Callback('_download_languages')
    def _download_languages(self, widget=None) -> None:
        if self._handler is None or self._request is not None:
            return
        self._retry_btn.set_visible(False)
        self._spinner.set_visible(True)
        self._heading_lbl.set_label(_('Getting things ready…'))
        self._status_lbl.set_label(_('Downloading data'))
        self._request = shared.API_EXECUTOR.submit(local.update_languages)
        self._request.add_done_callback(lambda task: GLib.idle_add(self._setup_done, task))

    def _setup_done(self, task) -> None:
        if self._request is not task:
            return
        self._request = None
        try:
            task.result()
        except Exception as error:
            logging.warning('Initial language download failed: %s', error)
            self._spinner.set_visible(False)
            if isinstance(error, TMDBKeyError):
                self._heading_lbl.set_label(_('TMDB API Key Missing or Invalid'))
                self._status_lbl.set_label(
                    _('Continue offline, then set your key in Preferences and select Complete Setup.'))
            else:
                self._heading_lbl.set_label(_('Could Not Download Languages'))
                self._status_lbl.set_label(_('Try again or continue offline.'))
                self._retry_btn.set_visible(True)
            return
        self._cancel_setup()
        shared.schema.set_boolean('first-run', False)
        shared.schema.set_boolean('offline-mode', False)
        shared.schema.set_boolean('onboard-complete', True)
        self.emit('exit')

    def _cancel_setup(self, widget=None) -> None:
        if self._handler is not None:
            self._monitor.disconnect(self._handler)
            self._handler = None
        if self._request is not None:
            self._request.cancel()
            self._request = None

    @Gtk.Template.Callback('_on_offline_btn_clicked')
    def _on_offline_btn_clicked(self, widget) -> None:
        if self._handler is None:
            return
        self._cancel_setup()
        shared.schema.set_boolean('offline-mode', True)
        shared.schema.set_boolean('first-run', self._retry_check_btn.get_active())
        self.emit('exit')
