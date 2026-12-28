# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from datetime import datetime, timedelta
from typing import List

from gi.repository import GLib, GObject

import src.providers.local_provider as local

from .. import shared  # type: ignore
from ..providers import images, series_progress
from ..providers.title_source import TitleSource, from_library
from ..models.language_model import LanguageModel
from ..models.season_model import SeasonModel


class SeriesModel(GObject.GObject):
    """
    This class represents a series object stored in the db.

    Properties:
        add_date (str): date of addition to the db (ISO format)
        backdrop_path (str): uri of the background image
        color (bool): color of the poster badges, False being dark
        created_by (List[str]): list of creators
        episodes_number (int): number of total episodes
        genres (List[str]): list of genres
        id (str): series id
        in_production (bool): whether the series is still in production
        last_air_date (str): the date of the last aired episode
        manual (bool): if the series is added manually
        new_release (bool): whether the has seen a new release since the last check
        next_air_date (str) : used to notify user on upcoming releases
        original_language (LanguageModel): LanguageModel of the original language
        original_title (str): series title in original language
        overview (str): series overview
        poster_path (str): uri of the poster image
        recent_change (bool): indicates that new/soon_release has chagned in the last check
        release_date (str): first air date in YYYY-MM-DD format
        seasons_number (int): number of total seasons
        seasons (List[SeasonModel]): list of SeasonModels
        status (str): series status
        tagline (str): series tagline
        title (str): series title
        watched (bool): whether the released episodes are all watched
        activate_notification (bool): whether the series should be checked for new releases
        notes (str): user notes

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'SeriesModel'
    activate_notification = GObject.Property(type=bool, default=False)
    add_date = GObject.Property(type=str, default='')
    backdrop_path = GObject.Property(type=str, default='')
    color = GObject.Property(type=bool, default=True)
    created_by = GObject.Property(type=GLib.strv_get_type())
    episodes_number = GObject.Property(type=int, default=0)
    genres = GObject.Property(type=GLib.strv_get_type())
    id = GObject.Property(type=str, default='')
    in_production = GObject.Property(type=bool, default=True)
    last_air_date = GObject.Property(type=str, default='')
    last_episode_number = GObject.Property(type=str, default='')
    manual = GObject.Property(type=bool, default=False)
    new_release = GObject.Property(type=bool, default=False)
    next_air_date = release_date = GObject.Property(type=str, default='')
    original_language = GObject.Property(type=LanguageModel)
    original_title = GObject.Property(type=str, default='')
    overview = GObject.Property(type=str, default='')
    poster_path = GObject.Property(type=str, default='')
    recent_change = GObject.Property(type=bool, default=False)
    release_date = GObject.Property(type=str, default='')
    seasons_number = GObject.Property(type=int, default=0)
    # =============================================================================
    # LAZY LOADING CHANGE
    # =============================================================================
    # OLD: seasons = GObject.Property(type=object)
    # NEW: _seasons private variable, seasons property via getter
    # 
    # WHY LAZY LOADING?
    # - User has 482 series
    # - Each series has average 5 seasons, 50 episodes
    # - Loading all at startup = 24,000+ objects = SLOW + HIGH RAM
    # - Lazy loading = Only load what's displayed = FAST + LOW RAM
    # =============================================================================
    _seasons = None  # Private variable: Season list (initially empty)
    _seasons_loaded = False  # Flag: Have seasons been loaded?
    _seasons_from_api = False  # Flag: Did it come from TMDB?
    soon_release = GObject.Property(type=bool, default=False)
    status = GObject.Property(type=str, default='')
    tagline = GObject.Property(type=str, default='')
    title = GObject.Property(type=str, default='')
    watched = GObject.Property(type=bool, default=False)
    notes = GObject.Property(type=str, default='')

    @property
    def is_open(self) -> bool:
        return series_progress.series_is_open(self.in_production, self.status, self.next_air_date, self.manual)

    @property
    def completed(self) -> bool:
        return self.watched and not self.is_open

    def released_episodes(self, season_number: int, episodes) -> list:
        latest = series_progress.last_aired(self.last_episode_number)
        return [episode for episode in episodes
                if series_progress.episode_is_available(
                    self.manual, latest, self.last_air_date, self.next_air_date,
                    self.status, self.release_date, season_number, episode.number)]

    @property
    def seasons(self):
        """
        Returns season list (with Lazy Loading).
        
        =============================================================================
        HOW DOES LAZY LOADING WORK?
        =============================================================================
        
        1. FIRST ACCESS:
           - If _seasons_loaded = False
           - Load from database (get_all_seasons)
           - Save to _seasons
           - Set _seasons_loaded = True
        
        2. SUBSEQUENT ACCESSES:
           - _seasons_loaded = True
           - Return directly from _seasons (no database access!)
        
        Python's @property decorator:
        - Allows us to use function like a variable
        - Writing series.seasons runs this function
        - No parentheses needed!
        
        Returns:
            List[SeasonModel]: Season list
        """
        # If from TMDB, already loaded, return directly
        if self._seasons_from_api:
            return self._seasons
        
        # If not loaded yet, load now (lazy loading)
        if not self._seasons_loaded:
            # Load seasons from database
            # Importing local module here (to avoid circular import)
            from ..providers import local_provider as local
            self._seasons = local.LocalProvider.get_all_seasons(self.id)
            self._seasons_loaded = True
        
        return self._seasons
    
    @seasons.setter
    def seasons(self, value):
        """
        Sets the season list.
        
        This setter is used when:
        - Adding new series from TMDB (_parse_seasons result)
        - Editing manual series
        - Clearing cache (value = None)
        
        Args:
            value: New season list or None
        """
        self._seasons = value
        # If value is assigned, consider it loaded
        self._seasons_loaded = value is not None

    @property
    def source(self) -> TitleSource | None:
        return from_library('series', self.id, self.manual)

    def __init__(self, d=None, t=None):
        super().__init__()

        if d is not None:
            self.add_date = datetime.now()
            self.backdrop_path = images.backdrop(d['backdrop_path'])
            self.created_by = self._parse_creators(api_dict=d['created_by'])
            self.episodes_number = d['number_of_episodes']
            self.genres = self._parse_genres(api_dict=d['genres'])
            self.id = d['id']
            self.in_production = d['in_production']
            self.last_air_date = d['last_air_date'] if d['last_air_date'] else ""
            # NULL CHECK: TMDB sometimes returns null for last_episode_to_air
            if d.get('last_episode_to_air'):
                self.last_episode_number = f"{d['last_episode_to_air']['season_number']}.{d['last_episode_to_air']['episode_number']}"
            else:
                self.last_episode_number = ""
            self.manual = False
            self.new_release = False
            next_episode_to_air = d['next_episode_to_air']
            if next_episode_to_air == None:
                self.next_air_date = ""
            else:
                self.next_air_date = next_episode_to_air['air_date']
            self.original_language = local.LocalProvider.get_language_by_code(
                d['original_language'])  # type: ignore
            self.original_title = d['original_name']
            self.overview = re.sub(r'\s{2}', ' ', d['overview'])
            # Here the color is also set since it was easy to hook it into the poster download
            self.poster_path, self.color = images.poster(d['poster_path'])
            self.recent_change = False
            self.release_date = d['first_air_date']
            self.seasons_number = d['number_of_seasons']
            # =============================================================================
            # Load seasons from TMDB immediately (new series is being added)
            # Not using lazy loading because all info came from TMDB
            # =============================================================================
            self._seasons_from_api = True  # Mark as from TMDB
            self.seasons = self._parse_seasons(d['seasons'])
            self.status = d['status']
            self.tagline = d['tagline']
            self.title = d['name']
            self.watched = False
            self.activate_notification = self.in_production
            if self.next_air_date != '':
                threshold = shared.SOON_RELEASE_THRESHOLD_SERIES
                self.soon_release = datetime.strptime(
                    self.next_air_date, '%Y-%m-%d') < datetime.now() + timedelta(days=threshold)
            else:
                self.soon_release = False
            self.notes = ''
        else:
            self.activate_notification = t["activate_notification"] # type: ignore
            self.add_date = t["add_date"]  # type: ignore
            self.backdrop_path = t["backdrop_path"]  # type: ignore
            self.created_by = self._parse_creators(
                db_str=t["created_by"])  # type: ignore
            self.color = t["color"]  # type: ignore
            self.episodes_number = t["episodes_number"]  # type: ignore
            self.genres = self._parse_genres(
                db_str=t["genres"])  # type: ignore
            self.id = t["id"]  # type: ignore
            self.in_production = t["in_production"]  # type: ignore
            self.last_air_date = t["last_air_date"]  # type: ignore
            self.last_episode_number = t["last_episode_number"]  # type: ignore
            self.manual = t["manual"]  # type: ignore
            self.new_release = t["new_release"]
            self.next_air_date = t["next_air_date"]
            self.original_language = local.LocalProvider.get_language_by_code(
                t["original_language"])  # type: ignore
            self.original_title = t["original_title"]  # type: ignore
            self.overview = t["overview"]  # type: ignore
            self.poster_path = t["poster_path"]  # type: ignore
            self.recent_change = t["recent_change"]  # type: ignore
            self.release_date = t["release_date"]  # type: ignore
            self.seasons_number = t["seasons_number"]  # type: ignore
            self.soon_release = t["soon_release"]  # type: ignore
            self.status = t["status"]  # type: ignore
            self.tagline = t["tagline"]  # type: ignore
            self.title = t["title"]  # type: ignore
            self.watched = t["watched"]  # type: ignore

            # =============================================================================
            # LAZY LOADING - Loading from database
            # =============================================================================
            # OLD CODE (LOADED IMMEDIATELY - SLOW):
            # self.seasons = local.LocalProvider.get_all_seasons(self.id)
            #
            # NEW CODE (LAZY - FAST):
            # Not loading seasons! _seasons and _seasons_loaded default to
            # None and False. When user accesses seasons property
            # it will be loaded automatically (@property getter)
            #
            # If t["seasons"] exists (len 28), assign directly
            # =============================================================================
            if len(t) == 28:    # type: ignore
                self.seasons = t["seasons"]  # type: ignore
            # else case: do nothing - lazy loading will kick in
                
            self.notes = t["notes"]  # type: ignore

    def _parse_genres(self, api_dict: dict = {}, db_str: str = '') -> List[str]:
        """
        Function to parse genres into a list of strings. Genres are provided by the TMDB API as a dict and are stored in the local db as a comma-separated string.
        Providing both arguments is an error.

        Args:
            from_api (dict): dict from TMDB API
            from_db (str): string from local db

        Returns:
            list of strings
        """

        genres = []

        if api_dict:
            for genre in api_dict:
                genres.append(genre['name'])
            return genres

        if db_str:
            return db_str.split(',')

        return genres

    def _parse_creators(self, api_dict: dict = {}, db_str: str = '') -> List[str]:
        """
        Function to parse the creators into a list of strings. Creators are provided by the TMDB API as a dict and are stored in the local db as a comma-separated string.
        Providing both arguments is an error.

        Args:
            from_api (dict): dict from TMDB API
            from_db (str): string from local db

        Returns:
            list of strings
        """

        creators = []
        if api_dict:
            for creator in api_dict:
                creators.append(creator['name'])
            return creators

        if db_str:
            return db_str.split(',')

        return creators

    def _parse_seasons(self, api_dict: dict) -> List[SeasonModel]:
        """
        Function to parse the seasons data into a list of SeasonModels.

        Args:
            api_dict (dict): dict from TMDB API

        Returns:
            list of SeasonModel
        """

        seasons = []

        source = self.source
        for season in api_dict:
            seasons.append(SeasonModel(source=source, d=season))
        return seasons
