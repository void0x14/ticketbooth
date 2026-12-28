# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from locale import gettext as _

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .. import shared  # type: ignore
from ..models.movie_model import MovieModel
from ..providers.local_provider import LocalProvider as local


@Gtk.Template(resource_path=shared.PREFIX + '/ui/views/db_update_view.ui')
class DbUpdateView(Adw.Bin):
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

    __gtype_name__ = 'DbUpdateView'

    _progress_bar = Gtk.Template.Child()
    _update_progress_page = Gtk.Template.Child()
    _notification_question = Gtk.Template.Child()
    _activate_btn = Gtk.Template.Child()
    _deactivate_btn = Gtk.Template.Child()
    _carousel = Gtk.Template.Child()
    _offline_btn = Gtk.Template.Child()
    _retry_check_btn = Gtk.Template.Child()

    __gsignals__ = {
        'exit': (GObject.SIGNAL_RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self._notification_prompt = self._notification_question.get_description()
        self._cancellable = Gio.Cancellable()
        self.connect('unmap', self._cancel_update)

    @Gtk.Template.Callback('_on_map')
    def _on_map(self, widget) -> None:
        # Local schema changes are needed even if online metadata is skipped.
        local.update_movies_table()
        local.update_series_table()
        if shared.network_settings.get_boolean('offline-mode'):
            # The parent connects the exit signal after making this view visible.
            GLib.idle_add(self.emit, 'exit')
            return

        self._cancellable = Gio.Cancellable()
        token = self._cancellable
        task = shared.API_EXECUTOR.submit(self._fetch_data_from_tmdb, token)
        task.add_done_callback(lambda result: GLib.idle_add(self._update_done, token, result))

    def _cancel_update(self, widget) -> None:
        self._cancellable.cancel()

    @Gtk.Template.Callback('_on_offline_btn_clicked')
    def _on_offline_btn_clicked(self, widget) -> None:
        self._cancel_update(widget)
        shared.set_offline_mode(True, temporary=True)
        shared.schema.set_boolean('db-needs-update', self._retry_check_btn.get_active())
        self.emit('exit')

    def _fetch_data_from_tmdb(self, token: Gio.Cancellable) -> tuple[int, int] | None:
        """Only metadata and database work belongs on the worker thread."""
        titles = [item for item in local.get_all_movies() if item.source is not None]
        titles.extend(item for item in local.get_all_series() if item.source is not None)
        missing = 0
        for index, item in enumerate(titles, 1):
            if token.is_cancelled():
                return
            updated = local.fetch_refresh(item.source)
            if token.is_cancelled():
                return
            if updated is None:
                missing += 1
            elif isinstance(item, MovieModel):
                local.update_movie(item, updated)
                local.set_soon_release_status(item.id, updated.soon_release, movie=True)
            else:
                local.update_series(item, updated)
            GLib.idle_add(self._show_progress, token, index / len(titles))
        return len(titles) - missing, missing

    def _show_progress(self, token, fraction) -> None:
        if token is self._cancellable and not token.is_cancelled():
            self._progress_bar.set_fraction(fraction)

    def _update_done(self, token, task) -> None:
        if token is not self._cancellable or token.is_cancelled():
            return
        if task.exception() is not None:
            logging.warning('Watchlist refresh failed: %s', task.exception())
            self._update_progress_page.set_title(_('Could Not Update Watchlist'))
            self._update_progress_page.set_description(
                _('Continue offline. You can retry the update the next time you open Ticket Booth.'))
            return
        self._progress_bar.set_fraction(1)
        updated, missing = task.result()
        description = self._notification_prompt
        if missing:
            summary = _('Updated: %(updated)d · Kept locally (not found on TMDB): %(missing)d') % {
                'updated': updated, 'missing': missing,
            }
            description = f'{summary}\n\n{description}'
        self._notification_question.set_description(description)
        self._carousel.scroll_to(self._notification_question, True)

    @Gtk.Template.Callback('_on_deactivate_btn_clicked')
    def _on_btn_deactivate_clicked(self, user_data: object | None) -> None:
        """
        Callback for "clicked" signal.
        Sets all activate_notification to false in local db and exits carousel

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """
        local.reset_activate_notification()
        shared.schema.set_boolean('db-needs-update', False)
        logging.debug(f'db update dialog: confim, deactivate notifications')
        self.emit('exit')

    @Gtk.Template.Callback('_on_activate_btn_clicked')
    def _on_btn_activate_clicked(self, user_data: object | None) -> None:
        """
        Callback for "clicked" signal.
        Exits carousel.

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """
        shared.schema.set_boolean('db-needs-update', False)
        self.emit('exit')
