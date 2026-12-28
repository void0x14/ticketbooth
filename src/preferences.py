# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import sqlite3
from gettext import gettext as _
from gettext import pgettext as C_
from pathlib import Path

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from . import shared  # type: ignore
from .background_queue import ActivityType, BackgroundActivity, BackgroundQueue
from .providers import images
from .providers.local_provider import LocalProvider as local
from .providers.tmdb_provider import TMDBProvider as tmdb
from .search_links import search_host


@Gtk.Template(resource_path=shared.PREFIX + '/ui/preferences.ui')
class PreferencesDialog(Adw.PreferencesDialog):
    __gtype_name__ = 'PreferencesDialog'

    _download_group = Gtk.Template.Child()
    _download_row = Gtk.Template.Child()
    _check_own_key_button = Gtk.Template.Child()
    _language_comborow = Gtk.Template.Child()
    _language_model = Gtk.Template.Child()
    _update_freq_comborow = Gtk.Template.Child()
    _offline_group = Gtk.Template.Child()
    _offline_switch = Gtk.Template.Child()
    _tmdb_group = Gtk.Template.Child()
    _use_own_key_switch = Gtk.Template.Child()
    _own_key_entryrow = Gtk.Template.Child()
    _housekeeping_group = Gtk.Template.Child()
    _exit_cache_switch = Gtk.Template.Child()
    _cache_row = Gtk.Template.Child()
    _data_row = Gtk.Template.Child()
    _search_links_group = Gtk.Template.Child()
    _library_row = Gtk.Template.Child()
    _default_row = Gtk.Template.Child()

    def __init__(self):
        super().__init__()
        self._languages = []
        self._download = None
        self._key_check = None
        self.connect('closed', self._cancel_requests)
        self.language_change_handler = self._language_comborow.connect(
            'notify::selected', self._on_language_changed)
        self._update_freq_comborow.connect(
            'notify::selected', self._on_freq_changed)

        shared.schema.bind('onboard-complete', self._offline_group,
                           'sensitive', Gio.SettingsBindFlags.DEFAULT)
        shared.schema.bind('onboard-complete', self._download_group,
                           'visible', Gio.SettingsBindFlags.INVERT_BOOLEAN)
        # A valid key may be needed to complete setup in the first place.
        for row in (self._language_comborow, self._update_freq_comborow):
            shared.schema.bind('onboard-complete', row, 'sensitive', Gio.SettingsBindFlags.GET)

        shared.network_settings.bind('offline-mode', self._offline_switch,
                                     'active', Gio.SettingsBindFlags.GET)
        shared.schema.bind('use-own-tmdb-key', self._use_own_key_switch,
                           'active', Gio.SettingsBindFlags.DEFAULT)
        shared.schema.bind('exit-remove-cache', self._exit_cache_switch,
                           'active', Gio.SettingsBindFlags.DEFAULT)

        self._offline_switch.connect('notify::active',
                                     lambda row, _: shared.set_offline_mode(row.get_active()))
        self._exit_cache_switch.connect('notify::active', lambda pspec, user_data: logging.debug(
            f'Toggled clear cache on exit: {self._exit_cache_switch.get_active()}'))
        for template in shared.schema.get_strv('search-links'):
            self._add_search_row(template)
        self._show_location()

    def _show_location(self) -> None:
        folder, identity = shared.location.selected()
        text = str(shared.data_dir)
        if folder != shared.data_dir:
            text += '\n' + _('After restart: {folder}').format(folder=folder)
        self._library_row.set_subtitle(text)
        self._default_row.set_visible(identity is not None)

    @Gtk.Template.Callback()
    def _on_library_choose(self, _row):
        dialog = Gtk.FileDialog(title=_('Choose an Empty Folder or a Ticket Booth Library'))
        dialog.select_folder(self.get_root(), None, self._on_folder_selected)

    def _on_folder_selected(self, dialog, result):
        try:
            path = dialog.select_folder_finish(result).get_path()
            if not path:
                raise ValueError('Expected a local path')
            folder = Path(path).resolve(strict=True)
            if folder == shared.location.default.resolve():
                self._on_library_reset(None)
                return
            create = not any(folder.iterdir())
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._location_error()
            return
        except (ValueError, OSError):
            self._location_error()
            return
        heading = _('Create a Separate Library?') if create else _('Open This Library?')
        action = _('Create') if create else _('Open')
        body = (_('The new library starts empty. Use Export and Import to copy titles.')
                if create else _('Choose only a library you trust. Your libraries will not be merged.'))
        body += '\n\n' + _('Restart to switch. Close Ticket Booth before syncing this folder. '
                            'Never edit a synced library on two devices at once.')
        confirm = Adw.AlertDialog.new(heading, body)
        confirm.add_response('cancel', C_('alert dialog action', '_Cancel'))
        confirm.add_response('select', action)
        confirm.set_close_response('cancel')
        confirm.choose(self, None, self._confirm_location, (folder, create))

    def _confirm_location(self, dialog, result, selection):
        if dialog.choose_finish(result) != 'select':
            return
        folder, create = selection
        try:
            shared.location.select(folder, create=create, current=shared.data_dir)
            self._show_location()
        except (OSError, sqlite3.Error, ValueError) as error:
            logging.warning('Cannot select library: %s', error)
            self._location_error()

    @Gtk.Template.Callback()
    def _on_library_reset(self, _row):
        try:
            shared.location.reset()
            self._show_location()
        except OSError:
            self._location_error()

    def _location_error(self):
        self.add_toast(Adw.Toast.new(_('Choose an empty writable folder or an available Ticket Booth library.')))

    @Gtk.Template.Callback()
    def _on_add_search_link(self, entry: Adw.EntryRow) -> None:
        template = entry.get_text().strip()
        host = search_host(template)
        if not host:
            self.add_toast(Adw.Toast.new(_('Use HTTPS with {title} in a query value.')))
            return
        templates = shared.schema.get_strv('search-links')
        if any(search_host(item) == host for item in templates):
            self.add_toast(Adw.Toast.new(_('A search link for this site already exists.')))
            return
        if not shared.schema.set_strv('search-links', [*templates, template]):
            self.add_toast(Adw.Toast.new(_('Could not save search links.')))
            return
        self._add_search_row(template)
        entry.set_text('')

    @Gtk.Template.Callback()
    def _on_trakt(self, row):
        from .dialogs.trakt_dialog import TraktDialog

        TraktDialog().present(self)

    def _add_search_row(self, template: str) -> None:
        row = Adw.ActionRow(title=search_host(template) or _('Invalid search link'),
                            subtitle=template, subtitle_lines=1, use_markup=False)
        remove = Gtk.Button(icon_name='user-trash-symbolic', valign=Gtk.Align.CENTER,
                            tooltip_text=_('Remove search link'))
        remove.add_css_class('flat')
        remove.connect('clicked', self._remove_search_link, row, template)
        row.add_suffix(remove)
        self._search_links_group.add(row)

    def _remove_search_link(self, button, row, template: str) -> None:
        templates = shared.schema.get_strv('search-links')
        if template in templates:
            templates.remove(template)
        if not shared.schema.set_strv('search-links', templates):
            self.add_toast(Adw.Toast.new(_('Could not save search links.')))
            return
        self._search_links_group.remove(row)

    @Gtk.Template.Callback('_on_map')
    def _on_map(self, user_data: object | None) -> None:
        """
        Callback for the "map" signal.
        Populates dropdowns and checks if an automatic update of the content is due.

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """

        if shared.schema.get_boolean('onboard-complete'):
            self._setup_languages()

        # Update frequency dropdown
        match shared.schema.get_string('update-freq'):
            case 'never':
                self._update_freq_comborow.set_selected(0)
            case 'day':
                self._update_freq_comborow.set_selected(1)
            case 'week':
                self._update_freq_comborow.set_selected(2)
            case 'month':
                self._update_freq_comborow.set_selected(3)

        self._own_key_entryrow.set_text(
            shared.schema.get_string('own-tmdb-key'))

        # Update occupied space
        self._update_occupied_space()

    def _setup_languages(self):
        languages = [item for item in local.get_all_languages() if item.iso_name != 'xx']
        self._languages = [item.iso_name for item in languages]
        names = [item.name for item in languages]
        selected = shared.schema.get_string('tmdb-lang')
        if selected not in self._languages:
            selected = 'en'
        index = self._languages.index(selected) if selected in self._languages else 0
        self._language_comborow.handler_block(self.language_change_handler)
        try:
            self._language_model.splice(0, self._language_model.get_n_items(), names)
            self._language_comborow.set_selected(index)
        finally:
            self._language_comborow.handler_unblock(self.language_change_handler)

    def _on_language_changed(self, row, pspec) -> None:
        index = row.get_selected()
        if index < len(self._languages):
            shared.schema.set_string('tmdb-lang', self._languages[index])

    def _on_freq_changed(self, pspec, user_data: object | None) -> None:
        """
        Callback for "notify::selected" signal.
        Updates the frequency for content updates in GSettings.

        Args:
            pspec (GObject.ParamSpec): The GParamSpec of the property which changed
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        freq = self._update_freq_comborow.get_selected()
        match freq:
            case 0:
                shared.schema.set_string('update-freq', 'never')
                logging.debug(f'Changed update frequency to never')
            case 1:
                shared.schema.set_string('update-freq', 'day')
                logging.debug(f'Changed update frequency to day')
            case 2:
                shared.schema.set_string('update-freq', 'week')
                logging.debug(f'Changed update frequency to week')
            case 3:
                shared.schema.set_string('update-freq', 'month')
                logging.debug(f'Changed update frequency to month')

    def _update_tmdb_controls(self) -> None:
        downloading = self._download is not None
        checking_key = self._key_check is not None
        self._download_row.set_sensitive(not (downloading or checking_key))
        self._tmdb_group.set_sensitive(not downloading)
        self._check_own_key_button.set_sensitive(not checking_key)

    def _cancel_requests(self, dialog) -> None:
        for task in (self._download, self._key_check):
            if task is not None:
                task.cancel()
        self._download = self._key_check = None
        self._update_tmdb_controls()

    @Gtk.Template.Callback('_on_download_activate')
    def _on_download_activate(self, widget) -> None:
        if self._download is not None or self._key_check is not None:
            return
        self._download = shared.API_EXECUTOR.submit(local.update_languages)
        self._update_tmdb_controls()
        self._download.add_done_callback(lambda task: GLib.idle_add(self._download_done, task))

    def _download_done(self, task) -> None:
        if task is not self._download:
            return
        try:
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                logging.warning('Language download failed: %s', error)
                dialog = Adw.AlertDialog.new(
                    heading=_('Could Not Download Languages'),
                    body=_('Check your connection and TMDB key, then try again.'))
                dialog.add_response('ok', C_('alert dialog action', '_OK'))
                dialog.present(self)
                return

            local.update_movies_table()
            local.update_series_table()
            shared.schema.set_boolean('first-run', False)
            shared.set_offline_mode(False)
            shared.schema.set_boolean('onboard-complete', True)
            self._setup_languages()
        finally:
            self._download = None
            self._update_tmdb_controls()

    @Gtk.Template.Callback('_on_clear_cache_activate')
    def _on_clear_cache_activate(self, user_data: object | None) -> None:
        """
        Callback for "activated" signal.
        Shows a confirmation dialog to the user.

        Args:
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        logging.debug('Show cache clear dialog')
        builder = Gtk.Builder.new_from_resource(
            shared.PREFIX + '/ui/dialogs/message_dialogs.ui')
        _clear_cache_dialog = builder.get_object('_clear_cache_dialog')
        _clear_cache_dialog.choose(self,
            None, self._on_cache_message_dialog_choose, None)

    def _on_cache_message_dialog_choose(self,
                                        source: GObject.Object | None,
                                        result: Gio.AsyncResult,
                                        user_data: object | None) -> None:
        """
        Callback for the message dialog.
        Finishes the async operation and retrieves the user response. If the later is positive, adds a background activity to delete the cache.

        Args:
            source (Gtk.Widget): object that started the async operation
            result (Gio.AsyncResult): a Gio.AsyncResult
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        result = Adw.AlertDialog.choose_finish(source, result)
        if result == 'cache_cancel':
            logging.debug('Cache clear dialog: cancel, aborting')
            return

        logging.debug('Cache clear dialog: sel, aborting')
        BackgroundQueue.add(
            activity=BackgroundActivity(
                activity_type=ActivityType.REMOVE,
                title=C_('Background activity title', 'Clear cache'),
                task_function=self._clear_cache),
            on_done=self._on_cache_clear_done)

    def _clear_cache(self, activity: BackgroundActivity) -> bool:
        return images.clear_previews()

    def _on_cache_clear_done(self,
                             source: GObject.Object,
                             result: Gio.AsyncResult,
                             cancellable: Gio.Cancellable,
                             activity: BackgroundActivity):
        if activity.activity_finish(result, source) is not True:
            activity.error()
        self._update_occupied_space()
        activity.end()

    @Gtk.Template.Callback('_on_clear_activate')
    def _on_clear_btn_clicked(self, user_data: object | None) -> None:
        """
        Callback for "activated" signal.
        Shows a confirmation dialog to the user.

        Args:
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        logging.debug('Show data clear dialog')
        builder = Gtk.Builder.new_from_resource(
            shared.PREFIX + '/ui/dialogs/message_dialogs.ui')
        _clear_data_dialog = builder.get_object('_clear_data_dialog')
        _movies_row = builder.get_object('_movies_row')
        _series_row = builder.get_object('_series_row')
        self._movies_checkbtn = builder.get_object('_movies_checkbtn')
        self._series_checkbtn = builder.get_object('_series_checkbtn')

        # TRANSLATORS: {number} is the number of titles
        _movies_row.set_subtitle(_('{number} Titles').format(
            number=len(local.get_all_movies())))
        _series_row.set_subtitle(_('{number} Titles').format(
            number=len(local.get_all_series())))

        _clear_data_dialog.choose(self,
            None, self._on_data_message_dialog_choose, None)

    def _on_data_message_dialog_choose(self,
                                       source: GObject.Object | None,
                                       result: Gio.AsyncResult,
                                       user_data: object | None) -> None:
        """
        Callback for the message dialog.
        Finishes the async operation and retrieves the user response. If the later is positive, adds background activities to delete the selected data.

        Args:
            source (Gtk.Widget): object that started the async operation
            result (Gio.AsyncResult): a Gio.AsyncResultresult = Adw.AlertDialog.choose_finish(source, result)
        if result == 'data_cancel':
            return

            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        result = Adw.AlertDialog.choose_finish(source, result)
        if result == 'data_cancel':
            logging.debug('Data clear dialog: cancel, aborting')
            return

        # Movies
        if self._movies_checkbtn.get_active():
            logging.debug('Data clear dialog: movies selected')
            BackgroundQueue.add(
                activity=BackgroundActivity(
                    activity_type=ActivityType.REMOVE,
                    title=C_('Background activity title', 'Delete all movies'),
                    task_function=self._clear_movies),
                on_done=self._on_data_clear_done)

        # TV Series
        if self._series_checkbtn.get_active():
            logging.debug('Data clear dialog: tv series selected')
            BackgroundQueue.add(
                activity=BackgroundActivity(
                    activity_type=ActivityType.REMOVE,
                    title=C_('Background activity title',
                             'Delete all TV Series'),
                    task_function=self._clear_series),
                on_done=self._on_data_clear_done)

    def _clear_movies(self, activity: BackgroundActivity) -> None:
        """
        Clears all movies.

        Args:
            activity (BackgroundActivity): the calling activity

        Returns:
            None
        """

        logging.info('Deleting all movies')
        for movie in local.get_all_movies():    # type: ignore
            local.delete_movie(movie.id)
            logging.debug(f'Deleted ({movie.id}) {movie.title}')

    def _on_data_clear_done(self,
                            source: GObject.Object,
                            result: Gio.AsyncResult,
                            cancellable: Gio.Cancellable,
                            activity: BackgroundActivity):
        """Callback to complete async activity"""

        self._update_occupied_space()
        self.get_parent().activate_action('win.refresh', None)
        activity.end()

    def _clear_series(self, activity: BackgroundActivity) -> None:
        """
        Clears all TV series.

        Args:
            activity (BackgroundActivity): the calling activity

        Returns:
            None
        """

        logging.info('Deleting all TV series')
        for serie in local.get_all_series():    # type: ignore
            local.delete_series(serie.id)
            logging.debug(f'Deleted ({serie.id}) {serie.title}')

    def _calculate_space(self, directory: Path) -> float:
        """
        Given a directory, calculates the total space occupied on disk.

        Args:
            directory (Path): the directory to measure

        Returns:
            float with space occupied in MegaBytes (MB)
        """

        return sum(file.stat().st_size for file in directory.rglob('*'))/1024.0/1024.0

    def _update_occupied_space(self) -> None:
        """
        After calculating space occupied by cache and data, updates the ui labels to reflect the values.

        Args:
            None

        Returns:
            None
        """

        cache_space = self._calculate_space(shared.cache_dir)
        data_space = self._calculate_space(shared.data_dir)

        self._housekeeping_group.set_description(  # TRANSLATORS: {total_space:.2f} is the total occupied space
            _('Ticket Booth is currently using {total_space:.2f} MB. Use the options below to free some space.').format(total_space=cache_space+data_space))

        # TRANSLATORS: {space:.2f} is the occupied space
        self._cache_row.set_subtitle(
            _('{space:.2f} MB occupied').format(space=cache_space))
        self._data_row.set_subtitle(
            _('{space:.2f} MB occupied').format(space=data_space))

    @Gtk.Template.Callback('_on_own_key_changed')
    def _on_own_key_changed(self, user_data: object | None) -> None:
        """
        Callback for 'changed' signal.
        Removes all CSS classes.

        Args:
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        self._own_key_entryrow.remove_css_class('error')
        self._own_key_entryrow.remove_css_class('success')

    @Gtk.Template.Callback('_on_check_own_key_button_clicked')
    def _on_check_own_key_button_clicked(self, widget) -> None:
        if self._download is not None or self._key_check is not None:
            return
        if not self._use_own_key_switch.get_active():
            return
        key = self._own_key_entryrow.get_text().strip()
        self._key_check = shared.API_EXECUTOR.submit(tmdb.check_key, key)
        self._update_tmdb_controls()
        self._key_check.add_done_callback(lambda task: GLib.idle_add(self._key_done, key, task))

    def _key_done(self, key, task) -> None:
        if task is not self._key_check:
            return
        try:
            if (task.cancelled() or key != self._own_key_entryrow.get_text().strip()
                    or not self._use_own_key_switch.get_active()):
                return
            self._on_own_key_changed(None)
            if task.exception() is not None or not shared.schema.set_string('own-tmdb-key', key):
                self._own_key_entryrow.add_css_class('error')
                return
            self._own_key_entryrow.add_css_class('success')
        finally:
            self._key_check = None
            self._update_tmdb_controls()
