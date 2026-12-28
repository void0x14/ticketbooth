# SPDX-License-Identifier: GPL-3.0-or-later
"""Import SeriesGuide's Movies and Shows JSON exports without contacting TMDB."""

import json
import os
import sqlite3
import stat
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from . import library_schema, series_progress
from .library_archive import _unique_object
from .title_source import TitleSource


_MAX_JSON_BYTES = 32 * 1024 * 1024


class SeriesGuideSizeError(ValueError):
    """A SeriesGuide document exceeds the supported size."""


@dataclass
class ImportSummary:
    movies_added: int = 0
    shows_added: int = 0
    episodes_added: int = 0
    watch_marks_merged: int = 0
    notes_merged: int = 0
    titles_skipped: int = 0


def _text(record, key):
    value = record.get(key)
    if value is None:
        return ''
    if not isinstance(value, str) or '\x00' in value:
        raise ValueError(f'Invalid SeriesGuide {key}')
    return value


def _number(value, key):
    if type(value) is not int or not 0 <= value <= 2**31 - 1:
        raise ValueError(f'Invalid SeriesGuide {key}')
    return value


def _watched(record):
    watched = record.get('watched', False)
    skipped = record.get('skipped', False)
    if not isinstance(watched, bool) or not isinstance(skipped, bool):
        raise ValueError('Invalid SeriesGuide watch flag')
    # SeriesGuide gives skipped precedence. Plays and collection are not watch flags.
    return watched and not skipped


def _records(items):
    if not isinstance(items, list) or not all(isinstance(row, dict) for row in items):
        raise ValueError('Expected a SeriesGuide JSON array of records')
    return items


def _identifier(record):
    # SeriesGuide exports the season's TMDB ID as a string, the rest as numbers.
    value = record.get('tmdb_id')
    if value is None and (record.get('tvdb_id') is not None or record.get('imdb_id')):
        return None
    text = str(value)
    if not text.isascii() or not text.isdecimal() or text.startswith('0') or len(text) > 18:
        raise ValueError('Invalid or missing SeriesGuide TMDB ID')
    return text


def _movie_date(record):
    value = record.get('released_utc_ms')
    if value is None:
        return ''
    if type(value) is not int:
        raise ValueError('Invalid SeriesGuide movie date')
    # SgMovie.RELEASED_MS_UNKNOWN is Kotlin Long.MAX_VALUE, not the epoch.
    if value == 2**63 - 1:
        return ''
    return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()


def _insert(db, table, fields):
    # Table and column names are internal constants, never keys from the JSON.
    columns = ', '.join(fields)
    placeholders = ', '.join('?' for _ in fields)
    db.execute(f'INSERT INTO {table} ({columns}) VALUES ({placeholders})', tuple(fields.values()))


def _merge_watch_mark(db, table, identifier, watched, summary):
    if watched:
        summary.watch_marks_merged += db.execute(
            f'UPDATE {table} SET watched=1 WHERE id=? AND NOT COALESCE(watched, 0)',
            (identifier,)).rowcount


def _local_shows(db, records):
    """Index the relevant local positions once, not per incoming episode."""
    shows = {str(row.get('tmdb_id')): ({}, {}) for row in records}
    for show_id, number, sid in db.execute('SELECT show_id, number, id FROM seasons'):
        if str(show_id) not in shows:
            continue
        seasons, _ = shows[str(show_id)]
        if number in seasons:
            raise ValueError('Ambiguous local season number')
        seasons[number] = sid
    for show_id, season, number, eid, watched in db.execute(
            'SELECT show_id, season_number, number, id, watched FROM episodes'):
        if str(show_id) not in shows:
            continue
        seasons, episodes = shows[str(show_id)]
        if season not in seasons or (season, number) in episodes:
            raise ValueError('Missing season or ambiguous local episode number')
        episodes[season, number] = (eid, watched)
    return shows


def _import_episodes(db, show_id, seasons, stored, prefix, summary):
    """Require agreement on both the TMDB ID and its position in the show."""
    stored_seasons, stored_episodes = stored

    before = (len(stored_seasons), len(stored_episodes), summary.watch_marks_merged)
    seen_seasons = set()
    for season in seasons:
        number = _number(season.get('season'), 'season')
        sid = _identifier(season)
        if number in seen_seasons or stored_seasons.get(number, sid) != sid:
            raise ValueError('Duplicate or conflicting SeriesGuide season')
        seen_seasons.add(number)
        if number not in stored_seasons:
            stored_seasons[number] = sid
            _insert(db, 'seasons', dict(id=sid, show_id=show_id, number=number,
                                        title=f'Season {number}', overview='', episodes_number=0,
                                        poster_path=f'resource://{prefix}/blank_poster.jpg'))

        seen_episodes = set()
        for episode in season['episodes']:
            position = _number(episode.get('episode'), 'episode')
            eid = _identifier(episode)
            key = number, position
            existing = stored_episodes.get(key)
            if position in seen_episodes or (existing and existing[0] != eid):
                raise ValueError('Duplicate or conflicting SeriesGuide episode')
            seen_episodes.add(position)
            watched = _watched(episode)
            if existing:
                _merge_watch_mark(db, 'episodes', eid, watched, summary)
                stored_episodes[key] = (eid, watched or existing[1])
                continue
            # A primary key collision elsewhere must abort, never move a child.
            _insert(db, 'episodes', dict(
                id=eid, show_id=show_id, season_number=number, number=position, watched=watched,
                title=_text(episode, 'title'), overview=_text(episode, 'overview'), runtime=0,
                still_path=f'resource://{prefix}/blank_still.jpg'))
            stored_episodes[key] = (eid, watched)
            summary.episodes_added += 1

    if before == (len(stored_seasons), len(stored_episodes), summary.watch_marks_merged):
        return
    # Include existing episodes that were absent from this backup.
    counts = Counter(season for season, _ in stored_episodes)
    db.executemany('UPDATE seasons SET episodes_number=? WHERE id=?',
                   ((counts[number], stored_seasons[number]) for number in seen_seasons))
    db.execute('UPDATE series SET seasons_number=?, episodes_number=? WHERE id=?',
               (len(stored_seasons), len(stored_episodes), show_id))
    series_progress.refresh_progress(db, show_id)


def _import_title(db, record, kind, prefix, summary, seen, local_shows):
    identifier = _identifier(record)
    seasons = _records(record['seasons']) if kind == 'series' else []
    # A TVDB number must never become a TMDB ID. Keep a show together instead
    # of silently dropping individual episodes and fabricating completion.
    if identifier is None or any(
            _identifier(s) is None or any(_identifier(e) is None for e in _records(s.get('episodes')))
            for s in seasons):
        summary.titles_skipped += 1
        return
    source = TitleSource('tmdb', kind, identifier)
    if source in seen:
        raise ValueError('Duplicate SeriesGuide title')
    seen.add(source)
    table = 'series' if kind == 'series' else 'movies'
    existing = db.execute(f'SELECT manual FROM {table} WHERE id=?', (identifier,)).fetchone()
    if existing and existing[0]:
        raise ValueError('SeriesGuide ID conflicts with a manual entry')

    title = _text(record, 'title')
    if not title.strip():
        raise ValueError('Missing SeriesGuide title')
    fields = dict(id=source.library_id, manual=False, add_date=date.today().isoformat(),
                  title=title, original_title='', original_language='xx', overview=_text(record, 'overview'),
                  poster_path=f'resource://{prefix}/blank_poster.jpg', backdrop_path='', color=False,
                  activate_notification=False, recent_change=False, new_release=False, soon_release=False,
                  status='', tagline='', genres='', watched=False, notes='')
    if kind == 'movie':
        watched = _watched(record)
        fields.update(release_date=_movie_date(record), budget=0, revenue=0, watched=watched,
                      runtime=_number(record.get('runtime_min', 0), 'runtime'))
        if existing:
            _merge_watch_mark(db, table, identifier, watched, summary)
        else:
            _insert(db, table, fields)
            summary.movies_added += 1
        return

    first_aired = _text(record, 'first_aired')
    status = _text(record, 'status')
    note = _text(record, 'user_note')
    fields.update(release_date=datetime.fromisoformat(first_aired.replace('Z', '+00:00')).date().isoformat()
                  if first_aired else '', genres=_text(record, 'genres').replace('|', ','), status=status,
                  notes=note, created_by='', last_air_date='', next_air_date='', last_episode_number='',
                  seasons_number=0, episodes_number=0,
                  in_production=status in ('in_production', 'continuing', 'upcoming', 'pilot'))
    if not existing:
        _insert(db, table, fields)
        summary.shows_added += 1
    elif note:
        summary.notes_merged += db.execute(
            "UPDATE series SET notes=? WHERE id=? AND COALESCE(notes, '')=''", (note, identifier)
        ).rowcount
    _import_episodes(db, identifier, seasons, local_shows[identifier], prefix, summary)


def import_seriesguide(directory: Path, source: Path, prefix: str, *, create_db: bool = True) -> ImportSummary:
    """Merge one export atomically. A bad record invalidates the entire file."""
    # Bound the bytes actually read, including if the file grows after selection.
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Choose a local SeriesGuide JSON file')
        if info.st_size > _MAX_JSON_BYTES:
            raise SeriesGuideSizeError('SeriesGuide exports must be at most 32 MiB')
        contents = stream.read(_MAX_JSON_BYTES + 1)
    if len(contents) > _MAX_JSON_BYTES:
        raise SeriesGuideSizeError('SeriesGuide exports must be at most 32 MiB')
    records = _records(json.loads(contents.decode('utf-8-sig'), object_pairs_hook=_unique_object))
    del contents
    if not records:
        raise ValueError('Empty SeriesGuide export')
    if create_db and not directory.exists() and (directory.parent / 'data.db').exists():
        raise ValueError('Open Ticket Booth to migrate the legacy library before importing')

    if create_db:
        directory.mkdir(parents=True, exist_ok=True)
    summary = ImportSummary()
    seen = set()
    kind = 'series' if 'seasons' in records[0] else 'movie'
    mode = 'rwc' if create_db else 'rw'
    database = (directory / 'data.db').as_uri() + f'?mode={mode}'
    with closing(sqlite3.connect(database, uri=True)) as db, db:
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('BEGIN IMMEDIATE')
        for statement in (library_schema.LANGUAGES, library_schema.MOVIES, library_schema.SERIES,
                          library_schema.SEASONS, library_schema.EPISODES):
            db.execute(statement)
        library_schema.prepare_library(db)
        db.execute("INSERT OR IGNORE INTO languages VALUES ('xx', 'Unknown')")
        local_shows = _local_shows(db, records) if kind == 'series' else {}
        for record in records:
            is_movie = not {'in_collection', 'in_watchlist', 'watched', 'released_utc_ms',
                            'runtime_min'}.isdisjoint(record)
            if (not {'items', 'list_id', 'episode', 'season', 'episodes'}.isdisjoint(record)
                    or ('seasons' in record) != (kind == 'series') or is_movie != (kind == 'movie')):
                raise ValueError('Choose one SeriesGuide Movies or Shows JSON export, not Lists')
            _import_title(db, record, kind, prefix, summary, seen, local_shows)
    return summary
