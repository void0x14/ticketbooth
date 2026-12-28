# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from typing import List

from gi.repository import GObject

import src.providers.local_provider as local
import src.providers.tmdb_provider as tmdb

from ..providers import images
from ..providers.title_source import TitleSource
from ..models.episode_model import EpisodeModel


class SeasonModel(GObject.GObject):
    """
    This class represents a season object stored in the db.

    Properties:
        episodes (List[EpisodeModel]): list of episodes in self
        episodes_number (int): number of episodes in self
        id (str): season id
        number (int): season number
        overview (str): season overview
        poster_path (str): uri of the season's poster
        show_id (int):  id of the show the searies belongs to
        title (str): season title

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'SeasonModel'

    # =============================================================================
    # LAZY LOADING CHANGE - EPISODES
    # =============================================================================
    # OLD: episodes = GObject.Property(type=object)
    # NEW: _episodes private variable, episodes property via getter
    # 
    # WHY?
    # - Each season contains average 10-20 episodes
    # - 482 series × 5 seasons × 10 episodes = ~24,000 EpisodeModel
    # - Loading all at startup is very slow and RAM consuming
    # - Lazy loading: Only load when needed
    # =============================================================================
    _episodes = None  # Private: Episode list
    _episodes_loaded = False  # Flag: Loaded?
    _episodes_from_api = False  # Flag: From TMDB?

    episodes_number = GObject.Property(type=int, default=0)
    id = GObject.Property(type=str, default='')
    number = GObject.Property(type=int, default=0)
    overview = GObject.Property(type=str, default='')
    poster_path = GObject.Property(type=str, default='')
    show_id = GObject.Property(type=str, default='')
    title = GObject.Property(type=str, default='')

    @property
    def episodes(self):
        """
        Returns episode list (with Lazy Loading).
        
        Thanks to @property decorator:
        - Writing season.episodes runs this function
        - No parentheses needed, used like a variable
        
        Returns:
            List[EpisodeModel]: Episode list
        """
        # If from TMDB, return directly
        if self._episodes_from_api:
            return self._episodes
        
        # If not loaded yet, load now
        if not self._episodes_loaded:
            from ..providers import local_provider as local
            self._episodes = local.LocalProvider.get_season_episodes(
                self.show_id, self.number)
            self._episodes_loaded = True
        
        return self._episodes
    
    @episodes.setter
    def episodes(self, value):
        """
        Sets the episode list.
        
        Args:
            value: New episode list or None
        """
        self._episodes = value
        self._episodes_loaded = value is not None

    def __eq__(self, other) -> bool:
        """
        Custom comparing fuction, overrides '==' operator.

        Args:
            other: object to compare to

        Returns:
            bool result of the operation
        """

        if type(other) is not SeasonModel:
            return False

        if (self.episodes_number == other.episodes_number and
            self.id == other.id and
            self.number == other.number and
            self.overview == other.overview and
            self.poster_path == other.poster_path and
            self.show_id == other.show_id and
                self.title == other.title):
            return True
        else:
            return False

    def __init__(self, source: TitleSource | None = None, d=None, t=None):
        super().__init__()

        if d is not None:
            if source is None or source.kind != 'series':
                raise ValueError('Expected a series source')
            show_id = source.library_id
            self.episodes_number = d['episode_count']
            self.id = d['id']
            self.number = d['season_number']
            self.overview = re.sub(r'\s{2}', ' ', d['overview'])
            self.poster_path = images.season_poster(d['poster_path'], show_id, self.number)
            self.title = d['name']
            self.show_id = show_id

            # =============================================================================
            # Load episodes from TMDB immediately (new season is being added)
            # =============================================================================
            self._episodes_from_api = True
            self.episodes = self._parse_episodes(
                tmdb.TMDBProvider.get_season_episodes(source, self.number))
        else:
            self.episodes_number = t[0]  # type: ignore
            self.id = t[1]  # type: ignore
            self.number = t[2]  # type: ignore
            self.overview = t[3]  # type: ignore
            self.poster_path = t[4]  # type: ignore
            self.title = t[5]  # type: ignore
            self.show_id = t[6]  # type: ignore

            # =============================================================================
            # LAZY LOADING - Loading from database
            # =============================================================================
            # OLD: self.episodes = local.LocalProvider.get_season_episodes(...)
            # NEW: Not loading, leaving it to @property getter
            # =============================================================================
            if len(t) == 8:  # type: ignore
                self.episodes = t[7]    # type: ignore
            # else: Lazy loading - will be loaded on first access

    def _parse_episodes(self, episodes: dict) -> List[EpisodeModel]:
        """
        Parses episode data comming from tmdb into a list of EpisodeModels.

        Args:
            episodes (dict): dict from the api

        Returns:
            List of EpisodeModels
        """

        episode_list = []

        for episode in episodes:
            episode_list.append(EpisodeModel(d=episode))
        return episode_list
