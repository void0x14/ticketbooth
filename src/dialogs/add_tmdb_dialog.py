# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from concurrent.futures import Future

from gi.repository import Adw, GLib, Gtk

from .. import shared  # type: ignore
from ..models.search_result_model import SearchResultModel
from ..providers.tmdb_provider import TMDBProvider


@Gtk.Template(resource_path=shared.PREFIX + '/ui/dialogs/add_tmdb.ui')
class AddTMDBDialog(Adw.Dialog):
    """
    This class represents the dialog used to search for movies and tv-series on TMDB.

    Properties:
        None

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'AddTMDBDialog'

    _search_entry = Gtk.Template.Child()
    _stack = Gtk.Template.Child()
    _model = Gtk.Template.Child()

    def __init__(self):
        super().__init__()
        self._request = None
        self.connect('closed', self._cancel_search)
        self._search_entry.connect('changed', self._cancel_search)

    def _cancel_search(self, widget) -> None:
        # 'changed' is immediate; 'search-changed' is debounced by GtkSearchEntry.
        if self._request is not None:
            self._request.cancel()
            self._request = None

    @Gtk.Template.Callback('_on_searchentry_search_changed')
    def _on_searchentry_search_changed(self, widget) -> None:
        self._cancel_search(widget)
        if not self.get_mapped():
            return
        self._model.remove_all()
        query = self._search_entry.get_text().strip()
        if not query:
            self._stack.set_visible_child_name('empty')
            return

        self._stack.set_visible_child_name('loading')
        self._request = shared.API_EXECUTOR.submit(TMDBProvider.search, query)
        self._request.add_done_callback(lambda task: GLib.idle_add(self._show_results, task))

    def _show_results(self, task: Future) -> None:
        if self._request is not task:
            return
        self._request = None
        try:
            results = task.result()['results']
        except ConnectionError as error:
            logging.warning('TMDB search failed: %s', error)
            self._stack.set_visible_child_name('error')
            return

        items = [SearchResultModel(item) for item in results
                 if isinstance(item, dict) and item.get('media_type') in ('movie', 'tv')
                 and isinstance(item.get('id'), int)]
        self._model.splice(0, 0, items)
        self._stack.set_visible_child_name('results' if items else 'no-results')
