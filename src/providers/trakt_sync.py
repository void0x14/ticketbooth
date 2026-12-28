# SPDX-License-Identifier: GPL-3.0-or-later
"""Additive watch history reconciliation. Neither side owns the other's metadata."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from gettext import gettext as _

from .library_compare import _refresh_series
from .series_progress import episode_is_available, last_aired
from .title_source import from_library
from .trakt_client import TraktError


@dataclass(frozen=True, order=True)
class Title:
    kind: str
    tmdb: int
    show: int = 0
    season: int = 0
    number: int = 0

    def label(self, name):
        episode = f' S{self.season:02}E{self.number:02}' if self.show else ''
        return f'{name}{episode} · TMDB {self.tmdb}'


@dataclass(frozen=True)
class Preview:
    incoming: dict
    outgoing: dict
    conflicts: tuple
    not_aired: tuple
    unchanged: int
    unmatched: int
    excluded: int

    def report(self):
        return {'mark_watched': list(self.incoming.values()), 'conflicts': self.conflicts,
                'already_watched': self.unchanged, 'not_in_library': self.unmatched,
                'unmatched_ids': self.excluded, 'not_aired': self.not_aired}


def _valid_id(number):
    return type(number) is int and 0 < number < 10**18


def _history(events):
    """Collapse repeat plays, never guess by title, and detect conflicting mappings."""
    watched, ambiguous, unmapped = set(), set(), set()
    identities = {}
    excluded = 0
    for event in events:
        if (not isinstance(event, dict) or event.get('type') not in ('movie', 'episode')
                or event.get('action') not in ('watch', 'checkin', 'scrobble')
                or type(event.get('id')) is not int or 'watched_at' not in event):
            raise TraktError(_('Expected Trakt movie or episode history.'))
        kind = event['type']
        item = event.get(kind)
        if not isinstance(item, dict) or not isinstance(item.get('ids'), dict):
            raise TraktError(_('Incomplete Trakt history item.'))
        tmdb, trakt = item['ids'].get('tmdb'), item['ids'].get('trakt')
        if not _valid_id(tmdb) or not _valid_id(trakt):
            excluded += 1
            unmapped.add(kind)
            continue
        title = Title(kind, tmdb)
        if kind == 'episode':
            show = event.get('show')
            ids = show.get('ids') if isinstance(show, dict) else None
            parent = ids.get('tmdb') if isinstance(ids, dict) else None
            season, number = item.get('season'), item.get('number')
            if not _valid_id(parent) or type(season) is not int or season < 0 or not _valid_id(number):
                excluded += 1
                ambiguous.add((kind, tmdb))
                continue
            title = Title(kind, tmdb, parent, season, number)
        identity = (kind, tmdb)
        for key, value in ((('trakt', kind, trakt), identity), (('tmdb', *identity), (title, trakt))):
            previous = identities.setdefault(key, value)
            if previous != value:
                ambiguous.add(identity)
                if key[0] == 'trakt':
                    ambiguous.add(previous)
        watched.add(title)
    return watched, ambiguous, unmapped, excluded


def _local(db):
    local = {}
    for identifier, name, watched, manual in db.execute('SELECT id, title, watched, manual FROM movies'):
        source = from_library('movie', identifier, manual)
        if source and watched in (0, 1):
            local[Title('movie', source.tmdb_id)] = (name, watched, True)
    rows = db.execute("""
        SELECT e.id, s.id, s.title, e.season_number, e.number, e.watched, s.manual,
               s.last_episode_number, s.last_air_date, s.next_air_date, s.status,
               s.release_date
          FROM episodes e JOIN series s ON s.id = CAST(e.show_id AS TEXT)
    """)
    for (identifier, parent, name, season, number, watched, manual,
         latest, last_date, next_date, status, release_date) in rows:
        source = from_library('series', parent, manual)
        if (source and isinstance(identifier, str) and identifier.isascii() and identifier.isdigit()
                and not identifier.startswith('0') and len(identifier) <= 18
                and type(season) is int and season >= 0 and _valid_id(number) and watched in (0, 1)):
            available = episode_is_available(
                manual, last_aired(latest), last_date, next_date, status,
                release_date, season, number)
            title = Title('episode', int(identifier), source.tmdb_id, season, number)
            local[title] = (name, watched, available)
    return local


def _compare(db, history):
    watched, ambiguous, unmapped, excluded = history
    local = _local(db)
    local_ids = {(title.kind, title.tmdb) for title in local}
    # A renumbered episode or two episodes in one slot require manual review.
    by_slot = defaultdict(set)
    by_episode = defaultdict(set)
    for title in watched.union(local):
        if title.show:
            by_slot[title.show, title.season, title.number].add(title.tmdb)
            by_episode[title.tmdb].add((title.show, title.season, title.number))
    incoming, outgoing, conflicts, not_aired = {}, {}, [], []
    unchanged = 0
    for title, (name, seen, available) in sorted(local.items()):
        label = title.label(name)
        if not available:
            if seen or title in watched:
                not_aired.append(label)
        elif ((title.kind, title.tmdb) in ambiguous
                or title.show and (len(by_episode[title.tmdb]) > 1
                                   or len(by_slot[title.show, title.season, title.number]) > 1)):
            conflicts.append(label)
        elif title in watched:
            if seen:
                unchanged += 1
            else:
                incoming[title] = label
        elif seen:
            # An unidentified remote watch could be this item. Do not upload duplicates.
            if title.kind in unmapped:
                conflicts.append(label)
            else:
                outgoing[title] = label
    return Preview(incoming, outgoing, tuple(conflicts), tuple(not_aired), unchanged,
                   sum((item.kind, item.tmdb) not in local_ids for item in watched), excluded)


def preview(database, events):
    history = _history(events)
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        return _compare(db, history)


def _require_same(previous, current):
    if previous != current:
        raise TraktError(_('Progress changed. Review a fresh comparison before syncing.'))


def receive(database, events, previous=None):
    history = _history(events)
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        plan = _compare(db, history)
        if previous is not None:
            _require_same(previous, plan)
        shows = set()
        for title in plan.incoming:
            if title.show:
                result = db.execute('UPDATE episodes SET watched = 1 WHERE id = ? AND show_id = ? '
                                    'AND watched = 0', (str(title.tmdb), str(title.show)))
                shows.add(str(title.show))
            else:
                result = db.execute('UPDATE movies SET watched = 1, new_release = 0, soon_release = 0 '
                                    'WHERE id = ? AND watched = 0',
                                    (str(title.tmdb),))
            if result.rowcount != 1:
                raise TraktError(_('A watch could not be matched. No changes were saved.'))
        if shows:
            _refresh_series(db, shows)
        return plan


def send(database, client, previous):
    # History is append-only and has no idempotency key. Never post a stale diff.
    plan = preview(database, client.history())
    _require_same(previous, plan)
    batch = list(plan.outgoing)[:100]
    if batch:
        client.send(batch)
    return len(batch)


def read_history(path):
    """Read the array returned by /users/me/history without contacting Trakt."""
    try:
        with path.open('rb') as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError
        events = json.loads(raw)
        if not isinstance(events, list) or len(events) > 250000:
            raise ValueError
        return events
    except (ValueError, RecursionError, OSError):
        raise TraktError(_('Choose a Trakt history JSON array of at most 32 MiB.')) from None
