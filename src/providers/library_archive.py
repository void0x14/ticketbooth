# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable Ticket Booth library transfers. No display, network or settings required."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from . import library_schema
from .series_progress import normalize_progress


_TABLES = ('movies', 'series', 'seasons', 'episodes')
LIBRARY_ID = re.compile(r'(?:M-)?(?:0|[1-9][0-9]{0,17})')
_IMAGES = {
    'movies': ('poster_path', 'backdrop_path'),
    'series': ('poster_path', 'backdrop_path'),
    'seasons': ('poster_path',),
    'episodes': ('still_path',),
}


def next_manual_id(connection, table, count=1):
    """Allocate a contiguous run, normally after the highest local number."""
    if table not in _TABLES:
        raise ValueError('Unknown library table')
    count = max(1, count)
    numbers = f"SELECT CAST(substr(id, 3) AS INTEGER) AS n FROM {table} WHERE id LIKE 'M-%'"
    highest, = connection.execute(f'SELECT MAX(n) FROM ({numbers})').fetchone()
    first = (highest or 0) + 1
    if first + count > 10**18:
        # A single imported 18-digit maximum must not block future additions.
        # Only scan for a gap on overflow; the editor also allocates batches.
        first = 1
        for (occupied,) in connection.execute(f'{numbers} ORDER BY n'):
            if occupied >= first + count:
                break
            first = max(first, occupied + 1)
        library_schema.format_manual_id(first + count - 1)
    return library_schema.format_manual_id(first)


def _rows(db, sql, params=()):
    return [dict(row) for row in db.execute(sql, params)]


def _records(data):
    """Use the nested structure, not a source machine's file layout, for parentage."""
    for movie in data['movies']:
        yield 'movies', movie, None
    for series in data['series']:
        source_id = series['id']
        seasons = (_manual_seasons(series) if source_id.startswith('M-') or series['manual']
                   else series['seasons'])
        yield 'series', series, source_id
        for season in seasons:
            season['show_id'] = series['id']
            yield 'seasons', season, source_id
            for episode in season['episodes']:
                episode['show_id'] = series['id']
                episode['season_number'] = season['number']
                yield 'episodes', episode, source_id


def _unique_object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError('Duplicate library field')
    return obj


def read_manual_ids(data):
    """A v2 identity map is optional, but if supplied it must be unambiguous."""
    if 'manual_ids' not in data:
        return {}
    ids = data['manual_ids']
    if data.get('version') != 2 or not isinstance(ids, dict) or set(ids) != {'movies', 'series'}:
        raise ValueError('Invalid manual title identities')
    seen = set()
    for table, mapping in ids.items():
        expected = {row['id'] for row in data[table] if row['id'].startswith('M-') or row['manual']}
        if not isinstance(mapping, dict) or set(mapping) != expected:
            raise ValueError(f'Incompatible manual identities in {table}')
        for uid in mapping.values():
            if not isinstance(uid, str) or not re.fullmatch('[0-9a-f]{32}', uid) or uid in seen:
                raise ValueError('Invalid or duplicate manual title identity')
            seen.add(uid)
    return ids


def read_manual_episode_ids(data, identities):
    """Optional, complete maps keyed by the manual series UID, then source row ID."""
    if 'manual_episode_ids' not in data:
        return {}
    groups = data['manual_episode_ids']
    parents = identities.get('series', {})
    if not identities or not isinstance(groups, dict) or set(groups) != set(parents.values()):
        raise ValueError('Invalid manual episode parents')
    seen = {uid for mapping in identities.values() for uid in mapping.values()}
    for show in data['series']:
        owner = parents.get(show['id'])
        if owner is None:
            continue
        mapping = groups[owner]
        expected = set()
        for season in _manual_seasons(show):
            if str(season['show_id']) != show['id']:
                raise ValueError('Inconsistent manual season parent')
            for episode in season['episodes']:
                if (str(episode['show_id']) != show['id']
                        or episode['season_number'] != season['number']
                        or episode['id'] in expected):
                    raise ValueError('Inconsistent manual episode parent')
                expected.add(episode['id'])
        if not isinstance(mapping, dict) or set(mapping) != expected:
            raise ValueError('Incomplete manual episode identities')
        for uid in mapping.values():
            if not isinstance(uid, str) or not re.fullmatch('[0-9a-f]{32}', uid) or uid in seen:
                raise ValueError('Invalid or duplicate manual episode identity')
            seen.add(uid)
    return groups


def _manual_seasons(show):
    """A number must resolve to one season within a manual show."""
    numbers = set()
    for season in show['seasons']:
        number = season['number']
        if type(number) is not int or number < 0 or number in numbers:
            raise ValueError('Invalid or ambiguous manual season number')
        numbers.add(number)
        yield season


def _check_destination_identities(db, identities, episode_groups):
    """Reject cross-kind and cross-parent UID reuse before any title deletion."""
    for mapping in identities.values():
        for uid in mapping.values():
            if db.execute('SELECT 1 FROM manual_episode_ids WHERE uid = ?', (uid,)).fetchone():
                raise ValueError('Manual title identity is already used by an episode')
    for parent, mapping in episode_groups.items():
        for uid in mapping.values():
            if db.execute('SELECT 1 FROM manual_ids WHERE uid = ?', (uid,)).fetchone():
                raise ValueError('Manual episode identity is already used by a title')
            existing = db.execute('SELECT series_uid FROM manual_episode_ids WHERE uid = ?',
                                  (uid,)).fetchone()
            if existing and existing[0] != parent:
                raise ValueError('Manual episode belongs to another series')


def _manual_id(db, table, row, assigned, uid, manual_child=False):
    """A local sequence number is not a portable identity between devices."""
    identifier = row['id']
    title = table in ('movies', 'series')
    if title and row['manual'] not in (None, 0, 1):
        raise ValueError('Invalid manual title flag')
    if not manual_child and not identifier.startswith('M-') and not (title and row['manual']):
        # Legacy manual titles can occupy a numeric provider key. Never delete
        # one (or cascade to its episodes) to make room for a TMDB title.
        if title and db.execute(f'SELECT 1 FROM {table} WHERE id = ? AND manual',
                                (identifier,)).fetchone():
            raise ValueError(f'Local manual title occupies {table} provider ID {identifier}')
        return identifier
    if uid is not None:
        match = db.execute('SELECT local_id FROM manual_ids WHERE kind = ? AND uid = ?',
                           (table, uid)).fetchone()
        if match:
            return match[0]
    if not db.execute(f'SELECT 1 FROM {table} WHERE id = ?', (identifier,)).fetchone():
        return identifier
    if uid is None and title:
        # Only legacy archives need the metadata heuristic.
        matches = db.execute(
            f"SELECT id FROM {table} WHERE (id LIKE 'M-%' OR (id = ? AND manual)) AND title IS ? "
            'AND original_title IS ? AND release_date IS ? ORDER BY id = ? DESC, rowid',
            (identifier, row['title'], row['original_title'], row['release_date'], identifier))
        for (match,) in matches:
            if match not in assigned:
                return match
    return next_manual_id(db, table)


def _folder(table, row, field, source_id=None):
    if table in ('movies', 'series'):
        return Path('background' if field == 'backdrop_path' else 'poster')
    number = row['number'] if table == 'seasons' else row['season_number']
    if type(number) is not int or number < 0:
        raise ValueError('Invalid season number')
    return Path('series', source_id or row['show_id'], str(number))


def export_library(directory: Path, target: Path) -> None:
    """Publish a snapshot only after the complete ZIP was written successfully."""
    directory = directory.resolve()
    if target.resolve().is_relative_to(directory):
        raise ValueError('Choose a destination outside the live library')
    with closing(sqlite3.connect((directory / 'data.db').as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        data = {
            'version': 2,
            'movies': _rows(db, 'SELECT * FROM movies ORDER BY rowid'),
            'series': _rows(db, 'SELECT * FROM series ORDER BY rowid'),
            'languages': dict(db.execute(
                'SELECT iso_639_1, name FROM languages WHERE iso_639_1 IN '
                '(SELECT original_language FROM movies UNION SELECT original_language FROM series)')),
        }
        if library_schema.has_manual_ids(db):
            data['manual_ids'] = {'movies': {}, 'series': {}}
            for kind, identifier, uid in db.execute('SELECT kind, local_id, uid FROM manual_ids'):
                data['manual_ids'][kind][identifier] = uid
            read_manual_ids(data)
        shows = {show["id"]: show for show in data["series"]}
        for show in shows.values():
            show["seasons"] = []
        seasons = {}
        for season in _rows(db, "SELECT * FROM seasons ORDER BY number"):
            key = str(season["show_id"])
            season["episodes"] = []
            shows[key]["seasons"].append(season)
            seasons[key, season["number"]] = season
        for episode in _rows(db, "SELECT * FROM episodes ORDER BY number"):
            key = str(episode["show_id"]), episode["season_number"]
            seasons[key]["episodes"].append(episode)
        # Keep row keys unchanged for existing readers. Do not migrate on export.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='episode_air_dates'").fetchone():
            dates = dict(db.execute('SELECT episode_id, air_date FROM episode_air_dates'))
            if dates:
                data['episode_air_dates'] = dates
        if library_schema.has_manual_episode_ids(db) and data['manual_ids']['series']:
            groups = data['manual_episode_ids'] = {uid: {} for uid in data['manual_ids']['series'].values()}
            for parent, identifier, uid in db.execute('SELECT series_uid, local_id, uid FROM manual_episode_ids'):
                groups[parent][identifier] = uid
            read_manual_episode_ids(data, data['manual_ids'])

    with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        images = set()
        with ZipFile(pending, 'w') as archive:
            for table, row, _ in _records(data):
                for field in _IMAGES[table]:
                    uri = row[field] or ''
                    row[field] = ''
                    if not uri.startswith('file://'):
                        continue
                    image = Path(uri[7:]).resolve()
                    if not image.is_file() or not any(
                            image.is_relative_to(directory / folder)
                            for folder in ('poster', 'background', 'series')):
                        continue
                    contents = image.read_bytes()
                    name = f"images/{hashlib.sha256(contents).hexdigest()}"
                    if name not in images:
                        archive.writestr(name, contents)
                        images.add(name)
                    row[field] = name
            archive.writestr('data.json', json.dumps(data, ensure_ascii=False))
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def _restore_image(archive, directory, table, row, field, version, prefix, rollback, source_id):
    """Never extract a ZIP member to a path chosen by the archive."""
    value = row[field] or ''
    folder = _folder(table, row, field)
    if version == 1 and value.startswith("file://"):
        legacy_folder = _folder(table, row, field, source_id)
        name = f"images/{legacy_folder}/{Path(value[7:]).name}"
        # Old exports kept paths even if the source image was missing.
        try:
            archive.getinfo(name)
        except KeyError:
            value = ""
    elif version == 2 and re.fullmatch(r"images/[a-f0-9]{64}", value):
        name = value
    elif value and not value.startswith("resource://"):
        raise ValueError("Invalid artwork reference")
    if not value or value.startswith("resource://"):
        if field == 'backdrop_path':
            return ''
        kind = 'still' if field == 'still_path' else 'poster'
        return f'resource://{prefix}/blank_{kind}.jpg'

    parent = directory / folder
    if parent.resolve() != parent:
        raise ValueError('Unexpected link in library image directory')
    parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with archive.open(name) as source, NamedTemporaryFile(dir=parent, delete=False) as output:
        temp = Path(output.name)
        rollback.callback(temp.unlink, missing_ok=True)
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            output.write(chunk)
    if version == 2 and name != f"images/{digest.hexdigest()}":
        raise ValueError("Artwork checksum mismatch")
    # An existing library never has its art overwritten on a failed merge.
    target = parent / f"tb-{table}-{row['id']}-{digest.hexdigest()}.img"
    if target.is_symlink():
        raise ValueError('Unexpected link in library image directory')
    if target.exists():
        if hashlib.sha256(target.read_bytes()).digest() != digest.digest():
            raise ValueError("Existing artwork checksum mismatch")
        temp.unlink()
    else:
        temp.replace(target)
        rollback.callback(target.unlink, missing_ok=True)
    return f'file://{target}'


def read_manifest(archive: ZipFile, *, max_bytes: int | None = None):
    """Read the shared transfer format without extracting images or opening a database."""
    # Both Ticket Booth formats store the manifest and artwork uncompressed.
    if any(entry.compress_type != ZIP_STORED for entry in archive.infolist()):
        raise ValueError("Unsupported library compression")
    if max_bytes is None:
        contents = archive.read('data.json')
    else:
        entry = archive.getinfo('data.json')
        if entry.file_size > max_bytes:
            raise ValueError('Library manifest exceeds comparison size limit')
        with archive.open(entry) as stream:
            contents = stream.read(max_bytes + 1)
        if len(contents) > max_bytes:
            raise ValueError('Library manifest exceeds comparison size limit')
    data = json.loads(contents, object_pairs_hook=_unique_object)
    version = data.get('version', 1)
    if version not in (1, 2) or not all(isinstance(data[t], list) for t in ('movies', 'series')):
        raise ValueError('Unsupported library format')
    return data, version


def import_library(directory: Path, source: Path, prefix: str, *, sync=None) -> None:
    """Merge supported ZIPs in one transaction; unrelated titles stay intact."""
    directory = directory.resolve()
    if not directory.exists() and (directory.parent / "data.db").exists():
        raise ValueError("Open Ticket Booth to migrate the legacy library before importing")
    with ZipFile(source) as archive, ExitStack() as rollback:
        data, version = read_manifest(archive)
        dates = data.get('episode_air_dates', {})
        if not isinstance(dates, dict):
            raise ValueError('Invalid episode air dates')
        identities = read_manual_ids(data)
        groups = read_manual_episode_ids(data, identities)
        manual_shows = {show['id'] for show in data['series']
                        if show['id'].startswith('M-') or show['manual']}

        directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "data.db")) as db, db:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('BEGIN IMMEDIATE')
            for statement in (library_schema.LANGUAGES, library_schema.MOVIES, library_schema.SERIES,
                              library_schema.SEASONS, library_schema.EPISODES, library_schema.EPISODE_AIR_DATES):
                db.execute(statement)
            library_schema.prepare_library(db)
            library_schema.prepare_series_indexes(db)
            _check_destination_identities(db, identities, groups)
            if sync is not None:
                # A sync applies the approved edits and inserts new titles in
                # this same transaction. Never replace an existing title.
                sync.apply(db)
                for table in ('movies', 'series'):
                    data[table] = [row for row in data[table]
                                   if (table, row['id']) in sync.additions]
            columns = {t: [c[1] for c in db.execute(f'PRAGMA table_info({t})')] for t in _TABLES}
            seen = {t: set() for t in _TABLES}
            assigned = {t: set() for t in _TABLES}
            for table, row, source_id in _records(data):
                # Only the installed schema may define SQL identifiers.
                identifier = row['id']
                if not LIBRARY_ID.fullmatch(identifier) or identifier in seen[table]:
                    raise ValueError(f'Invalid or duplicate ID in {table}')
                seen[table].add(identifier)
                allowed = columns[table]
                nested = {'series': {'seasons'}, 'seasons': {'episodes'}}.get(table, set())
                if set(row) != set(allowed) | nested:
                    raise ValueError(f'Incompatible {table} columns')
                uid = identities.get(table, {}).get(identifier)
                manual_child = table in ('seasons', 'episodes') and source_id in manual_shows
                row['id'] = _manual_id(db, table, row, assigned[table], uid, manual_child)
                assigned[table].add(row['id'])

                if table in ('movies', 'series'):
                    code = row['original_language'] or 'xx'
                    row['original_language'] = code
                    name = data.get('languages', {}).get(code) or code
                    db.execute('INSERT INTO languages (iso_639_1, name) VALUES (?, ?) '
                               'ON CONFLICT(iso_639_1) DO UPDATE SET name=excluded.name '
                               'WHERE languages.name=languages.iso_639_1', (code, name))
                    # Incoming titles replace same-ID titles as stated in the import dialog.
                    # ON DELETE CASCADE removes only the replaced show's children.
                    if uid is None and (identifier.startswith('M-') or row['manual']):
                        uid = library_schema.manual_uid(db, table, row['id'])
                    if sync is None:
                        db.execute(f'DELETE FROM {table} WHERE id = ?', (row['id'],))

                for field in _IMAGES[table]:
                    row[field] = _restore_image(archive, directory, table, row, field,
                                                version, prefix, rollback, source_id)
                placeholders = ', '.join('?' for _ in allowed)
                db.execute(f"INSERT INTO {table} ({', '.join(allowed)}) VALUES ({placeholders})",
                           [row[key] for key in allowed])
                if uid is not None:
                    library_schema.restore_manual_uid(db, table, row['id'], uid)
                if table == 'episodes' and not manual_child and identifier.isdecimal():
                    air_date = library_schema.episode_air_date(dates.get(identifier))
                    if air_date is not None:
                        db.execute('INSERT INTO episode_air_dates (episode_id, air_date) VALUES (?, ?)',
                                   (row['id'], air_date.isoformat()))
                if table == 'episodes' and manual_child and groups:
                    parent = identities['series'][source_id]
                    library_schema.restore_episode_uid(db, row['id'], parent, groups[parent][identifier])
            if assigned['series']:
                normalize_progress(db, assigned['series'])
            if sync is not None:
                sync.validate_result(db)
        rollback.pop_all()
