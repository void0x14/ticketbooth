# SPDX-License-Identifier: GPL-3.0-or-later
"""Choose a private library without moving the current one or loading GTK."""

import fcntl
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from . import library_schema

_ART = ('poster', 'background', 'series')
_FILES = {'data.db', 'data.db-journal', 'data.db-shm', 'data.db-wal', *_ART}
_LEGACY_NEXTCLOUD = re.compile(r'[0-9a-f]{64}\.zip')
_ART_COLUMNS = (
    ('movies', 'poster_path', 'poster'),
    ('movies', 'backdrop_path', 'background'),
    ('series', 'poster_path', 'poster'),
    ('series', 'backdrop_path', 'background'),
    ('seasons', 'poster_path', 'series'),
    ('episodes', 'still_path', 'series'),
)


class LibraryLocation:
    def __init__(self, app_id: str):
        self.app_id = app_id
        self.default = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share') / app_id
        config = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config')
        self.selection = config / app_id / 'library.json'

    def selected(self) -> tuple[Path, str | None]:
        try:
            config = json.loads(self.selection.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return self.default, None
        if (not isinstance(config, dict) or not isinstance(config.get('folder'), str)
                or not Path(config['folder']).is_absolute()
                or not isinstance(config.get('identity'), str) or not config['identity']):
            raise ValueError('Invalid library selection')
        return Path(config['folder']), config['identity']

    def reset(self) -> None:
        """Forget the location, not the library."""
        self.selection.unlink(missing_ok=True)

    def select(self, folder: Path, *, create: bool, current: Path) -> None:
        folder = folder.resolve(strict=True)
        reserved = (self.default, self.selection.parent, current)
        if any(folder.is_relative_to(path.resolve()) or path.resolve().is_relative_to(folder)
               for path in reserved):
            raise ValueError('Choose a separate library folder')
        if create:
            self._create(folder, current)
        with self._open(folder, writable=True) as identity:
            self.selection.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            output = NamedTemporaryFile('w', dir=self.selection.parent, delete=False)
            pending = Path(output.name)
            try:
                with output:
                    json.dump({'folder': str(folder), 'identity': identity}, output)
                pending.replace(self.selection)
            finally:
                pending.unlink(missing_ok=True)

    def _create(self, folder: Path, current: Path) -> None:
        if any(folder.iterdir()):
            raise ValueError('Choose an empty folder')
        database = folder / 'data.db'
        # Reserve the name exclusively. Never truncate, replace, or initialize an
        # existing file, even if a sync client added it after the chooser closed.
        database.touch(mode=0o600, exist_ok=False)
        for name in _ART:
            (folder / name).mkdir(mode=0o700)
        with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for statement in (library_schema.LANGUAGES, library_schema.MOVIES, library_schema.SERIES,
                              library_schema.SEASONS, library_schema.EPISODES):
                db.execute(statement)
            library_schema.prepare_manual_ids(db)
            # The language list belongs to setup, not the user's watch history.
            with closing(sqlite3.connect((current / 'data.db').as_uri() + '?mode=ro', uri=True)) as source:
                db.executemany('INSERT INTO languages VALUES (?, ?)',
                               source.execute('SELECT iso_639_1, name FROM languages'))
            db.execute('CREATE TABLE library_location (identity TEXT PRIMARY KEY, app_id TEXT, root TEXT)')
            db.execute('INSERT INTO library_location VALUES (?, ?, ?)', (uuid4().hex, self.app_id, str(folder)))

    @contextmanager
    def active(self, *, writable: bool):
        with self.active_selection(writable=writable) as (folder, _identity):
            yield folder

    @contextmanager
    def active_selection(self, *, writable: bool):
        folder, identity = self.selected()
        if identity is None:
            yield self.default, None
            return
        with self._open(folder, writable=writable, expected=identity) as active_identity:
            yield folder, active_identity

    @staticmethod
    def _known_entry(path: Path) -> bool:
        if path.is_symlink():
            return False
        if path.name in _FILES:
            return True
        # Older Nextcloud builds kept their baseline beside the library.
        # Accept only their exact file layout; the next sync copies it out.
        return (path.name == 'nextcloud' and path.is_dir()
                and all(not item.is_symlink() and item.is_file()
                        and _LEGACY_NEXTCLOUD.fullmatch(item.name)
                        for item in path.iterdir()))

    @contextmanager
    def _open(self, folder: Path, *, writable: bool, expected: str | None = None):
        """Never substitute a new database for an unavailable or replaced one."""
        database = folder / 'data.db'
        if (folder.resolve(strict=True) != folder or not database.is_file()
                or any(not self._known_entry(p) for p in folder.iterdir())
                or any(not (folder / name).is_dir() for name in _ART)):
            raise ValueError('Incomplete library or conflicting files')
        mode = 'rw' if writable else 'ro'
        with database.open('rb') as lease:
            # This coordinates our local writers only, not two sync clients.
            if writable:
                if not os.access(folder, os.W_OK) or not os.access(database, os.W_OK):
                    raise PermissionError('Cannot write to library folder or database')
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise ValueError('Library in use. Close Ticket Booth before editing.') from error
            with closing(sqlite3.connect(database.as_uri() + '?mode=' + mode, uri=True,
                                         timeout=0.25)) as db, db:
                db.execute('BEGIN IMMEDIATE' if writable else 'BEGIN')
                row = db.execute('SELECT identity, root FROM library_location WHERE app_id = ?',
                                 (self.app_id,)).fetchone()
                if not row or not row[0] or (expected is not None and row[0] != expected):
                    raise ValueError('Different library at saved location')
                if row[1] != str(folder) and not writable:
                    raise ValueError('Open Ticket Booth first to update artwork paths')
                if writable:
                    self._rebase_artwork(db, row[1], folder)
            yield row[0]

    @staticmethod
    def _rebase_artwork(db, old_root: str, folder: Path) -> None:
        """The same folder can have different document portal paths on two devices."""
        if not isinstance(old_root, str) or not Path(old_root).is_absolute():
            raise ValueError('Missing original artwork location')
        old = f'file://{old_root}/'
        new = f'file://{folder}/'
        # Deletion also removes the matching series subfolder and artwork.
        # Never let a stale absolute path point back at another library.
        if db.execute("SELECT 1 FROM series WHERE id GLOB '*[/.]*' OR id = '' LIMIT 1").fetchone():
            raise ValueError('Invalid series folder')
        for table, field, directory in _ART_COLUMNS:
            prefix = f'{old}{directory}/'
            if db.execute(f"""SELECT 1 FROM {table} WHERE {field} GLOB 'file*' AND (
                           substr({field}, 1, ?) != ? OR instr({field}, '/../') > 0)
                           LIMIT 1""", (len(prefix), prefix)).fetchone():
                raise ValueError('Artwork outside this library')
            if new != old:
                db.execute(f'UPDATE {table} SET {field} = ? || substr({field}, ?) '
                           f'WHERE substr({field}, 1, ?) = ?', (new, len(old) + 1, len(old), old))
        if new != old:
            db.execute('UPDATE library_location SET root = ?', (str(folder),))
