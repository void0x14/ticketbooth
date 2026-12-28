# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

from gettext import gettext as _
from typing import List

from gi.repository import Adw, GObject, Gtk

from .. import shared  # type: ignore
from ..models.episode_model import EpisodeDraft
from ..pages.edit_episode_page import EditEpisodeNavigationPage
from ..widgets.episode_row import EpisodeRow


@Gtk.Template(resource_path=shared.PREFIX + '/ui/dialogs/edit_season.ui')
class EditSeasonDialog(Adw.Dialog):
    """
    This class represents the window to edit a season.

    Properties:
        None

    Methods:
        update_episodes_ui(): rebuilds the ui to reflect changes to episodes

    Signals:
        edit-saved (title: str, poster_uri: str, episodes: List[EpisodeDraft]): emitted on save
    """

    __gtype_name__ = 'EditSeasonDialog'

    _navigation_view = Gtk.Template.Child()
    _save_btn = Gtk.Template.Child()
    _poster = Gtk.Template.Child()
    _title_entry = Gtk.Template.Child()
    _episodes_group = Gtk.Template.Child()

    __gsignals__ = {
        'edit-saved': (GObject.SIGNAL_RUN_FIRST, None, (str, str, object,)),
    }

    def __init__(self,
                 parent: Gtk.Window,
                 title: str = _('Season'),
                 poster_uri: str = f'resource://{shared.PREFIX}/blank_poster.jpg',
                 episodes: List[EpisodeDraft] | None = None):

        super().__init__()
        self.parent = parent

        self._title = title
        self._poster_uri = poster_uri
        # Immutable drafts can be shared; the list must be private until Save.
        self._episodes = list(episodes or ())
        self._episode_rows = []

    @Gtk.Template.Callback('_on_map')
    def _on_map(self, user_data: object | None) -> None:
        """
        Callback for "map" signal.
        Sets the title text and poster image, populates the episode data.

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """

        self._title_entry.set_text(self._title)
        if self._poster_uri.startswith('file'):
            self._poster.set_image(self._poster_uri)

        self._title_entry.grab_focus()

        self.update_episodes_ui()

    @Gtk.Template.Callback('_on_title_entry_changed')
    def _on_title_entry_changed(self, user_data: object | None) -> None:
        """
        Callback for "changed" signal.
        Wrapper around self._enable_save_btn().

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """

        self._enable_save_btn()

    def _enable_save_btn(self) -> None:
        """
        Checks whether the "save" button should be made active or not.

        Args:
            None

        Returns:
            None
        """

        if self._title_entry.get_text() and len(self._episodes) > 0:
            self._save_btn.set_sensitive(True)
            return

        self._save_btn.set_sensitive(False)

    @Gtk.Template.Callback('_on_save_btn_clicked')
    def _on_save_btn_clicked(self, user_data: object | None) -> None:
        """
        Callback for "clicked" signal.
        Emits the "edit-saved" signal and closes the window.

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """

        self.emit('edit-saved', self._title_entry.get_text(), self._poster.get_uri(), self._episodes)
        self.close()

    @Gtk.Template.Callback('_on_add_btn_clicked')
    def _on_add_btn_clicked(self, user_data: object | None) -> None:
        """
        Callback for "clicked" signal.
        Shows the "edit episode" page.

        Args:
            user_data (object or None): user data passed to the callback.

        Returns:
            None
        """

        edit_episode_page = EditEpisodeNavigationPage(episode_number=len(self._episodes)+1)
        edit_episode_page.connect('edit-saved', self._on_episode_saved)
        self._navigation_view.push(edit_episode_page)

    def _on_episode_saved(self,
                          source: Gtk.Widget,
                          title: str,
                          episode_number: int,
                          runtime: int,
                          overview: str,
                          still_uri: str,
                          watched: bool) -> None:
        """
        Callback for "edit-saved" signal.
        Add a fresh draft with no previous local ID.

        Args:
            source (Gtk.Widget): caller widget
            title (str): epiosode title
            episode_number (int): episode number
            runtime (int): episode runtime in minutes
            overview (str): episode overview
            still_uri (str): episode still uri

        Returns:
            None
        """

        self._episodes.append(EpisodeDraft(title, episode_number, runtime, overview, still_uri, watched))
        self.update_episodes_ui()

    def update_episodes_ui(self) -> None:
        """
        Rebuilds the ui to reflect changes to episodes.

        Args:
            None

        Returns:
            None
        """

        for row in self._episode_rows:
            self._episodes_group.remove(row)
        self._episode_rows = [EpisodeRow(draft, editable=True) for draft in self._episodes]
        for row in self._episode_rows:
            self._episodes_group.add(row)
        self._enable_save_btn()

    def replace_episode(self, draft: EpisodeDraft, updated: EpisodeDraft | None) -> None:
        """Replace or delete exactly the selected draft, without reordering."""
        index = self._episodes.index(draft)
        if updated is None:
            del self._episodes[index]
        else:
            self._episodes[index] = updated
        self.update_episodes_ui()
