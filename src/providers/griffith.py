# SPDX-License-Identifier: GPL-3.0-or-later
"""Add films from Griffith's full CSV/XML exports and SQLite backup ZIPs."""

import csv
import io
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from gettext import gettext as _
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from .library_archive import next_manual_id
from .library_schema import format_manual_id, restore_manual_uid

_FIELDS = ('number', 'o_title', 'title', 'year', 'runtime', 'genre', 'seen', 'plot', 'notes')
_MAX_TEXT = 32 * 1024 * 1024
_MAX_BACKUP = 512 * 1024 * 1024
_MAX_MOVIES = 100_000


@dataclass(frozen=True)
class Movie:
    uid: str
    title: str
    original_title: str
    year: str
    runtime: int
    genres: str
    watched: bool
    overview: str
    notes: str


@dataclass(frozen=True)
class Preview:
    movies: tuple[Movie, ...]
    skipped: int


def _csv(text):
    reader = csv.reader(io.StringIO(text, newline=''), strict=True)
    header = next(reader, [])
    if len(set(header)) != len(header) or not set(_FIELDS).issubset(header):
        raise ValueError('Expected a full Griffith CSV export')
    for row in reader:
        if row:
            yield dict(zip(header, row, strict=True))


def _xml(text):
    # Read only Griffith's flat root/movie/field structure. Check decoded
    # UTF-8 (not raw bytes) before feeding anything to the XML parser.
    if '<!DOCTYPE' in text:
        raise ValueError('Document types are not supported')
    depth = 0
    for event, node in ElementTree.iterparse(io.StringIO(text), events=('start', 'end')):
        if event == 'start':
            depth += 1
            if depth == 1:
                if node.tag != 'root':
                    raise ValueError('Expected a full Griffith XML export')
                root = node
            elif (depth == 2 and node.tag != 'movie') or depth > 3:
                raise ValueError('Unexpected XML structure')
            continue
        if depth == 2:
            # The exporter also writes several unrelated <name> elements.
            row = {}
            for field in node:
                if field.tag in _FIELDS:
                    if field.tag in row:
                        raise ValueError('Duplicate movie field')
                    row[field.tag] = field.text or ''
            if len(row) != len(_FIELDS):
                raise ValueError('Missing movie field')
            yield row
            root.clear()
        depth -= 1


def _backup(path):
    # Never load Griffith preferences, follow poster paths or extract names
    # from the ZIP. Only the single, bounded database goes into a private dir.
    with TemporaryDirectory() as folder:
        target = Path(folder) / 'movies.db'
        with ZipFile(path) as archive:
            entries = archive.infolist()
            databases = [entry for entry in entries if entry.filename.endswith('.db')]
            if len(databases) != 1 or 'griffith.cfg' not in archive.namelist():
                raise ValueError('Expected a Griffith backup')
            entry = databases[0]
            if ('/' in entry.filename or '\\' in entry.filename or entry.flag_bits & 1
                    or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or entry.file_size > _MAX_BACKUP):
                raise ValueError('Invalid Griffith database entry')
            with archive.open(entry) as source, target.open('xb') as dest:
                while chunk := source.read(1024 * 1024):
                    dest.write(chunk)

        with closing(sqlite3.connect(target.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_TEXT)
            if db.execute("SELECT type FROM pragma_table_list WHERE schema='main' "
                          "AND name='movies'").fetchone() != ('table',):
                raise ValueError('Missing Griffith movies table')
            columns = {row[1] for row in db.execute('PRAGMA main.table_info(movies)')}
            if not columns.issuperset(_FIELDS):
                raise ValueError('Incompatible Griffith database')
            if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
                raise ValueError('Damaged Griffith database')
            db.row_factory = sqlite3.Row
            yield from db.execute('SELECT number, o_title, title, year, runtime, '
                                  'genre, seen, plot, notes FROM main.movies')


def _records(path):
    if not path.is_file():
        raise ValueError('Expected a regular file')
    if path.suffix.lower() == '.zip':
        if path.stat().st_size > _MAX_BACKUP + 1024 * 1024:
            raise ValueError('Oversized Griffith archive')
        yield from _backup(path)
        return
    with path.open('rb') as source:
        raw = source.read(_MAX_TEXT + 1)
    if len(raw) > _MAX_TEXT or b'\x00' in raw:
        raise ValueError('Invalid Griffith export')
    text = raw.decode('utf-8-sig')
    if path.suffix.lower() == '.csv':
        yield from _csv(text)
    elif path.suffix.lower() == '.xml':
        yield from _xml(text)
    else:
        raise ValueError('Unsupported Griffith file')


def _movie(row):
    title = row['title'].strip() or row['o_title'].strip()
    original = row['o_title'].strip()
    year = row['year'].strip()
    number = row['number'].strip()
    runtime = row['runtime'].strip() or '0'
    seen = row['seen'].strip().lower()
    if (not title or len(title) > 1024 or len(original) > 1024
            or not re.fullmatch('[0-9]{1,18}', number)
            or (year and not re.fullmatch('[1-9][0-9]{3}', year))
            or not re.fullmatch('[0-9]{1,5}', runtime)
            or seen not in ('true', 'false', '1', '0')):
        raise ValueError('Invalid Griffith movie')
    # Griffith numbers are local to one collection, not TMDB IDs. Include
    # the original title and year to avoid matching an unrelated film #1.
    identity = [int(number), normalize('NFC', original or title), year]
    uid = uuid5(NAMESPACE_URL, 'griffith:movie:' + json.dumps(identity)).hex
    genres = ','.join(part.strip() for part in row['genre'].split(',') if part.strip())
    return Movie(uid, title, original, year, int(runtime), genres, seen in ('true', '1'),
                 row['plot'], row['notes'])


def _known(db):
    return {uid for uid, in db.execute("SELECT uid FROM manual_ids WHERE kind='movies'")}


def preview(path: Path, database: Path) -> Preview:
    """Validate the whole file without modifying the library; freeze what was shown."""
    movies = {}
    size = 0
    for index, record in enumerate(_records(path), 1):
        if index > _MAX_MOVIES:
            raise ValueError('Too many movies')
        row = {}
        for key in _FIELDS:
            value = record[key]
            if value is not None and not isinstance(value, (int, str)):
                raise ValueError('Invalid field type')
            text = '' if value is None else str(value)
            size += len(text)
            if size > _MAX_TEXT or '\x00' in text:
                raise ValueError('Invalid or oversized collection')
            row[key] = text
        movie = _movie(row)
        if movie.uid in movies:
            raise ValueError('Duplicate Griffith movie identity')
        movies[movie.uid] = movie
    if not movies:
        raise ValueError('Empty collection')
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        known = _known(db)
    pending = tuple(movie for uid, movie in movies.items() if uid not in known)
    return Preview(pending, len(movies) - len(pending))


def add(selection: Preview, database: Path, prefix: str) -> int:
    """Insert only previewed films in one transaction, rechecking after locking."""
    with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        known = _known(db)
        pending = [movie for movie in selection.movies if movie.uid not in known]
        if not pending:
            return 0
        first = int(next_manual_id(db, 'movies', len(pending))[2:])
        db.execute("INSERT OR IGNORE INTO languages (iso_639_1, name) VALUES ('xx', ?)",
                   (_('No language'),))
        today = date.today().isoformat()
        poster = f'resource://{prefix}/blank_poster.jpg'
        for number, movie in enumerate(pending, first):
            identifier = format_manual_id(number)
            db.execute("""
                INSERT INTO movies
                  (id, title, original_title, release_date, runtime, genres, watched, overview,
                   notes, add_date, poster_path, manual, original_language, activate_notification,
                   new_release, recent_change, soon_release, budget, revenue, color, backdrop_path,
                   status, tagline)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'xx', 0, 0, 0, 0, 0, 0, 0, '', '', '')
            """, (identifier, movie.title, movie.original_title, movie.year, movie.runtime,
                  movie.genres, movie.watched, movie.overview, movie.notes, today, poster))
            restore_manual_uid(db, 'movies', identifier, movie.uid)
        return len(pending)
