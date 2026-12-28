# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import sqlite3
from gettext import gettext as _
from gettext import pgettext as C_

from gi.repository import Gdk, Gio, GLib, GObject, Gtk

from .. import shared  # type: ignore
from ..background_queue import (ActivityType, BackgroundActivity,
                                BackgroundQueue)
from ..providers import images
from ..providers.local_provider import LocalProvider as local


@Gtk.Template(resource_path=shared.PREFIX + '/ui/widgets/search_result_row.ui')
class SearchResultRow(Gtk.Box):
    """
    Widget used to show a search result from TMDB in the search window.

    Properties:
        title (str): a title
        year (str): a release year
        description (str): a description
        poster_path (str): an API endpoint for a poster
        source (TitleSource): the provider, title kind and external ID
        year_visible (bool): whether or not to show the release year

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'SearchResultRow'

    _poster_picture = Gtk.Template.Child()
    _poster_spinner = Gtk.Template.Child()
    _media_type_lbl = Gtk.Template.Child()
    _add_button = Gtk.Template.Child()
    _add_btn = Gtk.Template.Child()
    _add_spinner = Gtk.Template.Child()

    source = GObject.Property(type=object)
    title = GObject.Property(type=str, default='')
    year = GObject.Property(type=str, default='')
    description = GObject.Property(type=str, default='')
    poster_path = GObject.Property(type=str, default='')
    year_visible = GObject.Property(type=bool, default=False)

    def __init__(self):
        super().__init__()
        self._preview = None
        self._pending = set()
        self._refresh_id = None
        self.connect('unmap', self._on_unmap)
        for prop in ('source', 'poster-path', 'year'):
            self.connect('notify::' + prop, self._schedule_refresh)

    def _schedule_refresh(self, widget, pspec) -> None:
        # A ListView can rebind a mapped row, changing several properties at once.
        if self.get_mapped() and self._refresh_id is None:
            self._refresh_id = GLib.idle_add(self._refresh)

    def _on_unmap(self, widget) -> None:
        if self._refresh_id is not None:
            GLib.source_remove(self._refresh_id)
            self._refresh_id = None
        if self._preview is not None:
            self._preview.cancel()
            self._preview = None

    @Gtk.Template.Callback('_on_map')
    def _on_map(self, widget) -> None:
        self._schedule_refresh(widget, None)

    def _refresh(self) -> None:
        self._refresh_id = None
        if self._preview is not None:
            self._preview.cancel()
            self._preview = None
        if self.source is None:
            self._add_button.set_sensitive(False)
            return
        self.year_visible = bool(self.year)
        movie = self.source.kind == 'movie'
        self._media_type_lbl.set_label(C_('Category', 'Movie') if movie else C_('Category', 'TV Series'))
        self._poster_picture.set_paintable(None)
        self._poster_spinner.set_visible(True)
        self._preview = shared.PREVIEW_EXECUTOR.submit(self._load_poster, self.poster_path)
        self._preview.add_done_callback(lambda task: GLib.idle_add(self._show_poster, task))
        self._update_button()

    @staticmethod
    def _load_poster(path: str) -> Gdk.Texture:
        uri = images.preview(path)
        file = (Gio.File.new_for_path(uri[7:]) if uri.startswith('file://')
                else Gio.File.new_for_uri(uri))
        return Gdk.Texture.new_from_file(file)

    def _show_poster(self, task) -> None:
        if self._preview is not task:
            return
        self._preview = None
        self._poster_spinner.set_visible(False)
        try:
            self._poster_picture.set_paintable(task.result())
        except (GLib.Error, OSError) as error:
            logging.debug('Preview unavailable: %s', error)
            self._poster_picture.set_resource(f'{shared.PREFIX}/blank_poster.jpg')

    def _update_button(self) -> None:
        present = local.get_by_source(self.source) is not None
        pending = self.source in self._pending
        self._add_btn.set_label(_('Already in your watchlist') if present else _('Add to watchlist'))
        self._add_btn.set_icon_name('check-plain' if present else 'plus')
        self._add_button.set_sensitive(not present and not pending)
        self._add_spinner.set_visible(pending)

    @Gtk.Template.Callback('_on_add_btn_clicked')
    def _on_add_btn_clicked(self, widget) -> None:
        # Bind immutable data, never a recyclable GTK row, to the worker.
        item = self.source
        if item is None or item in self._pending:
            return
        # The dialog may close or recycle this row before the insert finishes.
        window = self.get_ancestor(Gtk.ApplicationWindow)
        window_ref = window.weak_ref() if window is not None else None
        self._pending.add(item)
        self._add_spinner.set_visible(True)
        self._add_button.set_sensitive(False)

        def add(activity):
            try:
                local.add_content(item)
                return True
            except sqlite3.IntegrityError:
                return local.get_by_source(item) is not None
            except Exception:
                logging.exception('Could not add TMDB title')
                return False

        def complete(source, result, cancellable, activity):
            self._pending.discard(item)
            if activity.activity_finish(result, source) is not True:
                activity.error()
            elif window_ref is not None:
                owner = window_ref()
                if owner is not None:
                    owner.activate_action('win.refresh', None)
            activity.end()
            if item == self.source and self.get_mapped():
                self._update_button()

        BackgroundQueue.add(
            activity=BackgroundActivity(
                activity_type=ActivityType.ADD,
                title=C_('Background activity title', 'Add {title}').format(title=self.title),
                task_function=add),
            on_done=complete)
