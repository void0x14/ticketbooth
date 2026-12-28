# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-way decisions for personal fields in exported libraries, not an import."""

from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .library_archive import LIBRARY_ID, read_manifest, read_manual_ids
from .title_source import from_library


_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_TITLES = 10_000
_KINDS = {'movies': 'movie', 'series': 'series'}


def _check_flag(value):
    if value is not None and (type(value) not in (int, bool) or value not in (0, 1)):
        raise ValueError('Invalid title flag')


def _titles(path):
    """Yield only the identity, local ID and fields covered by the comparison."""
    with ZipFile(path) as archive:
        if sum(entry.filename == 'data.json' for entry in archive.infolist()) != 1:
            raise ValueError('Expected one library manifest')
        data, version = read_manifest(archive, max_bytes=_MAX_MANIFEST_BYTES)
        if type(version) is not int:
            raise ValueError('Invalid library version')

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
            if row['notes'] is not None and not isinstance(row['notes'], str):
                raise ValueError('Invalid notes')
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


def _decision(base, local, incoming):
    """Choose a source per field. Never prefer one writer in a conflict."""
    if local == incoming:
        return 'both' if local != base else None
    if local == base:
        return 'incoming'
    if incoming == base:
        return 'local'
    return 'conflict'


def compare_libraries(base: Path, local: Path, incoming: Path) -> dict:
    """Plan a merge without returning private values or changing any input."""
    titles = {}
    unresolved = []
    for side, path in (('base', base), ('local', local), ('incoming', incoming)):
        try:
            for kind, identity, identifier, fields in _titles(path):
                if identity is None:
                    unresolved.append({'kind': kind, 'ids': {side: identifier},
                                       'reason': 'unknown_identity'})
                    continue
                titles.setdefault((kind, identity), {})[side] = (identifier, fields)
        except (OSError, BadZipFile, RuntimeError) as error:
            raise ValueError(f'Cannot open {side} library archive') from error
        except (UnicodeError, AttributeError, KeyError, TypeError) as error:
            raise ValueError(f'Invalid {side} library manifest') from error
        except ValueError as error:
            raise ValueError(f'{side}: {error}') from error

    compared = conflicts = 0
    changes = []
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
        if decisions:
            changes.append(title | {'fields': decisions})
    return {'compared': compared, 'conflicts': conflicts, 'changes': changes, 'unresolved': unresolved}
