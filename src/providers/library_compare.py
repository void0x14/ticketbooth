# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare personal fields across libraries and optionally apply compatible edits."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .library_archive import LIBRARY_ID, read_manifest, read_manual_ids
from .library_schema import has_manual_ids
from .series_progress import episode_is_available, last_aired, normalize_progress
from .title_source import from_library


_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_TITLES = 10_000
_MAX_CHILDREN = 50_000
_KINDS = {'movies': 'movie', 'series': 'series'}
_UPDATES = {
    ('movie', 'notes'): 'UPDATE movies SET notes = ? WHERE id = ?',
    ('movie', 'watched'): 'UPDATE movies SET watched = ? WHERE id = ?',
    ('series', 'notes'): 'UPDATE series SET notes = ? WHERE id = ?',
    ('episode', 'watched'): 'UPDATE episodes SET watched = ? WHERE id = ? AND show_id = ?',
}


def _check_flag(value):
    if value is not None and (type(value) not in (int, bool) or value not in (0, 1)):
        raise ValueError('Invalid title flag')


def _titles(data):
    """Yield only the identity, local ID and fields covered by the comparison."""
    if sum(len(data[table]) for table in _KINDS) > _MAX_TITLES:
        raise ValueError('Library has too many titles to compare')
    # A malformed record is not an unidentified title. Validate before
    # building identity maps or allocating report entries.
    for table, kind in _KINDS.items():
        seen = set()
        for row in data[table]:
            if not isinstance(row, dict):
                raise ValueError(f'Invalid {kind} record')
            identifier = row['id']
            if not isinstance(identifier, str) or not LIBRARY_ID.fullmatch(identifier):
                raise ValueError(f'Invalid {kind} ID')
            if identifier in seen:
                raise ValueError(f'Duplicate {kind} ID')
            seen.add(identifier)
            _check_flag(row['manual'])
            if row['notes'] is not None:
                if not isinstance(row['notes'], str):
                    raise ValueError('Invalid notes')
                row['notes'].encode('utf-8')  # Reject unpaired surrogates before binding to SQLite.
            if kind == 'movie':
                _check_flag(row['watched'])

    identities = read_manual_ids(data)
    for table, kind in _KINDS.items():
        for row in data[table]:
            identifier = row['id']
            uid = identities.get(table, {}).get(identifier)
            source = from_library(kind, identifier, row['manual'])
            if uid:
                identity = ('manual_uid', uid)
            elif source:
                identity = ('tmdb_id', source.external_id)
            else:
                yield kind, None, identifier, None
                continue
            fields = {'notes': row['notes']}
            if kind == 'movie':
                fields['watched'] = row['watched']
            yield kind, identity, identifier, fields


def _children(row, key):
    children = row.get(key, [])
    if not isinstance(children, list):
        raise ValueError('Invalid series hierarchy')
    return children


def _child_id(row, seen):
    identifier = row['id']
    if (not isinstance(identifier, str) or not LIBRARY_ID.fullmatch(identifier)
            or identifier in seen):
        raise ValueError('Invalid or duplicate series child ID')
    seen.add(identifier)
    return identifier


def _episodes(shows, unavailable=None):
    """Only trust provider IDs with consistent parents, never a display number."""
    season_ids, episode_ids = set(), set()
    for show in shows:
        show_id = show['id']
        tmdb = show['manual'] == 0 and from_library('series', show_id, False) is not None
        latest = last_aired(show.get('last_episode_number')) if unavailable is not None else None
        numbers = set()
        for season in _children(show, 'seasons'):
            season_id = _child_id(season, season_ids)
            number = season['number']
            if type(number) is not int or number < 0 or number in numbers:
                raise ValueError('Invalid or ambiguous season number')
            numbers.add(number)
            episodes = _children(season, 'episodes')
            if len(season_ids) + len(episode_ids) + len(episodes) > _MAX_CHILDREN:
                raise ValueError('Too many seasons or episodes to compare')
            valid = (tmdb and str(season.get('show_id')) == show_id
                     and season_id.isdecimal() and season_id != '0')
            for episode in episodes:
                identifier = _child_id(episode, episode_ids)
                watched = episode['watched']
                _check_flag(watched)
                if (not valid or not identifier.isdecimal() or identifier == '0'
                        or str(episode.get('show_id')) != show_id
                        or type(episode.get('season_number')) is not int
                        or episode['season_number'] != number or watched is None):
                    yield 'episode', None, identifier, None
                    continue
                identity = ('tmdb_id', (show_id, season_id, identifier))
                episode_number = episode.get('number')
                if (unavailable is not None and type(episode_number) is int
                        and not episode_is_available(False, latest, show.get('last_air_date'),
                            show.get('next_air_date'), show.get('status'), show.get('release_date'),
                            number, episode_number)):
                    unavailable.add(identifier)
                yield 'episode', identity, identifier, {'watched': watched}


def _archive_titles(path, side, unavailable=None):
    """Finish validating the snapshot before opening a live write transaction."""
    try:
        with ZipFile(path) as archive:
            if sum(entry.filename == 'data.json' for entry in archive.infolist()) != 1:
                raise ValueError('Expected one library manifest')
            data, version = read_manifest(archive, max_bytes=_MAX_MANIFEST_BYTES)
            if type(version) is not int:
                raise ValueError('Invalid library version')
        records = list(_titles(data))
        records.extend(_episodes(data['series'], unavailable))
        return records
    except (OSError, BadZipFile, RuntimeError) as error:
        raise ValueError(f'Cannot open {side} library archive') from error
    except (UnicodeError, AttributeError, KeyError, TypeError) as error:
        raise ValueError(f'Invalid {side} library manifest') from error
    except ValueError as error:
        raise ValueError(f'{side}: {error}') from error


def _check_local_size(db):
    titles = note_bytes = 0
    for table in _KINDS:
        count, size = db.execute(
            f'SELECT count(*), sum(length(CAST(notes AS BLOB))) FROM {table}').fetchone()
        titles += count
        note_bytes += size or 0
        if titles > _MAX_TITLES or note_bytes > _MAX_MANIFEST_BYTES:
            raise ValueError('Local library exceeds comparison limits')
    return titles


def _live_titles(db, unavailable):
    """Read just the fields and parent relationships needed for the comparison."""
    data = {'version': 2}
    titles = _check_local_size(db)
    for table, kind in _KINDS.items():
        fields = ('id, manual, notes, watched' if kind == 'movie' else
                  'id, manual, notes, last_episode_number, last_air_date, next_air_date, status, release_date')
        data[table] = [dict(row) for row in db.execute(f'SELECT {fields} FROM {table} ORDER BY rowid')]

    if has_manual_ids(db):
        mapping = data['manual_ids'] = {table: {} for table in _KINDS}
        rows = db.execute('SELECT kind, local_id, uid FROM manual_ids')
        for number, (table, identifier, uid) in enumerate(rows, 1):
            if number > titles or table not in mapping or identifier in mapping[table]:
                raise ValueError('Invalid local manual identity map')
            mapping[table][identifier] = uid
    records = list(_titles(data))
    count, = db.execute('SELECT (SELECT count(*) FROM seasons) + (SELECT count(*) FROM episodes)').fetchone()
    if count > _MAX_CHILDREN:
        raise ValueError('Too many seasons or episodes to compare')
    shows = {show['id']: show for show in data['series']}
    seasons = {}
    for row in db.execute('SELECT id, number, show_id FROM seasons ORDER BY rowid'):
        key = str(row['show_id']), row['number']
        if key[0] not in shows or key in seasons:
            raise ValueError('Missing or ambiguous local season parent')
        seasons[key] = dict(row)
        shows[key[0]].setdefault('seasons', []).append(seasons[key])
    for row in db.execute('SELECT id, number, season_number, show_id, watched FROM episodes ORDER BY rowid'):
        parent = seasons.get((str(row['show_id']), row['season_number']))
        if parent is None:
            raise ValueError('Missing local episode parent')
        parent.setdefault('episodes', []).append(dict(row))
    records.extend(_episodes(data['series'], unavailable))
    return records


def _decision(base, local, incoming):
    """Choose a source per field. Never prefer one writer in a conflict."""
    if local == incoming:
        return 'both' if local != base else None
    if local == base:
        return 'incoming'
    if incoming == base:
        return 'local'
    return 'conflict'


def _plan(base, local, incoming, unavailable):
    """Keep private write parameters separate from the public report."""
    titles = {}
    unresolved = []
    for side, snapshot in (('base', base), ('local', local), ('incoming', incoming)):
        for kind, identity, identifier, fields in snapshot:
            if identity is None:
                unresolved.append({'kind': kind, 'ids': {side: identifier},
                                   'reason': 'unknown_identity'})
                continue
            titles.setdefault((kind, identity), {})[side] = (identifier, fields)

    compared = episodes_compared = conflicts = 0
    changes = []
    updates = []
    changed_shows = set()
    for (kind, (scheme, key)), records in sorted(titles.items()):
        ids = {side: record[0] for side, record in records.items()}
        title = {'kind': kind, scheme: key, 'ids': ids}
        if kind == 'episode':
            title['series_tmdb_id'], title['season_tmdb_id'], title['tmdb_id'] = key
        if len(records) != 3:
            unresolved.append(title | {'reason': 'missing_record'})
            continue
        if kind == 'episode':
            episodes_compared += 1
        else:
            compared += 1
        original, here, there = (records[side][1] for side in ('base', 'local', 'incoming'))
        decisions = {}
        for field, value in original.items():
            decision = _decision(value, here[field], there[field])
            if (kind == 'episode' and decision == 'incoming' and there[field]
                    and ids['local'] in unavailable):
                unresolved.append(title | {'reason': 'episode_not_aired'})
                continue
            if decision:
                decisions[field] = decision
                if decision == 'conflict':
                    conflicts += 1
                elif decision == 'incoming':
                    params = (there[field], ids['local'])
                    if kind == 'episode':
                        params += (title['series_tmdb_id'],)
                        changed_shows.add(title['series_tmdb_id'])
                    updates.append((_UPDATES[kind, field], params))
        if decisions:
            changes.append(title | {'fields': decisions})
    report = {'compared': compared, 'episodes_compared': episodes_compared,
              'conflicts': conflicts, 'changes': changes, 'unresolved': unresolved}
    return report, updates, changed_shows


def _refresh_series(db, changed_shows):
    """Refresh release-aware progress after importing episode history."""
    normalize_progress(db, changed_shows, mark_notification_read=True)


def compare_libraries(base: Path, local: Path, incoming: Path) -> dict:
    """Plan a merge without returning private values or changing any input."""
    unavailable = set()
    report, _, _ = _plan(_archive_titles(base, 'base'), _archive_titles(local, 'local', unavailable),
                         _archive_titles(incoming, 'incoming'), unavailable)
    return report


def _write_updates(db, updates, changed_shows):
    for statement, params in updates:
        if db.execute(statement, params).rowcount != 1:
            raise ValueError('Could not update matching local title')
    if changed_shows:
        _refresh_series(db, changed_shows.copy())
    if updates:
        _check_local_size(db)


class SyncConflict(ValueError):
    """A stale local preview or divergent edits. Never include note contents."""

    title = None
    field = None

    @classmethod
    def for_edit(cls, snapshot, kind, identifier, field):
        conflict = cls('Conflicting edits')
        table = 'movies' if kind == 'movie' else 'series'
        with ZipFile(snapshot) as archive:
            data, _ = read_manifest(archive, max_bytes=_MAX_MANIFEST_BYTES)
        title = next(row['title'] for row in data[table] if row['id'] == identifier)
        conflict.title = (title or identifier)[:96]
        conflict.field = field
        return conflict


def _by_id(records):
    return {(kind, identifier): (identity, fields)
            for kind, identity, identifier, fields in records}


@dataclass(repr=False)
class SyncPlan:
    """One direction of sync. SQL and field values stay inside the provider."""

    expected: dict
    unavailable: set
    additions: set
    updates: list
    changed_shows: set

    def apply(self, db):
        db.row_factory = sqlite3.Row
        unavailable = set()
        if (self.expected != _by_id(_live_titles(db, unavailable))
                or self.unavailable != unavailable):
            raise SyncConflict('Library changed after preview')
        _write_updates(db, self.updates, self.changed_shows)

    @staticmethod
    def validate_result(db):
        # Check combined limits and hierarchy before committing additions.
        _live_titles(db, set())


def _sync_plan(base, here, there, snapshot, unavailable):
    report, updates, shows = _plan(base, here, there, unavailable)
    if report['conflicts']:
        for change in report['changes']:
            for field, source in change['fields'].items():
                if source == 'conflict':
                    identifier = change.get('series_tmdb_id', change['ids']['local'])
                    raise SyncConflict.for_edit(snapshot, change['kind'], identifier, field)
    additions = set()
    for item in report['unresolved']:
        if item['kind'] == 'episode':
            # Whole new titles include their episodes. Don't match manual
            # episodes or transplant children into an existing series.
            continue
        ids = item['ids']
        if item['reason'] == 'unknown_identity':
            raise ValueError('Cannot sync titles without stable identities')
        if 'incoming' in ids and 'local' not in ids:
            table = 'movies' if item['kind'] == 'movie' else 'series'
            additions.add((table, ids['incoming']))
    return SyncPlan(_by_id(here), unavailable, additions, updates, shows)


def plan_sync(base: Path | None, local: Path, incoming: Path | None):
    """Both directions use a single preview. A missing title is never a deletion."""
    original = _archive_titles(base, 'base') if base else []
    local_unavailable, remote_unavailable = set(), set()
    here = _archive_titles(local, 'local', local_unavailable)
    there = _archive_titles(incoming, 'incoming', remote_unavailable) if incoming else []
    # Two independently added copies have no ancestor. Pair only if every
    # supported field already agrees, including after a lost PUT response.
    known = {(kind, identity) for kind, identity, _, _ in original}
    new = {(kind, identity): (identifier, fields) for kind, identity, identifier, fields in here
           if identity and (kind, identity) not in known}
    for kind, identity, _, fields in there:
        if (kind, identity) in new:
            identifier, local_fields = new[kind, identity]
            for field, value in fields.items():
                if value != local_fields[field]:
                    if kind == 'episode':
                        identifier = identity[1][0]
                    raise SyncConflict.for_edit(local, kind, identifier, field)
    return (_sync_plan(original, here, there, local, local_unavailable),
            _sync_plan(original, there, here, incoming, remote_unavailable))


def apply_library_edits(directory: Path, base: Path, incoming: Path) -> dict:
    """Recompute against the live library under one lock. Never accept a stale plan."""
    original = _archive_titles(base, 'base')
    other = _archive_titles(incoming, 'incoming')
    database = directory / 'data.db'
    if not database.is_file():
        raise FileNotFoundError('No current Ticket Booth library. Open the app or import a library first.')
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=rw', uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            # Default sqlite3 decoding errors can echo part of a private note.
            db.text_factory = bytes.decode
            db.execute('BEGIN IMMEDIATE')
            unavailable = set()
            local = _live_titles(db, unavailable)
            report, updates, changed_shows = _plan(original, local, other, unavailable)
            if report['conflicts']:
                db.rollback()
                return report | {'applied': 0}
            _write_updates(db, updates, changed_shows)
    except UnicodeError as error:
        raise ValueError('Invalid UTF-8 in the local library') from error
    except sqlite3.Error as error:
        # Report only the engine's error category, not free-form SQL or
        # trigger messages that may include the values being written.
        category = getattr(error, 'sqlite_errorname', 'SQLite error')
        raise ValueError(f'Cannot apply local library edits ({category})') from error
    return report | {'applied': len(updates)}
