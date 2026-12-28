# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
"""Shared SQLite schema for desktop setup and offline library restore."""

from datetime import date

MOVIES = """
CREATE TABLE IF NOT EXISTS movies (
    activate_notification BOOLEAN,
    add_date TEXT,
    backdrop_path TEXT,
    budget INTEGER,
    color BOOLEAN,
    genres TEXT,
    id TEXT PRIMARY KEY,
    manual BOOLEAN,
    notes TEXT,
    new_release BOOLEAN,
    original_language TEXT,
    original_title TEXT,
    overview TEXT,
    poster_path TEXT,
    recent_change BOOLEAN,
    release_date TEXT,
    revenue INTEGER,
    runtime INTEGER,
    soon_release BOOLEAN,
    status TEXT,
    tagline TEXT,
    title TEXT,
    watched BOOLEAN,
    FOREIGN KEY (original_language) REFERENCES languages (iso_639_1)
);
"""

SERIES = """
CREATE TABLE IF NOT EXISTS series (
    add_date TEXT,
    backdrop_path TEXT,
    color BOOLEAN,
    created_by TEXT,
    episodes_number INT,
    genres TEXT,
    id TEXT PRIMARY KEY,
    in_production BOOLEAN,
    last_air_date TEXT,
    last_episode_number TEXT,
    manual BOOLEAN,
    next_air_date TEXT,
    new_release BOOLEAN,
    notes TEXT,
    original_language TEXT,
    original_title TEXT,
    overview TEXT,
    poster_path TEXT,
    recent_change BOOLEAN,
    release_date TEXT,
    seasons_number INT,
    soon_release BOOLEAN,
    status TEXT,
    tagline TEXT,
    title TEXT,
    watched BOOLEAN,
    activate_notification BOOLEAN,
    FOREIGN KEY (original_language) REFERENCES languages (iso_639_1)
);
"""

SEASONS = """
CREATE TABLE IF NOT EXISTS seasons (
    episodes_number INTEGER,
    id TEXT PRIMARY KEY,
    number INTEGER,
    overview TEXT,
    poster_path TEXT,
    title TEXT,
    show_id INTEGER,
    FOREIGN KEY (show_id) REFERENCES series (id) ON DELETE CASCADE
);
"""

EPISODES = """
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    number INTEGER,
    overview TEXT,
    runtime INTEGER,
    season_number INTEGER,
    show_id INTEGER,
    still_path TEXT,
    title TEXT,
    watched BOOLEAN,
    FOREIGN KEY (show_id) REFERENCES series (id) ON DELETE CASCADE
);
"""

# Preserve the nine-column episode layout used by older clients and ZIPs.
EPISODE_AIR_DATES = """
CREATE TABLE IF NOT EXISTS episode_air_dates (
    episode_id TEXT PRIMARY KEY NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    air_date TEXT NOT NULL
);
"""

LANGUAGES = """
CREATE TABLE IF NOT EXISTS languages (
    iso_639_1 TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
"""


def episode_air_date(value) -> date | None:
    """TMDB supplies calendar dates, not timestamps. Missing dates are unknown."""
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


# Additive desktop migrations. An old database can arrive independently of
# GSettings, and CREATE TABLE IF NOT EXISTS does not upgrade existing tables.
_TITLE_DEFAULTS = {
    'movies': {
        'notes': "TEXT DEFAULT ''",
        'color': 'BOOLEAN DEFAULT 0',
        'recent_change': 'BOOLEAN DEFAULT 0',
        'activate_notification': 'BOOLEAN DEFAULT 0',
        'new_release': 'BOOLEAN DEFAULT 0',
        'soon_release': 'BOOLEAN DEFAULT 0',
    },
    'series': {
        'notes': "TEXT DEFAULT ''",
        'last_air_date': "TEXT DEFAULT ''",
        'color': 'BOOLEAN DEFAULT 0',
        'new_release': 'BOOLEAN DEFAULT 0',
        'recent_change': 'BOOLEAN DEFAULT 0',
        'next_air_date': "TEXT DEFAULT ''",
        'soon_release': 'BOOLEAN DEFAULT 0',
        'activate_notification': 'BOOLEAN DEFAULT 0',
        'last_episode_number': "TEXT DEFAULT ''",
    },
}


def ensure_title_columns(db, table):
    """Repair only absent columns, in the same transaction as the write."""
    defaults = _TITLE_DEFAULTS[table]
    columns = {row[1].lower() for row in db.execute(f'PRAGMA table_info({table})')}
    if defaults.keys() <= columns:
        return
    if not db.in_transaction:
        # Another process may have repaired this table while we waited.
        db.execute('BEGIN IMMEDIATE')
        columns = {row[1].lower() for row in db.execute(f'PRAGMA table_info({table})')}
    for name, definition in defaults.items():
        if name not in columns:
            db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')


def prepare_library(db):
    """Prepare local reads and writes without a TMDB refresh or row updates."""
    for table in _TITLE_DEFAULTS:
        ensure_title_columns(db, table)
    if not has_manual_episode_ids(db):
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        prepare_manual_ids(db)


def prepare_series_indexes(db):
    """Support ordered child lookups and cascades on new and existing libraries."""
    db.execute('CREATE INDEX IF NOT EXISTS seasons_by_show ON seasons(show_id, number)')
    db.execute('CREATE INDEX IF NOT EXISTS episodes_by_season '
               'ON episodes(show_id, season_number, number)')


def format_manual_id(number):
    """Do not allocate a local ID that the archive format cannot represent."""
    if not 0 <= number < 10**18:
        raise ValueError('Manual ID exceeds the library format limit')
    return f'M-{number}'


def has_manual_ids(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_ids'").fetchone() is not None


def has_manual_episode_ids(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_episode_ids'").fetchone() is not None


def prepare_manual_ids(db):
    """Install and backfill once inside the caller's write transaction."""
    _prepare_title_ids(db)
    if has_manual_episode_ids(db):
        return
    # Do not add a new kind to manual_ids: earlier clients iterate its two
    # known kinds. The parent identity must be restored before child inserts.
    db.execute("""
        CREATE TABLE manual_episode_ids (
            local_id TEXT PRIMARY KEY NOT NULL,
            series_uid TEXT NOT NULL REFERENCES manual_ids(uid) ON DELETE CASCADE,
            uid TEXT NOT NULL UNIQUE
        )
    """)
    db.execute('CREATE INDEX manual_episode_parent ON manual_episode_ids(series_uid)')
    db.execute("""
        INSERT INTO manual_episode_ids
        SELECT e.id, s.uid, lower(hex(randomblob(16)))
          FROM episodes e JOIN manual_ids s ON s.kind = 'series'
           AND s.local_id = CAST(e.show_id AS TEXT)
    """)
    db.execute("""
        CREATE TRIGGER episodes_manual_insert AFTER INSERT ON episodes BEGIN
            INSERT INTO manual_episode_ids
            SELECT NEW.id, uid, lower(hex(randomblob(16))) FROM manual_ids
             WHERE kind = 'series' AND local_id = CAST(NEW.show_id AS TEXT);
        END
    """)
    db.execute("""
        CREATE TRIGGER episodes_manual_delete AFTER DELETE ON episodes BEGIN
            DELETE FROM manual_episode_ids WHERE local_id = OLD.id;
        END
    """)


def _prepare_title_ids(db):
    if has_manual_ids(db):
        return
    db.execute("""
        CREATE TABLE manual_ids (
            kind TEXT NOT NULL,
            local_id TEXT NOT NULL,
            uid TEXT NOT NULL UNIQUE,
            PRIMARY KEY (kind, local_id)
        )
    """)
    # Keep SQLite row layouts intact for older clients. A reused number is a
    # new title, even if the deleting connection did not enable foreign keys.
    for table in ('movies', 'series'):
        db.execute(f"""
            INSERT INTO manual_ids SELECT '{table}', id, lower(hex(randomblob(16)))
            FROM {table} WHERE id GLOB 'M-*' OR manual
        """)
        db.execute(f"""
            CREATE TRIGGER {table}_manual_insert AFTER INSERT ON {table}
            WHEN NEW.id GLOB 'M-*' OR NEW.manual BEGIN
                INSERT INTO manual_ids VALUES ('{table}', NEW.id, lower(hex(randomblob(16))));
            END
        """)
        db.execute(f"""
            CREATE TRIGGER {table}_manual_delete AFTER DELETE ON {table}
            WHEN OLD.id GLOB 'M-*' OR OLD.manual BEGIN
                DELETE FROM manual_ids WHERE kind = '{table}' AND local_id = OLD.id;
            END
        """)


def manual_uid(db, table, identifier):
    match = db.execute('SELECT uid FROM manual_ids WHERE kind = ? AND local_id = ?',
                       (table, identifier)).fetchone()
    return match[0] if match else None


def restore_manual_uid(db, table, identifier, uid):
    """A replacement carries its old identity, not the temporary new one."""
    updated = db.execute('UPDATE manual_ids SET uid = ? WHERE kind = ? AND local_id = ?',
                         (uid, table, identifier))
    if not updated.rowcount:
        raise ValueError('Missing manual title identity')


def manual_series_identity(db, series_id):
    """Capture IDs separately from metadata to detect stale editor snapshots."""
    uid = manual_uid(db, 'series', series_id)
    if uid is None:
        raise LookupError('Manual series is missing')
    children = dict(db.execute("""
        SELECT e.id, m.uid FROM episodes e LEFT JOIN manual_episode_ids m
          ON m.local_id = e.id AND m.series_uid = ?
         WHERE e.show_id = ?
    """, (uid, series_id)))
    if None in children.values():
        raise ValueError('Missing manual episode identity')
    return uid, children


def restore_episode_uid(db, identifier, parent, uid):
    updated = db.execute('UPDATE manual_episode_ids SET uid = ? WHERE local_id = ? AND series_uid = ?',
                         (uid, identifier, parent))
    if not updated.rowcount:
        raise ValueError('Missing manual episode or mismatched parent')
