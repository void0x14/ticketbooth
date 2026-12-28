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


_TABLES = ('movies', 'series', 'seasons', 'episodes')
_IMAGES = {
    'movies': ('poster_path', 'backdrop_path'),
    'series': ('poster_path', 'backdrop_path'),
    'seasons': ('poster_path',),
    'episodes': ('still_path',),
}


def next_manual_id(connection, table):
    """Use numeric ordering: lexicographic MAX would put M-9 after M-10."""
    if table not in _TABLES:
        raise ValueError('Unknown library table')
    number, = connection.execute(
        f"SELECT MAX(CAST(substr(id, 3) AS INTEGER)) FROM {table} WHERE id LIKE 'M-%'"
    ).fetchone()
    return f'M-{(number or 0) + 1}'


def _rows(db, sql, params=()):
    return [dict(row) for row in db.execute(sql, params)]


def _records(data):
    """Use the nested structure, not a source machine's file layout, for parentage."""
    for movie in data['movies']:
        yield 'movies', movie, None
    for series in data['series']:
        source_id = series['id']
        yield 'series', series, source_id
        for season in series['seasons']:
            season['show_id'] = series['id']
            yield 'seasons', season, source_id
            for episode in season['episodes']:
                episode['show_id'] = series['id']
                episode['season_number'] = season['number']
                yield 'episodes', episode, source_id


def _manual_id(db, table, row, assigned):
    """A local sequence number is not a portable identity between devices."""
    identifier = row['id']
    if not identifier.startswith('M-') or not db.execute(
            f'SELECT 1 FROM {table} WHERE id = ?', (identifier,)).fetchone():
        return identifier
    if table in ('movies', 'series'):
        # Reuse a previously imported title even if it had to be renumbered.
        matches = db.execute(
            f"SELECT id FROM {table} WHERE id LIKE 'M-%' AND title IS ? "
            'AND original_title IS ? AND release_date IS ? ORDER BY id = ? DESC, rowid',
            (row['title'], row['original_title'], row['release_date'], identifier))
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


def import_library(directory: Path, source: Path, prefix: str) -> None:
    """Merge supported ZIPs in one transaction; unrelated titles stay intact."""
    directory = directory.resolve()
    if not directory.exists() and (directory.parent / "data.db").exists():
        raise ValueError("Open Ticket Booth to migrate the legacy library before importing")
    with ZipFile(source) as archive, ExitStack() as rollback:
        # Both Ticket Booth formats store the manifest and artwork uncompressed.
        if any(entry.compress_type != ZIP_STORED for entry in archive.infolist()):
            raise ValueError("Unsupported library compression")
        data = json.loads(archive.read('data.json'))
        version = data.get('version', 1)
        if version not in (1, 2) or not all(isinstance(data[t], list) for t in ('movies', 'series')):
            raise ValueError('Unsupported library format')

        directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "data.db")) as db, db:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('BEGIN IMMEDIATE')
            for statement in (library_schema.LANGUAGES, library_schema.MOVIES, library_schema.SERIES,
                              library_schema.SEASONS, library_schema.EPISODES):
                db.execute(statement)
            columns = {t: [c[1] for c in db.execute(f'PRAGMA table_info({t})')] for t in _TABLES}
            seen = {t: set() for t in _TABLES}
            assigned = {t: set() for t in _TABLES}
            for table, row, source_id in _records(data):
                # Only the installed schema may define SQL identifiers.
                identifier = row['id']
                if not re.fullmatch(r'(?:M-)?(?:0|[1-9][0-9]{0,17})', identifier) or identifier in seen[table]:
                    raise ValueError(f'Invalid or duplicate ID in {table}')
                seen[table].add(identifier)
                allowed = columns[table]
                nested = {'series': {'seasons'}, 'seasons': {'episodes'}}.get(table, set())
                if set(row) != set(allowed) | nested:
                    raise ValueError(f'Incompatible {table} columns')
                row['id'] = _manual_id(db, table, row, assigned[table])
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
                    db.execute(f'DELETE FROM {table} WHERE id = ?', (row['id'],))

                for field in _IMAGES[table]:
                    row[field] = _restore_image(archive, directory, table, row, field,
                                                version, prefix, rollback, source_id)
                placeholders = ', '.join('?' for _ in allowed)
                db.execute(f"INSERT INTO {table} ({', '.join(allowed)}) VALUES ({placeholders})",
                           [row[key] for key in allowed])
        rollback.pop_all()
