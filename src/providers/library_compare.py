# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare personal fields across libraries and optionally apply compatible edits."""

import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .library_archive import LIBRARY_ID, read_manifest, read_manual_ids
from .library_schema import has_manual_ids
from .title_source import from_library


_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_TITLES = 10_000
_KINDS = {'movies': 'movie', 'series': 'series'}
_UPDATES = {
    ('movie', 'notes'): 'UPDATE movies SET notes = ? WHERE id = ?',
    ('movie', 'watched'): 'UPDATE movies SET watched = ? WHERE id = ?',
    ('series', 'notes'): 'UPDATE series SET notes = ? WHERE id = ?',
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


def _archive_titles(path, side):
    """Finish validating the snapshot before opening a live write transaction."""
    try:
        with ZipFile(path) as archive:
            if sum(entry.filename == 'data.json' for entry in archive.infolist()) != 1:
                raise ValueError('Expected one library manifest')
            data, version = read_manifest(archive, max_bytes=_MAX_MANIFEST_BYTES)
            if type(version) is not int:
                raise ValueError('Invalid library version')
        return list(_titles(data))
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


def _live_titles(db):
    """Read the same fields and identity map as an export, not artwork or episodes."""
    data = {'version': 2}
    titles = _check_local_size(db)
    for table, kind in _KINDS.items():
        fields = 'id, manual, notes, watched' if kind == 'movie' else 'id, manual, notes'
        data[table] = [dict(row) for row in db.execute(f'SELECT {fields} FROM {table} ORDER BY rowid')]

    if has_manual_ids(db):
        mapping = data['manual_ids'] = {table: {} for table in _KINDS}
        rows = db.execute('SELECT kind, local_id, uid FROM manual_ids')
        for number, (table, identifier, uid) in enumerate(rows, 1):
            if number > titles or table not in mapping or identifier in mapping[table]:
                raise ValueError('Invalid local manual identity map')
            mapping[table][identifier] = uid
    return list(_titles(data))


def _decision(base, local, incoming):
    """Choose a source per field. Never prefer one writer in a conflict."""
    if local == incoming:
        return 'both' if local != base else None
    if local == base:
        return 'incoming'
    if incoming == base:
        return 'local'
    return 'conflict'


def _plan(base, local, incoming):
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

    compared = conflicts = 0
    changes = []
    updates = []
    for (kind, (scheme, key)), records in sorted(titles.items()):
        ids = {side: record[0] for side, record in records.items()}
        title = {'kind': kind, scheme: key, 'ids': ids}
        if len(records) != 3:
            unresolved.append(title | {'reason': 'missing_record'})
            continue
        compared += 1
        original, here, there = (records[side][1] for side in ('base', 'local', 'incoming'))
        decisions = {}
        for field, value in original.items():
            decision = _decision(value, here[field], there[field])
            if decision:
                decisions[field] = decision
                if decision == 'conflict':
                    conflicts += 1
                elif decision == 'incoming':
                    updates.append((_UPDATES[kind, field], (there[field], ids['local'])))
        if decisions:
            changes.append(title | {'fields': decisions})
    report = {'compared': compared, 'conflicts': conflicts, 'changes': changes, 'unresolved': unresolved}
    return report, updates


def compare_libraries(base: Path, local: Path, incoming: Path) -> dict:
    """Plan a merge without returning private values or changing any input."""
    report, _ = _plan(_archive_titles(base, 'base'), _archive_titles(local, 'local'),
                      _archive_titles(incoming, 'incoming'))
    return report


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
            report, updates = _plan(original, _live_titles(db), other)
            if report['conflicts']:
                db.rollback()
                return report | {'applied': 0}
            for statement, params in updates:
                if db.execute(statement, params).rowcount != 1:
                    raise ValueError('Could not update matching local title')
            if updates:
                # Independent edits can exceed the limit together. Don't leave a
                # library that this command can no longer read on the next run.
                _check_local_size(db)
    except UnicodeError as error:
        raise ValueError('Invalid UTF-8 in the local library') from error
    except sqlite3.Error as error:
        # Report only the engine's error category, not free-form SQL or
        # trigger messages that may include the values being written.
        category = getattr(error, 'sqlite_errorname', 'SQLite error')
        raise ValueError(f'Cannot apply local library edits ({category})') from error
    return report | {'applied': len(updates)}
