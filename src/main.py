# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

# isort: off
# autopep8: off
import gi

from src.background_queue import ActivityType, BackgroundActivity, BackgroundQueue

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
# isort: on
# autopep: on

import logging
import os
import platform
import sqlite3
import sys
from contextlib import ExitStack
from gettext import gettext as _
from gettext import pgettext as C_
from typing import Callable
from pathlib import Path
from datetime import datetime 
import threading

from gi.repository import Adw, Gio, GObject, Gtk, GLib

from . import shared  # type: ignore
from .models.search_result_model import SearchResultModel
from .preferences import PreferencesDialog
from .dialogs.griffith_import import choose_griffith_file
from .views.content_view import ContentView
from .pages.details_page import DetailsView
from .views.first_run_view import FirstRunView
from .views.db_update_view import DbUpdateView
from .views.main_view import MainView
from .widgets.background_activity_row import BackgroundActivityRow
from .widgets.background_indicator import BackgroundIndicator
from .widgets.episode_row import EpisodeRow
from .widgets.image_selector import ImageSelector
from .widgets.poster_button import PosterButton
from .widgets.search_result_row import SearchResultRow
from .window import TicketboothWindow
from .providers.local_provider import LocalProvider as local
from .providers.seriesguide import ImportSummary, SeriesGuideSizeError, import_seriesguide

class TicketboothApplication(Adw.Application):
    """The main application singleton class."""

    # Types used in blueprint files
    _custom_widgets = [
        SearchResultModel,
        PosterButton,
        SearchResultRow,
        DetailsView,
        DbUpdateView,
        FirstRunView,
        MainView,
        ContentView,
        EpisodeRow,
        ImageSelector,
        BackgroundIndicator,
        BackgroundActivityRow,
    ]

    def __init__(self):
        super().__init__(application_id=shared.APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option('add-manual', 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             _('Add title manually'), None)
        self.add_main_option('search-links', 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             _('Print search links without opening a browser'), 'TITLE')
        self.connect('handle-local-options', self._on_local_options)
        self.connect('startup', self._on_startup)

    def _on_local_options(self, _app, options: GLib.VariantDict) -> int:
        if not options.contains('search-links'):
            return -1
        from .search_links import search_links

        title = options.lookup_value('search-links', None).get_string()
        if not title.strip() or options.contains('add-manual'):
            print(_('Provide a title without other actions.'), file=sys.stderr)
            return 2
        for _host, url in search_links(shared.schema.get_strv('search-links'), title):
            print(url)
        return 0

    def _on_startup(self, _app: Gio.Application) -> None:
        """Only the primary instance owns the session logs and window actions."""
        shared.setup_logging()
        logging.info('Ticket Booth started')
        logging.info(f'Debug: {shared.DEBUG}')
        logging.debug('Python version: %s', sys.version)
        logging.debug('Platform: %s', platform.platform())
        if os.name == 'posix':
            for key, value in platform.uname()._asdict().items():
                logging.debug('\t%s: %s', key.title(), value)
        logging.debug('─' * 37)

        self.create_action('quit', lambda *_: self.quit(), ['<primary>q'])
        self._library = ExitStack()
        try:
            folder, identity = self._library.enter_context(
                shared.location.active_selection(writable=True))
            shared.use_library(folder, identity)
        except (OSError, ValueError, sqlite3.Error) as error:
            logging.error('Cannot open the selected library: %s', error)
            self._library = None
            return
        self.connect('shutdown', lambda *_: self._library.close())
        self.create_action('about', self.on_about_action)
        self.create_action('preferences', self.on_preferences_action, ['<primary>comma'])
        self.create_action('export', self.do_export)
        self.create_action('import', self.do_import)
        self.create_action('import-seriesguide', self.do_import)
        self.create_action('import-griffith', self.do_import)
        self.create_action('nextcloud', self.do_nextcloud)
        shared.network_settings.bind(
            'offline-mode', self.lookup_action('nextcloud'), 'enabled',
            Gio.SettingsBindFlags.GET | Gio.SettingsBindFlags.INVERT_BOOLEAN)

        for i in self._custom_widgets:
            GObject.type_ensure(i)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        """Route launcher actions to the primary instance, even on a cold start."""
        self.activate()
        if command_line.get_options_dict().contains('add-manual'):
            window = self.get_active_window()
            if not isinstance(window, TicketboothWindow):
                return 1
            window.request_manual_entry()
        return 0

    def do_activate(self):
        """
        Called when the application is activated.

        We raise the application's main window, creating it if
        necessary.
        """
        win = self.props.active_window
        if not win:
            if self._library is None:
                win = self._unavailable_library()
            else:
                win = TicketboothWindow(application=self)

        logging.debug('Window open')

        win.present()

    def _unavailable_library(self):
        page = Adw.StatusPage(
            icon_name='folder-symbolic', title=_('Library Unavailable'),
            description=_('Check folder access, finish syncing, or close other copies of Ticket Booth. '
                          'Restart to try again. Returning to the default does not delete either library.'))
        button = Gtk.Button(label=_('Use Default Folder and Quit'), halign=Gtk.Align.CENTER)
        button.connect('clicked', self._reset_library, page)
        page.set_child(button)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        return Adw.ApplicationWindow(application=self, title=shared.APP_NAME, content=view,
                                     default_width=520, default_height=500)

    def _reset_library(self, _button, page):
        try:
            shared.location.reset()
        except OSError:
            page.set_description(_('Could not save the library location. Check folder permissions.'))
            return
        self.quit()

    def on_about_action(self, widget: Gtk.Widget, user_data: object | None):
        """Callback for the app.about action."""

        builder = Gtk.Builder.new_from_resource(shared.PREFIX + '/ui/about_dialog.ui')
        about_dialog = builder.get_object('about_dialog')
        about_dialog.set_application_name(shared.APP_NAME)
        about_dialog.set_application_icon(shared.APP_ID)
        about_dialog.set_version(shared.VERSION)
        about_dialog.add_credit_section('Contributors', [
            # your name <your email>
            # your name website
        ])
        about_dialog.add_legal_section('Movie and TV Series Metadata', 'This product uses the TMDB API but is not endorsed or certified by TMDB.', Gtk.License.CUSTOM, 'All rights belong to their respective owners.')
        logging.debug('About window open')
        about_dialog.present(self.props.active_window)

    def on_preferences_action(self, widget: Gtk.Widget, user_data: object | None):
        """Callback for the app.preferences action."""

        window = self.get_active_window()
        if not isinstance(window, TicketboothWindow) or not window.can_show_preferences():
            return
        pref_dialog = PreferencesDialog()
        logging.debug('Preferences dialog open')
        pref_dialog.present(window)

    def create_action(self, name: Gtk.Widget, callback: Callable, shortcuts=None):
        """
        Add an application action.

        Args:
            name: the name of the action
            callback: the function to be called when the action is activated
            shortcuts: an optional list of accelerators
        """
        action = Gio.SimpleAction.new(name, None)
        action.connect('activate', callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f'app.{name}', shortcuts)
        logging.debug(f'Created action app.{name} ({shortcuts})')

    def do_nextcloud(self, action, parameter):
        from .dialogs.nextcloud_dialog import NextcloudDialog

        window = self.props.active_window
        if isinstance(window, TicketboothWindow) and window.can_show_preferences():
            NextcloudDialog(window).present(window)

    def do_export(self, widget: Gtk.Widget, user_data: object | None):
        """
        Callback for the app.export action

        Args:
            widget (Gtk.Widget): the widget that triggered the action
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """

        logging.info('Export requested')
        logging.info('Opening file dialog to select export location')
        dialog = Gtk.FileDialog.new()
        dialog.set_modal(True)
        dialog.set_initial_name(f"ticketbooth-export-{datetime.now().strftime('%Y-%m-%d-%H:%M:%S')}.zip")
        
        file_filter_store = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter()
        file_filter.add_suffix("zip")
        file_filter_store.append(file_filter)

        dialog.set_filters(file_filter_store)
        dialog.save(self.props.active_window, None, self._on_file_save_complete, None)

    def _on_file_save_complete(self,
                               source: Gtk.Widget,
                               result: Gio.AsyncResult,
                               user_data: object | None) -> None:
        """
        Callback for the file dialog.
        Finishes the file selection and, if successfull, asks for confirmation

        Args:
            source (Gtk.Widget): caller widget
            result (Gio.AsyncResult): a Gio.AsyncResult
            user_data (object or None): additional data passed to the callback

        Returns:
            None
        """
        try:
            archive = source.save_finish(result)
            
            dialog = Adw.AlertDialog.new(
                heading=_("Confirm Export?"),
                body=_("Exporting your library will create an archive containing all your data. You can import this archive later to restore your library."),
            )
            dialog.add_response('cancel', C_('alert dialog action', '_Cancel'))
            dialog.add_response('export', C_('alert dialog action', '_Export'))
            dialog.set_default_response('export')
            dialog.set_close_response('cancel')
            dialog.set_response_appearance('export', Adw.ResponseAppearance.SUGGESTED)
            dialog.choose(self.props.active_window, None, self._on_export_alert_dialog_choose, archive.get_path())

        except GLib.GError:
            logging.info("Export cancelled")

    def _on_export_alert_dialog_choose(self,
                                       source: GObject.Object | None,
                                       result: Gio.AsyncResult,
                                       user_data: object | None) -> None:
        """
        Callback for the export confirmation dialog.
        If the user confirms the export, the export process is started.

        Args:
            dialog (Adw.AlertDialog): the dialog that triggered the response
            response (int): the response code

        Returns:
            None
        """
        result = Adw.AlertDialog.choose_finish(source, result)

        if result == 'cancel':
            logging.info("Export cancelled")
            return
        
        BackgroundQueue.add(
            activity=BackgroundActivity(
                activity_type=ActivityType.ADD,
                title=C_('Background activity title', 'Exporting library'),
                task_function=lambda _: local.export_data(user_data)),
            on_done=self._on_export_done
        )
        
    def _on_export_done(self,
                     source: GObject.Object,
                     result: Gio.AsyncResult,
                     cancellable: Gio.Cancellable,
                     activity: BackgroundActivity):
        """Callback to complete async activity"""

        result = activity.activity_finish(result, activity)
        if not result:
            activity.error()
        activity.end()
        if self.props.active_window is None:
            return
        if result:
            dialog = Adw.AlertDialog.new(
                heading=_("Export Completed"),
                body=_("The library has been exported successfully."),
            )
            dialog.set_close_response('ok')
            dialog.add_response('ok', C_('alert dialog action', '_OK'))
            dialog.set_default_response('ok')
            dialog.present(self.props.active_window)
            logging.info("Export done")
        else:
            dialog = Adw.AlertDialog.new(
                heading=_("Export failed"),
                body=_("An error occurred while exporting the library."),
            )
            dialog.set_close_response('ok')
            dialog.add_response('ok', C_('alert dialog action', '_OK'))
            dialog.set_default_response('ok')
            dialog.present(self.props.active_window)
            logging.info("Export failed")


    def _set_import_enabled(self, enabled: bool) -> None:
        for name in ('import', 'import-seriesguide', 'import-griffith', 'quit'):
            self.lookup_action(name).set_enabled(enabled)

    def do_import(self, action: Gio.SimpleAction, parameter: GLib.Variant | None) -> None:
        """Keep the selected file, destination and origin window together."""
        window = self.props.active_window
        if window is None:
            return

        self.hold()
        self._set_import_enabled(False)

        def release():
            self._set_import_enabled(True)
            self.release()

        if action.get_name() == 'import-griffith':
            choose_griffith_file(window, release)
            return

        seriesguide = action.get_name() == 'import-seriesguide'
        destination = shared.data_dir
        dialog = Gtk.FileDialog.new()
        dialog.set_modal(True)
        if seriesguide:
            dialog.set_title(_("Open a SeriesGuide Movies or Shows JSON file"))

        file_filter_store = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter()
        file_filter.add_suffix("json" if seriesguide else "zip")
        file_filter_store.append(file_filter)
        dialog.set_filters(file_filter_store)

        def selected(source, result):
            try:
                path = source.open_finish(result).get_path()
            except GLib.GError as exc:
                release()
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self._import_message(window, _("Import failed"), _("Could not open the file."))
                return

            if not path or not window.get_visible():
                release()
                if not path:
                    self._import_message(window, _("Import failed"), _("Choose a local file."))
                return

            confirm = Adw.AlertDialog.new(
                heading=_("Confirm Import?"),
                body=(_("Add SeriesGuide titles and watched marks. Existing notes and watched marks are kept. Titles without matching TMDB IDs are skipped.")
                      if seriesguide else
                      _("Importing a library will merge it with the current library. This action cannot be undone and in case of conflicts, the new data will be kept.")),
            )
            confirm.add_response('cancel', C_('alert dialog action', '_Cancel'))
            confirm.add_response('import', C_('alert dialog action', '_Import'))
            confirm.set_default_response('import')
            confirm.set_close_response('cancel')
            confirm.set_response_appearance('import', Adw.ResponseAppearance.SUGGESTED)

            def respond(_dialog, response):
                if response != 'import' or not window.get_visible():
                    release()
                    return
                self._run_import(window, path, destination, seriesguide, release)

            confirm.connect('response', respond)
            confirm.present(window)

        dialog.open(window, None, selected)

    @staticmethod
    def _import_message(window, heading, body) -> None:
        if not window.get_visible():
            return
        dialog = Adw.AlertDialog.new(heading=heading, body=body)
        dialog.set_body_use_markup(False)
        dialog.add_response('ok', C_('alert dialog action', '_OK'))
        dialog.set_close_response('ok')
        dialog.set_default_response('ok')
        dialog.present(window)

    def _run_import(self, window, path: str, destination: Path, seriesguide: bool, release) -> None:
        """Read asynchronously; SQLite serializes writes by independent processes."""
        summary: ImportSummary | None = None
        too_large = False

        def run_import(_activity):
            nonlocal summary, too_large
            if not seriesguide:
                return local.import_data(path)
            try:
                summary = import_seriesguide(destination, Path(path), shared.PREFIX,
                                             create_db=(destination == shared.location.default))
                local.get_language_by_code.cache_clear()
                return True
            except SeriesGuideSizeError:
                too_large = True
                return False
            except Exception as exc:
                logging.warning('SeriesGuide import failed: %s', type(exc).__name__)
                return False

        def complete(source, result, cancellable, activity):
            success = activity.activity_finish(result, activity)
            activity.task_function = None
            if not success:
                activity.error()
            activity.end()
            release()
            if not window.get_visible():
                return

            if success:
                window.activate_action('win.refresh', None)
                body = _("The library has been imported successfully.")
                if summary is not None:
                    body = _("Movies added: {movies}\nShows added: {shows}\nEpisodes added: {episodes}\n"
                             "Watch marks merged: {marks}\nNotes merged: {notes}\n"
                             "Titles skipped for missing TMDB IDs: {skipped}").format(
                        movies=summary.movies_added, shows=summary.shows_added, episodes=summary.episodes_added,
                        marks=summary.watch_marks_merged, notes=summary.notes_merged, skipped=summary.titles_skipped)
                self._import_message(window, _("Import Completed"), body)
            elif too_large:
                self._import_message(window, _("Import failed"), _("SeriesGuide exports must be at most 32 MiB. No changes were made."))
            elif seriesguide:
                self._import_message(window, _("Import failed"), _("Select a valid SeriesGuide Movies or Shows JSON export. Conflicting IDs or invalid records cancel the entire import."))
            else:
                self._import_message(window, _("Import failed"), _("Please check the selected archive and try again. For Griffith files, choose Import from Griffith."))

        BackgroundQueue.add(
            activity=BackgroundActivity(
                activity_type=ActivityType.ADD,
                title=C_('Background activity title', 'Importing library'),
                task_function=run_import),
            on_done=complete
        )


def main():
    """The application's entry point."""
    app = TicketboothApplication()
    return app.run(sys.argv)
