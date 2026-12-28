# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
PosterButton - Widget for displaying movie/series poster in grid views.

Supports widget recycling for Gtk.GridView:
- update_content(): Update widget with new model data
- reset_state(): Clear state before recycling

Async Image Loading:
- Scales posters in the shared image worker pool
- GLib.idle_add() for main thread UI updates
- Prevents scrollbar jitter during fast drag
"""

import logging
from concurrent.futures import Future
from functools import lru_cache
from gettext import gettext as _
from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk
from pathlib import Path
from .. import shared  # type: ignore
from ..models.movie_model import MovieModel
from ..models.series_model import SeriesModel


@lru_cache(maxsize=32)
def _load_texture(path: str, mtime_ns: int, size: int) -> Gdk.Texture:
    # Include file metadata so replacement art at the same path is reloaded.
    pixels = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 500, 750, True)
    return Gdk.Texture.new_for_pixbuf(pixels)


def _load_poster(uri: str) -> Gdk.Texture:
    path = uri.removeprefix('file://')
    stat = Path(path).stat()
    return _load_texture(path, stat.st_mtime_ns, stat.st_size)


@Gtk.Template(resource_path=shared.PREFIX + '/ui/widgets/poster_button.ui')
# =============================================================================
# POSTER BUTTON - Widget Recycling Worker
# =============================================================================
# This widget represents each movie/series card on the main screen.
# It is the most important part of GridView's "Recycling" mechanism.
#
# WHY IS IT IMPORTANT?
# - A new button is NOT created on each scroll.
# - The update_content() method only changes the data (title, image)
#   inside the existing button. This saves CPU and prevents RAM bloat.
#
# CRITICAL METHODS:
# 1. update_content: Binds new movie data to the button.
# 2. reset_state: Clears the button from old data (before new data arrives).
# =============================================================================
class PosterButton(Gtk.Box):
    """
    Widget shown in the main view with poster, title, and release year.

    Properties:
        title (str): content's title
        year (str): content's release year
        poster_path (str): content's poster uri

    Methods:
        update_content(): Update widget for new model (recycling)
        reset_state(): Clear state before recycling

    Signals:
        clicked(content: MovieModel or SeriesModel): emited when the user clicks on the widget
    """

    __gtype_name__ = 'PosterButton'

    _poster_box = Gtk.Template.Child()
    _picture = Gtk.Template.Child()
    _spinner = Gtk.Template.Child()
    _year_lbl = Gtk.Template.Child()
    _status_lbl = Gtk.Template.Child()
    _watched_lbl = Gtk.Template.Child()
    _new_release_badge = Gtk.Template.Child()
    _soon_release_badge = Gtk.Template.Child()
    _watched_badge = Gtk.Template.Child()


    # Properties
    title = GObject.Property(type=str, default='')
    year = GObject.Property(type=str, default='')
    status = GObject.Property(type=str, default='')
    poster_path = GObject.Property(type=str, default='')
    watched = GObject.Property(type=bool, default=False)
    content = GObject.Property(type=object, default=None)

    __gsignals__ = {
        'clicked': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
    }

    def __init__(self, content: MovieModel | SeriesModel | None = None):
        super().__init__()
        
        # Initialize state variables
        self.activate_notification = False
        self.badge_color_light = False
        self.new_release = False
        self.soon_release = False
        self.recent_change = False
        
        # Async image loading cancellation token
        self._load_task = None
        
        # Jitter Fix: By fixing only the vertical height, we disable GridView's
        # estimation mechanism. Width (-1) remains automatic to preserve UI responsivity.
        self.set_size_request(-1, 315)
        
        # If content provided, update immediately
        if content is not None:
            self.update_content(content)

    def update_content(self, content: MovieModel | SeriesModel) -> None:
        """
        Update widget with new model data.
        Called by GridView's bind callback for widget recycling.
        
        NOTE: reset_state() is NOT called here because according to GTK4 factory
        lifecycle, unbind already runs before bind and reset happens there.
        Reference: https://docs.gtk.org/gtk4/class.SignalListItemFactory.html
        """
        # Store content reference
        self.content = content
        
        # Update properties from model
        self.activate_notification = content.activate_notification
        self.title = content.title
        self.badge_color_light = content.color
        self.year = content.release_date[0:4] if content.release_date else ''
        self.poster_path = content.poster_path
        self.watched = content.completed if isinstance(content, SeriesModel) else content.watched
        caught_up = isinstance(content, SeriesModel) and content.watched and content.is_open
        self._watched_lbl.set_label(_('Up to Date'))
        self._watched_lbl.set_visible(caught_up)
        self.status = content.status
        self.new_release = content.new_release
        self.soon_release = content.soon_release
        self.recent_change = content.recent_change
        
        # Apply visual state
        self._apply_visual_state()

    def reset_state(self) -> None:
        """
        Reset widget state before recycling.
        Called by GridView's unbind callback.
        """
        # Cancel any pending async image loads
        if self._load_task is not None:
            self._load_task.cancel()
            self._load_task = None
        
        # Clear content reference
        self.content = None
        
        # Reset properties
        self.title = ''
        self.year = ''
        self.status = ''
        self.poster_path = ''
        self.watched = False
        self.activate_notification = False
        self.badge_color_light = False
        self.new_release = False
        self.soon_release = False
        self.recent_change = False
        
        # Reset visual state
        self._reset_visual_state()

    def _apply_visual_state(self) -> None:
        """
        Apply visual properties based on current content.
        """
        if self._load_task is not None:
            self._load_task.cancel()
            self._load_task = None
        if not self.poster_path or self.poster_path.startswith('resource://'):
            path = self.poster_path or f'resource://{shared.PREFIX}/blank_poster.jpg'
            self._picture.set_resource(path.removeprefix('resource://'))
            self._spinner.set_visible(False)
        else:
            self._spinner.set_visible(True)
            self._load_task = shared.IMAGE_EXECUTOR.submit(_load_poster, self.poster_path)
            self._load_task.add_done_callback(lambda task: GLib.idle_add(self._show_poster, task))

        badge_visible = False
        if self.activate_notification:
            if self.recent_change:
                self._poster_box.add_css_class("pulse")
                self._picture.add_css_class("shadow")
            
            if self.new_release:
                self._new_release_badge.set_visible(True)
                badge_visible = True
                if self.badge_color_light:
                    self._new_release_badge.add_css_class("light")
                else:
                    self._new_release_badge.add_css_class("dark")
            elif self.soon_release:
                self._soon_release_badge.set_visible(True)
                badge_visible = True
                if self.badge_color_light:
                    self._soon_release_badge.add_css_class("light")
                else:
                    self._soon_release_badge.add_css_class("dark")
        
        # Year label
        self._year_lbl.set_visible(bool(self.year))
        
        # Status label
        self._status_lbl.set_visible(bool(self.status))
        
        # Watched badge
        if self.watched and not badge_visible:
            self._watched_badge.set_visible(True)
            if self.badge_color_light:
                self._watched_badge.add_css_class("light")
            else:
                self._watched_badge.add_css_class("dark")


    def _show_poster(self, task: Future) -> None:
        """Ignore completions for rows that the grid has already recycled."""
        if task is not self._load_task:
            return
        self._load_task = None
        self._spinner.set_visible(False)
        try:
            self._picture.set_paintable(task.result())
        except (GLib.Error, OSError) as error:
            logging.debug('Could not load poster: %s', error)
            self._picture.set_resource(f'{shared.PREFIX}/blank_poster.jpg')

    def _reset_visual_state(self) -> None:
        """Reset all visual state for recycling."""
        # Clear image and show spinner
        self._picture.set_paintable(None)
        self._spinner.set_visible(True)
        
        # Reset badges
        self._new_release_badge.set_visible(False)
        self._soon_release_badge.set_visible(False)
        self._watched_badge.set_visible(False)
        
        # Remove css classes
        self._poster_box.remove_css_class("pulse")
        self._picture.remove_css_class("shadow")
        self._new_release_badge.remove_css_class("light")
        self._new_release_badge.remove_css_class("dark")
        self._soon_release_badge.remove_css_class("light")
        self._soon_release_badge.remove_css_class("dark")
        self._watched_badge.remove_css_class("light")
        self._watched_badge.remove_css_class("dark")
        
        # Reset labels visibility
        self._year_lbl.set_visible(True)
        self._status_lbl.set_visible(True)
        self._watched_lbl.set_visible(False)

    @Gtk.Template.Callback('_on_poster_btn_clicked')
    def _on_poster_btn_clicked(self, user_data: object | None) -> None:
        if self.content:
            self.emit('clicked', self.content)

