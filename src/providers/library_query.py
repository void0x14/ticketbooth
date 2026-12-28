# SPDX-License-Identifier: GPL-3.0-or-later
"""JSON library commands without loading the desktop or a metadata provider."""

import argparse
import json
import sqlite3
import sys
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from .title_source import from_library


_TABLES = {'movie': 'movies', 'series': 'series'}
_SUMMARY = 'id, title, original_title, release_date, watched, manual'
_DETAILS = 'add_date, overview, original_language, genres, status, notes'


@contextmanager
def _open_library(directory: Path):
    database = directory / 'data.db'
    if not database.is_file():
        if (directory.parent / 'data.db').is_file():
            raise FileNotFoundError('Open Ticket Booth to migrate the legacy library')
        raise FileNotFoundError('No Ticket Booth library. Open the app or import a library first.')
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        yield db


def _fold(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', (text or '').casefold())
                   if not unicodedata.combining(c))


def _title(row):
    return dict(row) | {'watched': bool(row['watched']), 'manual': bool(row['manual'])}


def list_library(directory: Path, query: str | None = None) -> list[dict]:
    """Return summaries ordered by title; filter by either title when given."""
    term = _fold(query.strip()) if query is not None else None
    if term == '':
        raise ValueError('Search needs a nonempty title')
    with _open_library(directory) as db:
        rows = db.execute(
            f"SELECT 'movie' AS kind, {_SUMMARY} FROM movies "
            f"UNION ALL SELECT 'series' AS kind, {_SUMMARY} FROM series")
        return sorted((_title(row) for row in rows if term is None
                       or term in _fold(row['title']) or term in _fold(row['original_title'])),
                      key=lambda row: (_fold(row['title']), row['kind'], row['id']))


def inspect_library(directory: Path, kind: str, identifier: str) -> dict:
    """Return one title's details, including watch progress for every episode."""
    table = _TABLES[kind]
    extra = 'runtime' if kind == 'movie' else 'seasons_number, episodes_number'
    with _open_library(directory) as db:
        row = db.execute(
            f'SELECT ? AS kind, {_SUMMARY}, {_DETAILS}, {extra} FROM {table} WHERE id = ?',
            (kind, identifier)).fetchone()
        if row is None:
            raise ValueError(f'No {kind} with ID {identifier!r}')
        title = _title(row)
        source = from_library(kind, title['id'], title['manual'])
        title['source'] = asdict(source) if source else None
        if kind == 'series':
            episodes_by_season = {}
            for record in db.execute(
                    'SELECT id, number, season_number, title, runtime, watched FROM episodes '
                    'WHERE show_id = ? ORDER BY number, id', (identifier,)):
                episode = dict(record)
                number = episode.pop('season_number')
                episode['watched'] = bool(episode['watched'])
                episodes_by_season.setdefault(number, []).append(episode)
            title['seasons'] = [
                dict(season) | {'episodes': episodes_by_season.get(season['number'], [])}
                for season in db.execute(
                    'SELECT id, number, title, overview, episodes_number FROM seasons '
                    'WHERE show_id = ? ORDER BY number, id', (identifier,))
            ]
        return title


def run_json_command(directory: Path, command: str, args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=f'ticketbooth {command}',
                                     allow_abbrev=command != '--trakt-history')
    if command == '--trakt-history':
        parser.description = 'Preview Trakt API history JSON locally. Close the app before applying.'
        parser.add_argument('history', type=Path)
        parser.add_argument('--apply', action='store_true', help='Mark matched movies and episodes watched.')
    elif command == '--search-library':
        parser.add_argument('query', help='part of a title or original title')
    elif command == '--inspect-library':
        parser.add_argument('kind', choices=_TABLES)
        parser.add_argument('id', help='ID from the library list or search')
    elif command in ('--compare-library', '--apply-library-edits'):
        parser.description = ('Compare notes and movie/TMDB episode watch state in three ZIPs without importing.'
                              if command == '--compare-library' else
                              'Apply compatible notes and movie/TMDB episode watch state to the current library. '
                              'Close Ticket Booth first. A conflict cancels all edits.')
        parser.add_argument('base', type=Path, help='last shared export')
        if command == '--compare-library':
            parser.add_argument('local', type=Path, help='local export')
        parser.add_argument('incoming', type=Path, help='export from the other device')
    options = parser.parse_args(args)
    try:
        if command == '--trakt-history':
            from .trakt_sync import TraktError, preview, read_history, receive

            try:
                operation = receive if options.apply else preview
                plan = operation(directory / 'data.db', read_history(options.history))
                result = plan.report() | {'applied': len(plan.incoming) if options.apply else 0}
            except TraktError as error:
                parser.exit(1, f'ticketbooth: {error}\n')
        elif command == '--compare-library':
            from .library_compare import compare_libraries

            result = compare_libraries(options.base, options.local, options.incoming)
        elif command == '--apply-library-edits':
            from .library_compare import apply_library_edits

            result = apply_library_edits(directory, options.base, options.incoming)
        elif command == '--inspect-library':
            result = inspect_library(directory, options.kind, options.id)
        else:
            result = list_library(directory, getattr(options, 'query', None))
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'ticketbooth: {error}\n')
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + '\n').encode('utf-8'))
    if command == '--apply-library-edits' and result['conflicts']:
        return 3
    return 0
