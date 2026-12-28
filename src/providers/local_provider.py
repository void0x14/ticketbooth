# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import functools
import logging
import os
import shutil
import sqlite3
from typing import List
from pathlib import Path
from PIL import Image, ImageStat
from datetime import datetime, timedelta

from .. import shared  # type: ignore
from . import library_schema, series_progress
from .library_archive import export_library, import_library, next_manual_id
from .title_source import TitleSource
from .tmdb_client import TMDBNotFoundError
from ..models.episode_model import EpisodeModel
from ..models.language_model import LanguageModel
from ..models.movie_model import MovieModel
from ..models.season_model import SeasonModel
from ..models.series_model import SeriesModel
from ..providers.tmdb_provider import TMDBProvider as tmdb


# =============================================================================
# DATA PROVIDER (LOCAL PROVIDER)
# =============================================================================
# This class manages all communication between the application and SQLite database.
#
# WHY SQLITE?
# - Industry standard for local data storage. Single file, portable.
#
# ARCHITECTURAL LOGIC:
# 1. create_tables: Table existence is checked when app starts.
# 2. update_series_table: Database schema (columns) is updated (Migration).
# 3. @staticmethod: Called directly like a function without creating class instance.
# =============================================================================
class LocalProvider:
    """
    This class provides methods to interface with the local db.

    Properties:
        None

    Methods:
        create_movies_table(): Creates the table used to store movie details in a local database
        create_series_table(): Creates the table used to store tv series details in a local database
        create_languages_table(): Creates the table used to store the available languages in a local database
        create_tables(): Convenience method to create all tables with a single call
        update_series_table(): Checks for missing and adds new columns to the database
        add_language(language: LanguageModel): Inserts the provided LanguageModel in the languages table
        add_movie(movie: MovieModel): Inserts a movie in the movies table.
        add_series(serie: SeriesModel): Inserts a series and its seasons and episodes.
        add_content(source: TitleSource): Retrieves and stores an external title.
        get_by_source(source: TitleSource): Looks up an external title in this library.
        get_language_by_code(iso_code: str): Retrieves a language from the db via its iso_639_1 code.
        get_movie_by_id(id: str): Retrieves a movie from the db via its id
        get_all_movies(): Retrieves all movies from the db
        mark_watched_movie(id: str, status: bool): Sets the watched flag on the movie with the provided id.
        delete_movie(id: str): Deletes the movie with the provided id, removing associated files too.
        get_all_seasons(show: str): Retrieves metadata for all seasons of a show.
        get_season_episodes(show: str, season_number: int): Retrieves the episodes for a season of a show
        get_series_by_id(id: str): Retrieves the series with the provided id.
        get_all_series(): Retrieves all tv series from the db.
        mark_watched_season(id: str, season: int, watched: bool): Updates the season's released episodes
            itself.
        delete_series(id: str): Deletes the tv series with the provided id, removing associated files too.
        get_all_languages(): Retrieves all languages from the db.
        get_next_manual_movie(): Calculates the next id for a manually added movie.
        get_next_manual_series(): Calculates the next id for a manually added tv series.
        get_next_manual_season(): Calculates the next id for a manually added season.
        get_next_manual_episode(): Calculates the next id for a manually added episode.
        get_language_by_name(name: str): Retrieves a language from the db via its name.
        update_movie(old: MovieModel, new: MovieModel): Updates a movie with new data.
        mark_watched_episode(id: str, watched: bool): Sets the watched flag on the specified episode.
        get_episode_by_id(id: str): Retrieves an episode from the db via its id.
        set_notification_list_status(id: int, value: bool):  Sets the activate_notification field of the given content to value
        get_notification_list_status(id: int): Returns if the content given by the id is on the notification list
        set_new_release_status(id: int, value: bool): Sets the new_release field of the given content to value
        get_new_release_status(id: int): Returns if the content given by the id has had a new release
        set_soon_release_status(id: int, value: bool): Sets the soon_release field of the given content to value
        get_soon_release_status(id: int): Returns if the content given by the id has a new release soon
        export_data(path: Path): Exports the database a zip archive to the given path
    """

    @staticmethod
    def create_movies_table() -> None:
        """
        Creates the table used to store movie details in a local database.

        Args:
            None

        Returns:
            None
        """

        with sqlite3.connect(shared.db) as connection:
            logging.debug('[db] Create movie table')
            connection.execute(library_schema.MOVIES)
            connection.commit()

    @staticmethod
    def create_series_table() -> None:
        """
        Creates the table used to store tv series details in a local database.

        Args:
            None

        Returns:
            None
        """

        with sqlite3.connect(shared.db) as connection:
            logging.debug('[db] Create series, seasons, and episodes tables')
            connection.execute(library_schema.SERIES)
            connection.execute(library_schema.SEASONS)
            connection.execute(library_schema.EPISODES)
            connection.execute(library_schema.EPISODE_AIR_DATES)
            connection.commit()

    @staticmethod
    def _migration_artwork(uri: str) -> str:
        """Only relocate a missing release asset if the debug copy actually exists."""
        if not shared.DEBUG or not uri or not uri.startswith('file://'):
            return uri
        release = shared.APP_ID.removesuffix('.Devel')
        relocated = uri.replace(f'/{release}/data/', f'/{shared.APP_ID}/data/', 1)
        if relocated != uri and not Path(uri[7:]).is_file() and Path(relocated[7:]).is_file():
            return relocated
        return uri

    @staticmethod
    def update_series_table() -> None:
        """
        Update the series table to add new data needed for notifications
        Args:
            None

        Returns:
            None
        """

        with sqlite3.connect(shared.db) as connection:

            connection.execute("BEGIN IMMEDIATE")
            # Legacy migration reads every season before the library is shown.
            library_schema.prepare_series_indexes(connection)
            sql = """pragma table_info(series)"""
            result = connection.cursor().execute(sql).fetchall()

            if not any(item[1] == "notes" for item in result):
                sql = """ALTER TABLE series
                            ADD notes TEXT
                            DEFAULT '';"""
                connection.cursor().execute(sql)

            if not any(item[1] == "last_air_date" for item in result):
                sql = """ALTER TABLE series
                            ADD last_air_date TEXT
                            DEFAULT '';"""
                connection.cursor().execute(sql)

            add_color = not any(item[1] == "color" for item in result)
            if add_color:
                sql = """ALTER TABLE series
                            ADD color BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "new_release" for item in result):
                sql = """ALTER TABLE series
                            ADD new_release BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "recent_change" for item in result):
                sql = """ALTER TABLE series
                            ADD recent_change BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "next_air_date" for item in result):
                sql = """ALTER TABLE series
                            ADD next_air_date TEXT
                            DEFAULT '';"""
                connection.cursor().execute(sql)

            if not any(item[1] == "soon_release" for item in result):
                sql = """ALTER TABLE series
                            ADD soon_release BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            add_notifications = not any(item[1] == "activate_notification" for item in result)
            if add_notifications:
                sql = """ALTER TABLE series
                            ADD activate_notification BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "last_episode_number" for item in result):
                sql = """ALTER TABLE series
                            ADD last_episode_number TEXT
                            DEFAULT ('');"""
                connection.cursor().execute(sql)

            # An interrupted online refresh may repeat this migration. Never
            # recompute user choices or load every episode on a retry.
            if not (add_color or add_notifications or shared.DEBUG):
                return

            sql = """SELECT * FROM series;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql)

            for entry in result:
                backdrop = LocalProvider._migration_artwork(entry["backdrop_path"])
                poster = LocalProvider._migration_artwork(entry["poster_path"])
                color = entry["color"]
                if add_color and poster and poster.startswith('file://'):
                    color = LocalProvider.compute_badge_color(Path(poster[7:]))
                activate_notification = entry["in_production"] if add_notifications else entry["activate_notification"]

                sql = """UPDATE series SET activate_notification = ?, backdrop_path = ?, poster_path = ?, color = ? WHERE id = ?;"""
                connection.execute(sql, (
                    activate_notification,
                    backdrop,
                    poster,
                    color,
                    entry["id"],
                ))

    @staticmethod
    def update_movies_table() -> None:

        with sqlite3.connect(shared.db) as connection:

            connection.execute("BEGIN IMMEDIATE")
            sql = """pragma table_info(movies)"""
            result = connection.cursor().execute(sql).fetchall()

            if not any(item[1] == "notes" for item in result):
                sql = """ALTER TABLE movies
                            ADD notes TEXT
                            DEFAULT '';"""
                connection.cursor().execute(sql)

            add_color = not any(item[1] == "color" for item in result)
            if add_color:
                sql = """ALTER TABLE movies
                            ADD color BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "recent_change" for item in result):
                sql = """ALTER TABLE movies
                            ADD recent_change BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            add_notifications = not any(item[1] == "activate_notification" for item in result)
            if add_notifications:
                sql = """ALTER TABLE movies
                            ADD activate_notification BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "new_release" for item in result):
                sql = """ALTER TABLE movies
                            ADD new_release BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not any(item[1] == "soon_release" for item in result):
                sql = """ALTER TABLE movies
                            ADD soon_release BOOLEAN
                            DEFAULT (0);"""
                connection.cursor().execute(sql)

            if not (add_color or add_notifications or shared.DEBUG):
                return

            sql = """SELECT * FROM movies;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql)
            for entry in result:
                backdrop = LocalProvider._migration_artwork(entry["backdrop_path"])
                poster = LocalProvider._migration_artwork(entry["poster_path"])
                color = entry["color"]
                if add_color and poster and poster.startswith('file://'):
                    color = LocalProvider.compute_badge_color(Path(poster[7:]))
                if not add_notifications:
                    activate_notification = entry["activate_notification"]
                elif entry["release_date"] and len(entry["release_date"]) == 10:
                    activate_notification = datetime.strptime(
                        entry["release_date"], '%Y-%m-%d') > datetime.now()
                else:
                    activate_notification = False

                sql = """UPDATE movies SET activate_notification = ?, backdrop_path = ?, poster_path = ?, color = ? WHERE id = ?;"""
                connection.execute(sql, (
                    activate_notification,
                    backdrop,
                    poster,
                    color,
                    entry["id"],))

    @staticmethod
    def compute_badge_color(poster_path: Path) -> bool:
        """
        Computes badge color based on poster corner brightness.
        Returns True for light badge (dark background), False otherwise.
        """
        color_light = False
        try:
            with Image.open(poster_path) as im:
                box = (im.size[0]-175, 0, im.size[0], 175)
                region = im.crop(box)
                try:
                    median = ImageStat.Stat(region).median
                    if sum(median) < 3 * 128:
                        color_light = True
                finally:
                    region.close()
        except (OSError, IOError):
            pass
        return color_light

    @staticmethod
    def create_languages_table() -> None:
        """
        Creates the table used to store the available languages in a local database.
        Not implemented yet.

        Args:
            None

        Returns:
            None
        """

        with sqlite3.connect(shared.db) as connection:
            logging.debug('[db] Create languages table')
            connection.execute(library_schema.LANGUAGES)
            connection.commit()

    @staticmethod
    def create_tables() -> None:
        """
        Convenience method to create all tables with a single call.

        Args:
            None

        Returns:
            None
        """

        LocalProvider.create_movies_table()
        LocalProvider.create_series_table()
        LocalProvider.create_languages_table()

    @staticmethod
    def prepare_library() -> None:
        """Upgrade existing libraries on desktop startup, never during export."""
        with sqlite3.connect(shared.db) as connection:
            library_schema.prepare_library(connection)
            library_schema.prepare_series_indexes(connection)
            version, = connection.execute('PRAGMA user_version').fetchone()
            if version >= series_progress.DB_VERSION:
                return
            if not connection.in_transaction:
                connection.execute('BEGIN IMMEDIATE')
            version, = connection.execute('PRAGMA user_version').fetchone()
            if version < series_progress.DB_VERSION:
                series_progress.normalize_progress(connection)
                connection.execute(f'PRAGMA user_version = {series_progress.DB_VERSION}')

    @staticmethod
    def manual_series_identity(series_id: str):
        with sqlite3.connect(shared.db) as connection:
            connection.execute('BEGIN')
            return library_schema.manual_series_identity(connection, series_id)

    @staticmethod
    def update_languages() -> None:
        """Fetch before locking SQLite, then publish all languages together."""
        languages = tmdb.get_languages()
        with sqlite3.connect(shared.db) as connection:
            connection.executemany(
                """INSERT INTO languages (iso_639_1, name) VALUES (?, ?)
                   ON CONFLICT(iso_639_1) DO UPDATE SET name = excluded.name""",
                ((item['iso_639_1'], item['name'] or item['english_name']) for item in languages))
        LocalProvider.get_language_by_code.cache_clear()

    @staticmethod
    def add_language(language: LanguageModel) -> int | None:
        """
        Inserts the provided LanguageModel in the languages table.

        Args:
            language: a LanguageModel to insert

        Returns:
            lastrowid: int or None containing the id of the last inserted row
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """INSERT INTO languages VALUES (?, ?)
                     ON CONFLICT(iso_639_1) DO UPDATE SET name = excluded.name;"""
            result = connection.cursor().execute(sql, (language.iso_name, language.name))
            connection.commit()
            logging.debug(f'[db] Add {language.name}: {result.lastrowid}')
        LocalProvider.get_language_by_code.cache_clear()
        return result.lastrowid

    @staticmethod
    def add_movie(movie: MovieModel) -> int | None:
        """Insert a movie without querying the provider."""
        with sqlite3.connect(shared.db) as connection:
            library_schema.ensure_title_columns(connection, 'movies')
            sql = """INSERT INTO movies (
                activate_notification,
                add_date,
                backdrop_path,
                budget,
                color,
                genres,
                id,
                manual,
                new_release,
                original_language,
                original_title,
                overview,
                poster_path,
                recent_change,
                release_date,
                revenue,
                runtime,
                soon_release,
                status,
                tagline,
                title,
                watched,
                notes
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?);"""
            result = connection.cursor().execute(sql, (
                movie.activate_notification,
                movie.add_date,
                movie.backdrop_path,
                movie.budget,
                movie.color,
                ','.join(movie.genres),
                movie.id,
                movie.manual,
                movie.new_release,
                movie.original_language.iso_name,  # type: ignore
                movie.original_title,
                movie.overview,
                movie.poster_path,
                movie.recent_change,
                movie.release_date,
                movie.revenue,
                movie.runtime,
                movie.soon_release,
                movie.status,
                movie.tagline,
                movie.title,
                movie.watched,
                movie.notes,
            ))
            connection.commit()
            logging.debug(
                f'[db] Add {movie.title}, {movie.release_date}: {result.lastrowid}')
        return result.lastrowid

    @staticmethod
    def add_series(serie: SeriesModel) -> int | None:
        """Insert a new series."""
        return LocalProvider._save_series(serie)

    @staticmethod
    def replace_manual_series(serie: SeriesModel, replace_id: str, original_ids, origins: dict[str, str]):
        """origins maps only retained drafts' new local IDs to their previous IDs."""
        if not serie.manual or original_ids is None:
            raise ValueError('Missing original manual series')
        return LocalProvider._save_series(serie, replace_id=replace_id,
                                          original_ids=original_ids, origins=origins)

    @staticmethod
    def _save_series(serie: SeriesModel, *, replace_id: str | None = None,
                     original_ids=None, origins=None) -> int | None:
        """Commit a show, its seasons and episodes as a single transaction."""
        with sqlite3.connect(shared.db) as connection:
            uid = None
            retained = {}
            if replace_id is not None:
                # Cascade inside this transaction. Any insert error must restore
                # the original show, including episode watch state and notes.
                connection.execute('PRAGMA foreign_keys = ON')
                if serie.id.startswith('M-') or serie.manual:
                    # Manual edits can allocate a different local show number.
                    connection.execute('BEGIN IMMEDIATE')
                    library_schema.prepare_manual_ids(connection)
                    current = library_schema.manual_series_identity(connection, replace_id)
                    if current != original_ids:
                        raise ValueError('Manual series changed while editing')
                    uid, children = current
                    # These preferences are edited outside the metadata form.
                    # Read them under the same lock as the replacement.
                    (serie.notes, serie.activate_notification, serie.new_release,
                     serie.soon_release, serie.recent_change) = connection.execute(
                        """SELECT notes, activate_notification, new_release, soon_release,
                                  recent_change FROM series WHERE id = ?""", (replace_id,)).fetchone()
                    watched = dict(connection.execute(
                        'SELECT id, watched FROM episodes WHERE show_id = ?', (replace_id,)))
                    # Use the current watch flag; the metadata editor cannot
                    # change it, and the original model may have been cached.
                    episodes = [ep for season in serie.seasons for ep in season.episodes]
                    for episode in episodes:
                        previous = origins.get(episode.id)
                        if previous is not None:
                            retained[episode.id] = children.pop(previous)
                            episode.watched = bool(watched[previous])
                    if len(retained) != len(origins):
                        raise ValueError('Invalid episode replacement')
                removed = connection.execute('DELETE FROM series WHERE id = ?', (replace_id,))
                if not removed.rowcount:
                    raise LookupError('Series was removed during refresh')

            library_schema.ensure_title_columns(connection, 'series')
            sql = """INSERT INTO series (
                activate_notification,
                add_date,
                backdrop_path,
                color,
                created_by,
                episodes_number,
                genres,
                id,
                in_production,
                last_air_date,
                last_episode_number,
                manual,
                next_air_date,
                new_release,
                original_language,
                original_title,
                overview,
                poster_path,
                recent_change,
                release_date,
                seasons_number,
                soon_release,
                status,
                tagline,
                title,
                watched,
                notes
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?);"""
            result = connection.cursor().execute(sql, (
                serie.activate_notification,
                serie.add_date,
                serie.backdrop_path,
                serie.color,
                ','.join(serie.created_by),
                serie.episodes_number,
                ','.join(serie.genres),
                serie.id,
                serie.in_production,
                serie.last_air_date,
                serie.last_episode_number,
                serie.manual,
                serie.next_air_date,
                serie.new_release,
                serie.original_language.iso_name,  # type: ignore
                serie.original_title,
                serie.overview,
                serie.poster_path,
                serie.recent_change,
                serie.release_date,
                serie.seasons_number,
                serie.soon_release,
                serie.status,
                serie.tagline,
                serie.title,
                serie.watched,
                serie.notes,
            ))
            if uid is not None:
                library_schema.restore_manual_uid(connection, 'series', serie.id, uid)

            for season in serie.seasons:
                sql = 'INSERT INTO seasons VALUES (?,?,?,?,?,?,?);'
                connection.cursor().execute(sql, (
                    season.episodes_number,
                    season.id,
                    season.number,
                    season.overview,
                    season.poster_path,
                    season.title,
                    season.show_id
                ))

                for episode in season.episodes:
                    sql = 'INSERT INTO episodes VALUES (?,?,?,?,?,?,?,?,?);'
                    connection.cursor().execute(sql, (
                        episode.id,
                        episode.number,
                        episode.overview,
                        episode.runtime,
                        episode.season_number,
                        episode.show_id,
                        episode.still_path,
                        episode.title,
                        episode.watched
                    ))
                    if episode.air_date is not None and not serie.manual:
                        connection.execute(
                            'INSERT INTO episode_air_dates (episode_id, air_date) VALUES (?, ?)',
                            (episode.id, episode.air_date.isoformat()))
                    if episode.id in retained:
                        library_schema.restore_episode_uid(connection, episode.id, uid,
                                                           retained[episode.id])
            series_progress.refresh_progress(connection, serie.id)

        logging.debug('Saved series %s', serie.id)
        return result.lastrowid

    @staticmethod
    def get_by_source(source: TitleSource) -> MovieModel | SeriesModel | None:
        """A local key collision with a manual row is not an external match."""
        lookup = LocalProvider.get_movie_by_id if source.kind == 'movie' else LocalProvider.get_series_by_id
        title = lookup(source.library_id)
        return title if title is not None and title.source == source else None

    @staticmethod
    def fetch_refresh(source: TitleSource) -> MovieModel | SeriesModel | None:
        """Skip unavailable titles in batches, never network or authentication failures."""
        try:
            data = tmdb.get_title(source)
            return MovieModel(data) if source.kind == 'movie' else SeriesModel(data)
        except TMDBNotFoundError:
            # A missing season must not replace the saved show with partial data.
            return None

    @staticmethod
    def add_content(source: TitleSource) -> int | None:
        """Fetch the selected source, keeping movie and series namespaces distinct."""
        data = tmdb.get_title(source)
        if source.kind == 'movie':
            return LocalProvider.add_movie(MovieModel(data))
        return LocalProvider.add_series(SeriesModel(data))

    @staticmethod
    @functools.lru_cache(maxsize=256)
    def get_language_by_code(iso_code: str) -> LanguageModel | None:
        """
        Retrieves a language from the db via its iso_639_1 code.

        Args:
            iso_code (str): iso_639_1 code of the language to look for

        Returns:
            LanguageModel of the requested language or None if not found in db
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM languages WHERE iso_639_1 = ?"""
            result = connection.cursor().execute(sql, (iso_code,)).fetchone()
            if result:
                language = LanguageModel(t=result)
                logging.debug(
                    f'[db] Get language by code {iso_code}: {language.name}')
                return language
            else:
                logging.error(f'[db] Get language by code {iso_code}: {None}')
                return None

    @staticmethod
    def get_movie_by_id(id: str) -> MovieModel | None:
        """
        Retrieves a movie from the db via its id.

        Args:
            id (str): id of the movie to look for

        Returns:
            MovieModel of the requested movie or None if not found in db
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM movies WHERE id = ?;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql, (id,)).fetchone()
            if result:
                movie = MovieModel(t=result)
                logging.debug(
                    f'[db] Get movie id {id}: {movie.title}, {movie.release_date}')
                return movie
            else:
                logging.error(f'[db] Get movie id {id}: None')
                return None

    @staticmethod
    def get_all_movies() -> List[MovieModel]:
        """
        Retrieves all movies from the db.

        Args:
            None

        Returns:
            List of MovieModel or None
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM movies;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(f'[db] Get all movies: {result}')
                movies = []
                for movie in result:
                    movies.append(MovieModel(t=movie))
                return movies
            else:
                logging.debug(f'[db] Get all movies: {[]}')
                return []

    @staticmethod
    def get_all_movies_raw():
        """
        Retrieves all movies from the db as raw dictionaries.
        Does NOT create MovieModel objects - for chunked/GridView loading.

        Returns:
            List of dicts (sqlite3.Row converted) or empty list
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM movies;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(f'[db] Get all movies raw: {len(result)} items')
                return [dict(row) for row in result]
            else:
                logging.debug(f'[db] Get all movies raw: []')
                return []
    @staticmethod
    def get_recent_movies_raw(limit: int = 10):
        """
        Retrieves the most recent movies from the db as raw dictionaries.
        
        Args:
            limit (int): Number of items to retrieve.

        Returns:
            List of dicts.
        """
        with sqlite3.connect(shared.db) as connection:
            # Use rowid to ensure LIFO order even if dates are identical
            sql = """SELECT * FROM movies ORDER BY rowid DESC LIMIT ?;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql, (limit,)).fetchall()
            if result:
                logging.debug(f'[db] Get recent movies raw: {len(result)} items')
                return [dict(row) for row in result]
            else:
                logging.debug(f'[db] Get recent movies raw: []')
                return []

    @staticmethod
    def get_total_movie_count() -> int:
        """
        Returns the total number of movies in the database.
        """
        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT COUNT(*) FROM movies;"""
            result = connection.cursor().execute(sql).fetchone()
            return result[0] if result else 0

    @staticmethod
    def get_recent_series_raw(limit: int = 10):
        """
        Retrieves the most recent series from the db as raw dictionaries.
        
        Args:
            limit (int): Number of items to retrieve.

        Returns:
            List of dicts.
        """
        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM series ORDER BY rowid DESC LIMIT ?;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql, (limit,)).fetchall()
            if result:
                logging.debug(f'[db] Get recent series raw: {len(result)} items')
                return [dict(row) for row in result]
            else:
                logging.debug(f'[db] Get recent series raw: []')
                return []

    @staticmethod
    def get_total_series_count() -> int:
        """
        Returns the total number of series in the database.
        """
        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT COUNT(*) FROM series;"""
            result = connection.cursor().execute(sql).fetchone()
            return result[0] if result else 0

    @staticmethod
    def mark_watched_movie(id: str, watched: bool) -> int | None:
        """
        Sets the watched flag on the movie with the provided id.

        Args:
            id (str): movie id to change
            watched (bool): status to set the flag to

        Returns:
            int or None containing the id of the last modified row
        """

        if watched:
            LocalProvider.set_new_release_status(id, False, movie=True)
            LocalProvider.set_soon_release_status(id, False, movie=True)

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE movies SET watched = ? WHERE id = ?"""
            result = connection.cursor().execute(sql, (watched, id,))
            connection.commit()
            logging.debug(
                f'[db] Mark movie {id} watched {watched}: {result.lastrowid}')
        return result.lastrowid

    @staticmethod
    def delete_movie(id: str) -> int | None:
        """
        Deletes the movie with the provided id, removing associated files too.

        Args:
            id (str): movie id to delete

        Returns:
            int or None containing the id of the last modified row
        """

        logging.debug(f'[db] Movie {id}, delete requested')
        movie = LocalProvider.get_movie_by_id(id)

        if movie.backdrop_path.startswith('file'):  # type: ignore
            os.remove(movie.backdrop_path[7:])      # type: ignore
            logging.debug(f'[db] Movie {id}, deleted backdrop')

        if movie.poster_path.startswith('file'):    # type: ignore
            os.remove(movie.poster_path[7:])        # type: ignore
            logging.debug(f'[db] Movie {id}, deleted poster')

        with sqlite3.connect(shared.db) as connection:
            sql = """DELETE FROM movies WHERE id = ?"""
            result = connection.cursor().execute(sql, (id,))
            connection.commit()
            logging.debug(f'[db] Movie {id}, deleted: {result.lastrowid}')

        return result.lastrowid

    @staticmethod
    def get_all_seasons(show: str) -> List[SeasonModel]:
        """
        Retrieves metadata for all seasons of a show.

        Args:
            show (str): id of the show

        Returns:
            list of SeasonModel
        """

        seasons = []

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT *
                     FROM seasons
                     WHERE show_id = ?
                     ORDER BY number;"""

            results = connection.cursor().execute(sql, (show,)).fetchall()
            if results:
                logging.debug(f'[db] Get all seasons: {results}')
                for result in results:
                    seasons.append(SeasonModel(t=result))
            else:
                logging.debug(f'[db] Get all seasons: {[]}')

            return seasons

    @staticmethod
    def season_watch_states(show: str) -> dict[int, tuple[int, int, int]]:
        """Read counts only; no episode artwork, models or widgets until expansion."""
        with sqlite3.connect(shared.db) as db:
            db.execute('BEGIN')
            return series_progress.season_states(db, show)

    @staticmethod
    def get_season_episodes(show: str, season_num: int) -> List[EpisodeModel]:
        """
        Retrieves the episodes for a season of a show.

        Args:
            show (str): id of the show
            season_num (int): season number

        Returns:
            list of EpisodeModel
        """

        episodes = []

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT episodes.*, air_date
                     FROM episodes LEFT JOIN episode_air_dates ON episode_id = episodes.id
                     WHERE show_id = ? AND
                           season_number = ?
                     ORDER BY number;"""

            results = connection.cursor().execute(sql, (show, season_num,)).fetchall()
            if results:
                logging.debug(
                    f'[db] Get show {show} season {season_num}: {results}')
                for result in results:
                    episodes.append(EpisodeModel(t=result))
            else:
                logging.debug(
                    f'[db] Get show {show} season {season_num}: {[]}')

            return episodes

    @staticmethod
    def get_series_by_id(id: str) -> SeriesModel | None:
        """
        Retrieves the series with the provided id.

        Args:
            id (str): id of the series to retrieve

        Returns:
            SeriesModel for the requested series or None
        """

        with sqlite3.connect(shared.db) as connection:
            connection.row_factory = sqlite3.Row
            sql = 'SELECT * FROM series WHERE id=?;'
            result = connection.cursor().execute(sql, (id,)).fetchone()
            if result:
                serie = SeriesModel(t=result)
                logging.debug(
                    f'[db] Get tv serie id {id}: {serie.title}')
                return serie
            else:
                logging.error(f'[db] Get tv serie id {id}: None')
                return None

    @staticmethod
    def get_all_series() -> List[SeriesModel]:
        """
        Retrieves all tv series from the db.

        Args:
            None

        Returns:
            List of SeriesModel or None
        """
        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM series;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(f'[db] Get all tv series: {result}')
                series = []
                for serie in result:
                    series.append(SeriesModel(t=serie))
                return series
            else:
                logging.debug(f'[db] Get all tv series: {[]}')
                return []

    @staticmethod
    def get_all_series_raw():
        """
        Retrieves all series from the db as raw dictionaries.
        Does NOT create SeriesModel objects - for chunked/GridView loading.

        Returns:
            List of dicts (sqlite3.Row converted) or empty list
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM series;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(f'[db] Get all series raw: {len(result)} items')
                return [dict(row) for row in result]
            else:
                logging.debug(f'[db] Get all series raw: []')
                return []

    @staticmethod
    def get_all_series_notification_list() -> List[SeriesModel]:
        """
        Retrieves all tv series from the notification_list.

        Args:
            None

        Returns:
            List of SeriesModel or None
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM series WHERE activate_notification = 1;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(
                    f'[db] Get all tv series in notification_list: {result}')
                series = []
                for serie in result:
                    series.append(SeriesModel(t=serie))
                return series
            else:
                logging.debug(
                    f'[db] Get all tv series in notification_list: {[]}')
                return []

    @staticmethod
    def get_all_movies_notification_list() -> List[MovieModel]:
        """
        Retrieves all tv series from the notification_list.

        Args:
            None

        Returns:
            List of SeriesModel or None
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT * FROM movies WHERE activate_notification = 1;"""
            connection.row_factory = sqlite3.Row
            result = connection.cursor().execute(sql).fetchall()
            if result:
                logging.debug(
                    f'[db] Get all moviesin notification_list: {result}')
                movies = []
                for movie in result:
                    movies.append(MovieModel(t=movie))
                return movies
            else:
                logging.debug(
                    f'[db] Get all movies in notification_list: {[]}')
                return []

    @staticmethod
    def mark_watched_season(id: str, season: int, watched: bool) -> bool:
        """Change just the released episodes and update progress in one transaction."""
        with sqlite3.connect(shared.db) as connection:
            connection.execute('BEGIN IMMEDIATE')
            meta = series_progress.metadata_for(connection, id)
            if meta is None:
                return False
            rows = connection.execute('SELECT id, season_number, number, watched FROM episodes '
                                      'WHERE show_id = ? AND season_number = ?', (id, season))
            episodes = series_progress.aired_episodes(meta, rows)
            if not episodes:
                return False
            connection.executemany('UPDATE episodes SET watched = ? WHERE id = ?',
                                   ((watched, row[0]) for row in episodes))
            series_progress.refresh_progress(connection, id, mark_notification_read=watched)
            return True

    @staticmethod
    def delete_series(id: str) -> int | None:
        """
        Deletes the tv series with the provided id, removing associated files too.

        Args:
            id (str): tv series id to delete

        Returns:
            int or None containing the id of the last modified row
        """

        logging.debug(f'[db] TV series {id}, delete requested')
        series = LocalProvider.get_series_by_id(id)

        if series.backdrop_path and series.backdrop_path.startswith('file'):   # type: ignore
            try:
                os.remove(series.backdrop_path[7:])       # type: ignore
                logging.debug(f'[db] TV series {id}, deleted backdrop')
            except FileNotFoundError:
                pass

        if series.poster_path.startswith('file'):     # type: ignore
            try:
                os.remove(series.poster_path[7:])         # type: ignore
                logging.debug(f'[db] TV series {id}, deleted poster')
            except FileNotFoundError:
                pass

        if (shared.series_dir/id).is_dir():
            shutil.rmtree(shared.series_dir / id)
            logging.debug(
                f'[db] TV series {id}, deleted folder {shared.series_dir / id}')

        with sqlite3.connect(shared.db) as connection:
            connection.cursor().execute('PRAGMA foreign_keys = ON;')

            sql = """DELETE FROM series WHERE id = ?"""
            result = connection.cursor().execute(sql, (id,))
            connection.commit()
            logging.debug(f'[db] TV series {id}, deleted: {result.lastrowid}')

        return result.lastrowid

    @staticmethod
    def get_all_languages() -> List[LanguageModel]:
        """
        Retrieves all languages from the db.

        Args:
            None

        Returns:
            List of LanguageModel
        """
        with sqlite3.connect(shared.db) as connection:
            sql = 'SELECT * FROM languages ORDER BY iso_639_1'
            result = connection.cursor().execute(sql).fetchall()
            languages = []
            for language in result:
                languages.append(LanguageModel(t=language))
            logging.debug(f'[db] Get all languages: {result}')
            return languages

    @staticmethod
    def get_next_manual_movie() -> str:
        """
        Calculates the next id for a manually added movie.

        Args:
            None

        Returns:
            string with calculated id
        """

        with sqlite3.connect(shared.db) as connection:
            return next_manual_id(connection, "movies")

    @staticmethod
    def get_next_manual_series() -> str:
        """
        Calculates the next id for a manually added tv series.

        Args:
            None

        Returns:
            string with calculated id
        """

        with sqlite3.connect(shared.db) as connection:
            return next_manual_id(connection, "series")

    @staticmethod
    def get_next_manual_season(count: int = 1) -> str:
        """
        Calculates the next id for a manually added season.

        Args:
            count: consecutive season numbers required

        Returns:
            string with calculated id
        """

        with sqlite3.connect(shared.db) as connection:
            return next_manual_id(connection, "seasons", count)

    @staticmethod
    def get_next_manual_episode(count: int = 1) -> str:
        """
        Calculates the next id for a manually added episode.

        Args:
            count: consecutive episode numbers required

        Returns:
            string with calculated id
        """

        with sqlite3.connect(shared.db) as connection:
            return next_manual_id(connection, "episodes", count)

    @staticmethod
    def get_language_by_name(name: str) -> LanguageModel | None:
        """
        Retrieves a language from the db via its name.

        Args:
            name (str):

        Returns:
            LanguageModel of the requested language or None if not found in db
        """

        with sqlite3.connect(shared.db) as connection:
            sql = 'SELECT * FROM languages WHERE name = ?;'
            result = connection.cursor().execute(sql, (name,)).fetchone()
            if result:
                language = LanguageModel(t=result)
                logging.debug(
                    f'[db] Get language by name {name}: {language.iso_name}')
                return language
            else:
                logging.error(f'[db] Get language by name {name}: {None}')
                return None

    @staticmethod
    def update_movie(old: MovieModel, new: MovieModel) -> int | None:
        """
        Updates a movie with new data.

        Args:
            old: movie to be updated
            new: new movie data

        Returns:
            int or None containing the id of the last modified row
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE movies
                     SET 
                         backdrop_path = ?,
                         budget = ?,
                         color = ?,
                         genres = ?,
                         manual = ?,
                         original_language = ?,
                         original_title = ?,
                         overview = ?,
                         poster_path = ?,
                         release_date = ?,
                         revenue = ?,
                         runtime = ?,
                         status = ?,
                         tagline = ?,
                         title = ?
                     WHERE id = ?;
                  """
            result = connection.cursor().execute(sql, (
                new.backdrop_path,
                new.budget,
                new.color,
                ','.join(new.genres),
                new.manual,
                new.original_language.iso_name,  # type: ignore
                new.original_title,
                new.overview,
                new.poster_path,
                new.release_date,
                new.revenue,
                new.runtime,
                new.status,
                new.tagline,
                new.title,
                old.id,
            ))
            connection.commit()
            logging.debug('[db] Updated movie %s', old.id)
        return result.lastrowid

    @staticmethod
    def update_series(old: SeriesModel, new: SeriesModel) -> int | None:
        """
        Updates a series with new data.

        Args:
            old: series to be updated
            new: new series data

        Returns:
            int or None containing the id of the last modified row
        """
        # Materialize lazy models before deleting anything. An indexed lookup
        # also keeps long-running series refreshes linear in the episode count.
        watched = {episode.id for season in old.seasons
                   for episode in season.episodes if episode.watched}
        new.activate_notification = old.activate_notification
        new.add_date = old.add_date
        new.new_release = old.new_release
        new.recent_change = old.recent_change
        new.notes = old.notes

        for season in new.seasons:
            for episode in season.episodes:
                episode.watched = episode.id in watched

        return LocalProvider._save_series(new, replace_id=old.id)

    @staticmethod
    def mark_watched_episode(id: str, watched: bool) -> bool:
        """Toggle a released episode and update series progress atomically."""
        with sqlite3.connect(shared.db, check_same_thread=False) as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT show_id, season_number, number FROM episodes WHERE id = ?',
                                     (id,)).fetchone()
            if row is None:
                return False
            show, season, episode = row
            meta = series_progress.metadata_for(connection, str(show))
            if meta is None or not series_progress.aired_episodes(meta, [(id, season, episode, watched)]):
                return False
            connection.execute('UPDATE episodes SET watched = ? WHERE id = ?', (watched, id))
            series_progress.refresh_progress(connection, str(show), mark_notification_read=watched)
            return True

    @staticmethod
    def get_episode_by_id(id: str) -> EpisodeModel | None:
        """
        Retrieves an episode from the db via its id.

        Args:
            id (str): id of the movie to look for

        Returns:
            EpisodeModel of the requested episode or None if not found in db
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """SELECT episodes.*, air_date
                     FROM episodes LEFT JOIN episode_air_dates ON episode_id = episodes.id
                     WHERE id = ?;"""
            result = connection.cursor().execute(sql, (id,)).fetchone()
            if result:
                episode = EpisodeModel(t=result)
                logging.debug(f'[db] Get episode id {id}: {episode.title}')
                return episode
            else:
                logging.error(f'[db] Get episode id {id}: None')
                return None

    @staticmethod
    def set_notification_list_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Sets notification_list status of the content with the id to value.

        Args:
            id (str): id of the movie to look for
            value (bool): the value to set

        Returns:
            None
        """
        if not movie:
            logging.debug(
                f'[db] TV series {id}, set activation_notification field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE series SET activate_notification = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()
        else:
            logging.debug(
                f'[db] Movie {id}, set activation_notification field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE movies SET activate_notification = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()

    @staticmethod
    def get_notification_list_status(id: int, movie: bool = False) -> bool:
        """
        Returns activate_notification status from the content with given id.

        Args:
            id (str): id of the content to look for

        Returns:
            Bool with the status
        """

        if not movie:
            logging.debug(f'[db] TV series {id}, get notification_list status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT activate_notification FROM series WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]
        else:
            logging.debug(f'[db] Movie {id}, get notification_list status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT activate_notification FROM movies WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]

    @staticmethod
    def set_new_release_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Sets new_release status of the content with the id to value.

        Args:
            id (str): id of the content to look for
            value (bool): the value to set

        Returns:
            Success int or None if not found in db
        """
        if not movie:
            logging.debug(
                f'[db] TV series {id}, set new_release field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE series SET new_release = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()
        else:
            logging.debug(f'[db] movie {id}, set new_release field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE movies SET new_release = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()

    @staticmethod
    def get_new_release_status(id: int, movie: bool = False) -> None:
        """
        Returns new_release status from the content with given id.

        Args:
            id (str): id of the content to look for

        Returns:
            Success int or None if not found in db
        """

        if not movie:
            logging.debug(f'[db] TV series {id}, get new_release status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT new_release FROM series WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]
        else:
            logging.debug(f'[db] movie {id}, get new_release status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT new_release FROM movies WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]

    @staticmethod
    def set_soon_release_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Sets soon_release status of the content with the id to value.

        Args:
            id (str): id of the content to look for
            value (bool): the value to set

        Returns:
            Success int or None if not found in db
        """

        if not movie:
            logging.debug(
                f'[db] TV series {id}, set soon_release field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE series SET soon_release = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()
        else:
            logging.debug(
                f'[db] movie {id}, set soon_release field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE movies SET soon_release = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,)).fetchone()
                connection.commit()

    @staticmethod
    def get_soon_release_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Returns soon_release status from the content with given id.

        Args:
            id (str): id of the content to look for

        Returns:
            Success int or None if not found in db
        """

        if not movie:
            logging.debug(f'[db] TV series {id}, get soon_release status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT soon_release FROM series WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]
        else:
            logging.debug(f'[db] movie {id}, get soon_release status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT soon_release FROM movies WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]

    @staticmethod
    def set_recent_change_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Sets recent_change status of the content with the id to value.

        Args:
            id (str): id of the content to look for
            value (bool): the value to set

        Returns:
            Success int or None if not found in db
        """
        if not movie:
            logging.debug(
                f'[db] TV series {id}, set recent_change field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE series SET recent_change = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,))
                connection.commit()
        else:
            logging.debug(
                f'[db] movie {id}, set recent_change field to {value}')

            with sqlite3.connect(shared.db) as connection:
                sql = """UPDATE movies SET recent_change = ? WHERE id = ?"""
                result = connection.cursor().execute(sql, (value, id,))
                connection.commit()

    @staticmethod
    def get_recent_change_status(id: int, value: bool, movie: bool = False) -> None:
        """
        Returns recent_change status from the content with given id.

        Args:
            id (str): id of the content to look for

        Returns:
            Success int or None if not found in db
        """

        if not movie:
            logging.debug(f'[db] TV series {id}, get recent_change status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT recent_change FROM series WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]
        else:
            logging.debug(f'[db] movie {id}, get recent_change status')

            with sqlite3.connect(shared.db) as connection:
                sql = """SELECT recent_change FROM movies WHERE id = ?;"""
                result = connection.cursor().execute(sql, (id,)).fetchone()
                return result[0]

    @staticmethod
    def reset_recent_change() -> None:
        """
            Sets recent change of all content to False, must be called on application exit
        Args:
            None
        Returns:
            None
        """

        logging.debug(f'[db] All content, set recent_change to false')

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE series SET recent_change = False;"""
            connection.cursor().execute(sql, ())
            connection.commit()
            sql = """UPDATE movies SET recent_change = False;"""
            connection.cursor().execute(sql, ())
            connection.commit()

    @staticmethod
    def reset_activate_notification() -> None:
        """
            Sets activate_notification of all content to False
        Args:
            None
        Returns:
            None
        """

        logging.debug(f'[db] All content, set activate_notification to false')

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE series SET activate_notification = False;"""
            connection.cursor().execute(sql, ())
            connection.commit()
            sql = """UPDATE movies SET activate_notification = False;"""
            connection.cursor().execute(sql, ())
            connection.commit()

    @staticmethod
    def update_movie_notes(id: int, notes: str) -> int | None:
        """
        Updates the notes on the movie with the provided id.

        Args:
            id (int): movie id to change
            notes (str): notes to save

        Returns:
            int or None containing the id of the last modified row
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE movies SET notes = ? WHERE id = ?"""
            result = connection.cursor().execute(sql, (notes, id,))
            connection.commit()
            logging.debug(
                f'[db] Save movie {id} notes {notes}: {result.lastrowid}')
        return result.lastrowid

    @staticmethod
    def update_serie_notes(id: int, notes: str) -> int | None:
        """
        Updates the notes on the TV Series with the provided id.

        Args:
            id (int): serie id to change
            notes (str): notes to save

        Returns:
            int or None containing the id of the last modified row
        """

        with sqlite3.connect(shared.db) as connection:
            sql = """UPDATE series SET notes = ? WHERE id = ?"""
            result = connection.cursor().execute(sql, (notes, id,))
            connection.commit()
            logging.debug(
                f'[db] Save TV Serie {id} notes {notes}: {result.lastrowid}')
        return result.lastrowid

    @staticmethod
    def export_data(export_path: Path) -> bool:
        try:
            export_library(shared.data_dir, Path(export_path))
            return True
        except Exception:
            logging.exception('[db] Export failed')
            return False

    @staticmethod
    def import_data(import_path: Path) -> bool:
        try:
            import_library(shared.data_dir, Path(import_path), shared.PREFIX)
            LocalProvider.get_language_by_code.cache_clear()
            return True
        except Exception:
            logging.exception('[db] Import failed')
            return False
