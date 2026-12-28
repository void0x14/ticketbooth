# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
ContentGridView - High-performance content view using Gtk.GridView.

Uses widget recycling (virtualization) - only ~25 visible widgets are created
instead of 973+ widgets. This dramatically improves:
- Tab switching speed (3-6s → <0.5s)
- RAM usage (~100MB → ~5MB)
- Scroll performance (smooth 60fps)
"""

import logging
from gettext import gettext as _
import threading

from gi.repository import Adw, Gio, GLib, GObject, Gtk

import src.providers.local_provider as local

from .. import shared
from ..models.movie_model import MovieModel
from ..models.series_model import SeriesModel
from ..providers.title_source import from_library
from ..providers.series_progress import series_is_open
from ..widgets.poster_button import PosterButton


# =============================================================================
# CONTENT GRID VIEW - GridView & Virtualization
# =============================================================================
# This class displays 1400+ content items on screen without performance penalty.
#
# CRITICAL TECHNOLOGY: VIRTUALIZATION
# - Widgets are created only for the ~20-30 posters currently visible on screen.
# - As you scroll, widgets leaving the screen are "unbound" and reused by
#   being "bound" to new data.
#
# COMPONENTS:
# 1. Gio.ListStore: Holds the models (pure data).
# 2. Gtk.SignalListItemFactory: Manages widget creation and data binding.
# =============================================================================
class ContentGridView(Adw.Bin):
    """
    High-performance content view using Gtk.GridView with widget recycling.
    
    Instead of creating 973 widgets like FlowBox, GridView creates only
    ~25 visible widgets and recycles them during scroll (virtualization).
    """

    __gtype_name__ = 'ContentGridView'

    __gsignals__ = {
        'show-all': (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        'show-details': (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        'refresh-requested': (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, movie_view: bool, dashboard_mode: bool = False):
        super().__init__()
        
        self.movie_view = movie_view
        self.dashboard_mode = dashboard_mode
        self.icon_name = 'movies' if movie_view else 'series'
        
        # State
        self._content_loaded = False
        self._load_generation = 0
        self._pending_models = []
        self._load_index = 0
        self._load_source_id = None  # Track async load task for cancellation
        
        # ══════════════════════════════════════════════════════════════
        # UI SETUP
        # ══════════════════════════════════════════════════════════════
        
        # Main container
        self._main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(self._main_box)
        
        # Stack for loading/empty/filled states
        self._stack = Gtk.Stack()
        self._main_box.append(self._stack)
        
        # Loading page
        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, 
                              halign=Gtk.Align.CENTER, 
                              valign=Gtk.Align.CENTER)
        loading_spinner = Adw.Spinner(width_request=32, height_request=32)
        loading_label = Gtk.Label(label=_("Loading content..."))
        loading_box.append(loading_spinner)
        loading_box.append(loading_label)
        self._stack.add_named(loading_box, 'loading')
        
        # Empty page  
        self._empty_page = Adw.StatusPage(
            icon_name='folder-symbolic',
            title=_("No Content"),
            description=_("Add movies or series to get started")
        )
        self._stack.add_named(self._empty_page, 'empty')
        
        # Filled page with GridView
        # KINETIC SCROLLING DISABLED: GTK4 GridView + kinetic scrolling
        # combination causes jitter (GNOME GitLab issue reports).
        # Reference: https://docs.gtk.org/gtk4/class.ScrolledWindow.html
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            vexpand=True,
            kinetic_scrolling=False
        )
        
        # ══════════════════════════════════════════════════════════════
        # GRIDVIEW + FACTORY SETUP (Widget Recycling)
        # ══════════════════════════════════════════════════════════════
        
        # Data store - holds MovieModel/SeriesModel objects
        self._store = Gio.ListStore.new(GObject.Object)
        
        # Factory - manages widget lifecycle (setup/bind/unbind/teardown)
        self._factory = Gtk.SignalListItemFactory()
        self._factory.connect('setup', self._on_factory_setup)
        self._factory.connect('bind', self._on_factory_bind)
        self._factory.connect('unbind', self._on_factory_unbind)
        
        # Selection model (no selection needed)
        selection = Gtk.NoSelection.new(self._store)
        
        # GridView
        self._grid_view = Gtk.GridView(
            model=selection,
            factory=self._factory,
            min_columns=1,
            max_columns=5,
            single_click_activate=True
        )
        self._grid_view.connect('activate', self._on_item_activated)
        
        scrolled.set_child(self._grid_view)
        self._stack.add_named(scrolled, 'filled')
        
        # Start with loading state
        self._stack.set_visible_child_name('loading')
        
        # Connect map signal for deferred loading
        self.connect('map', self._on_map)
        
        if self.dashboard_mode:
            self.show_all_btn = Gtk.Button(label=_("Show All"), margin_top=4, margin_bottom=4)
            self.show_all_btn.add_css_class('pill')
            # Emit signal with self as argument
            self.show_all_btn.connect('clicked', lambda *_: self.emit('show-all', None))
            self._main_box.append(self.show_all_btn)

        logging.info(f"[ContentGridView] Created for {'movies' if movie_view else 'series'} (Dashboard: {dashboard_mode})")


    # ══════════════════════════════════════════════════════════════════════
    # FACTORY CALLBACKS (Widget Recycling)
    # ══════════════════════════════════════════════════════════════════════

    def _on_factory_setup(self, factory: Gtk.SignalListItemFactory, 
                          list_item: Gtk.ListItem) -> None:
        """
        Called ONCE when a new visible slot needs a widget.
        Creates an empty PosterButton shell that will be reused.
        """
        btn = PosterButton(content=None)  # Empty widget
        list_item.set_child(btn)
        logging.info("[ContentGridView] Factory setup: Created PosterButton")

    def _on_factory_bind(self, factory: Gtk.SignalListItemFactory,
                         list_item: Gtk.ListItem) -> None:
        """
        Called when a recycled widget needs to show new data.
        Updates the PosterButton with the current model's data.
        
        CRITICAL: PosterButton captures its own click event and prevents
        bubbling up to GridView. That's why we manually connect and listen
        to the 'clicked' signal here.
        """
        btn = list_item.get_child()
        model = list_item.get_item()
        
        if btn and model:
            logging.info(f"[ContentGridView] Factory bind: Binding model '{model.title}' to widget")
            btn.update_content(model)
            # Connect explicit click signal from PosterButton
            # This signal will be used instead of GridView's 'activate' signal
            btn.connect('clicked', self._on_child_clicked)

    def _on_factory_unbind(self, factory: Gtk.SignalListItemFactory,
                           list_item: Gtk.ListItem) -> None:
        """
        Called when widget is about to be recycled.
        Clean up any bindings to prepare for reuse.
        
        IMPORTANT: If we don't disconnect the signal, when the widget is recycled,
        handlers referencing old data will accumulate (memory leak + wrong data).
        """
        btn = list_item.get_child()
        if btn:
            # Disconnect clicked signal before recycling to prevent accumulation
            try:
                btn.disconnect_by_func(self._on_child_clicked)
            except TypeError:
                # Signal was not connected (first run or already disconnected)
                pass
            btn.reset_state()

    # ══════════════════════════════════════════════════════════════════════
    # LAZY DATA LOADING
    # ══════════════════════════════════════════════════════════════════════

    def _on_map(self, widget: Gtk.Widget) -> None:
        if not self._content_loaded:
            self._start_loading()

    def _start_loading(self) -> None:
        """Read settings on the main thread; filter metadata before making tiles."""
        schema = shared.schema
        query = schema.get_string('search-query').strip().casefold() if schema.get_boolean('search-enabled') else ''
        mode = schema.get_string('search-mode')
        sort = schema.get_string('view-sorting')
        hide_watched = schema.get_boolean('hide-watched') and not query
        group_watched = schema.get_boolean('separate-watched') and not query
        self._content_loaded = True
        threading.Thread(target=self._fetch_data_thread,
                         args=(self._load_generation, query, mode, sort, hide_watched, group_watched),
                         daemon=True).start()

    def _fetch_data_thread(self, generation: int, query: str, mode: str, sort: str,
                           hide_watched: bool, group_watched: bool) -> None:
        provider = local.LocalProvider
        if self.movie_view:
            get_all, get_recent, get_count = (provider.get_all_movies_raw,
                                               provider.get_recent_movies_raw,
                                               provider.get_total_movie_count)
            model = MovieModel
        else:
            get_all, get_recent, get_count = (provider.get_all_series_raw,
                                               provider.get_recent_series_raw,
                                               provider.get_total_series_count)
            model = SeriesModel

        def completed(row):
            return bool(row['watched']) and (self.movie_view or not series_is_open(
                row['in_production'], row['status'], row['next_air_date'], row['manual']))

        try:
            if self.dashboard_mode and not query and not hide_watched:
                rows = get_recent(limit=10)
                total_count = get_count()
            else:
                rows = get_all()
                if query and mode == 'tmdb-id':
                    kind = 'movie' if self.movie_view else 'series'
                    rows = [row for row in rows
                            if (source := from_library(kind, row['id'], row['manual'])) is not None
                            and query in source.external_id]
                elif query:
                    field = {'genre': 'genres', 'overview': 'overview',
                             'notes': 'notes'}.get(mode, 'title')
                    rows = [row for row in rows if query in str(row[field] or '').casefold()]
                if hide_watched:
                    rows = [row for row in rows if not completed(row)]
                total_count = len(rows)
                if self.dashboard_mode and not query:
                    rows = sorted(rows, key=lambda row: row['add_date'] or '', reverse=True)[:10]

            field = ('title' if sort in ('az', 'za') else
                     'release_date' if sort.startswith('released-') else 'add_date')
            rows.sort(key=lambda row: str(row[field] or '').casefold(),
                      reverse=sort == 'za' or sort.endswith('-new'))
            if group_watched:
                rows.sort(key=completed)

            models = [model(t=row) for row in rows]
            GLib.idle_add(self._on_models_ready, generation, models, total_count, bool(query))
        except Exception:
            logging.exception("Could not load the watchlist")
            GLib.idle_add(self._on_models_ready, generation, [], 0, bool(query))

    def _on_models_ready(self, generation: int, models: list, total_count: int, searching: bool) -> bool:
        # An earlier database read can finish after the grid was invalidated.
        if generation != self._load_generation:
            return False

        if self.dashboard_mode:
            self.show_all_btn.set_visible(not searching)
            self.show_all_btn.set_label(_("Show All ({})").format(total_count))

        if not models:
            self._empty_page.set_title(_("No matching titles") if searching else _("No Content"))
            self._empty_page.set_description(
                _("Try a different search.") if searching else _("Add movies or series to get started"))
            self._stack.set_visible_child_name('empty')
            return False

        self._pending_models = models
        self._load_index = 0

        # Start chunked insertion
        # Interval: 8ms (approx 120fps attempts, will settle to max GUI speed)
        self._load_source_id = GLib.timeout_add(8, self._add_models_chunk)
        return False

    def _add_models_chunk(self) -> bool:
        """Add a small chunk of models to the store to keep UI responsive."""
        # Chunk Size 20: 
        # 1400 items / 20 = 70 chunks. 
        # If operations take ~30ms per chunk, total load ~2.1s.
        # Keeping it small allows spinner animation frames in between.
        CHUNK_SIZE = 20
        
        if self._load_index >= len(self._pending_models):
            self._finalize_loading()
            return False
            
        end_index = min(self._load_index + CHUNK_SIZE, len(self._pending_models))
        chunk = self._pending_models[self._load_index:end_index]
        
        self._store.splice(self._load_index, 0, chunk)
        self._load_index = end_index
        
        return True

    def _finalize_loading(self) -> None:
        """Called when all models are loaded."""
        logging.info(f"[ContentGridView] Load complete: {len(self._pending_models)} items added")
        self._pending_models = []
        self._load_source_id = None
        
        self._stack.set_visible_child_name('filled')



    # ══════════════════════════════════════════════════════════════════════
    # EVENT HANDLERS
    # ══════════════════════════════════════════════════════════════════════

    def _on_item_activated(self, grid_view: Gtk.GridView, position: int) -> None:
        """Route keyboard activation through the same signal as poster clicks."""
        model = self._store.get_item(position)
        if model is not None:
            self.emit('show-details', model)

    def _on_child_clicked(self, widget: Gtk.Widget, content: object) -> None:
        if content is not None:
            self.emit('show-details', content)

    def refresh_view(self, show_loading: bool = True) -> None:
        """Refresh content by reloading from database.
        
        Args:
            show_loading: If False, don't show loading overlay (for silent updates)
        """
        self._load_generation += 1
        if self._load_source_id:
            GLib.source_remove(self._load_source_id)
            self._load_source_id = None

        self._pending_models = []
        self._store.remove_all()
        self._content_loaded = False
        if show_loading:
            self._stack.set_visible_child_name('loading')

        # Hidden grids reload on their next map, not once now and again on Back.
        if self.get_mapped():
            self._start_loading()
        self.emit('refresh-requested')
