# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
"""Shared SQLite schema for desktop setup and offline library restore."""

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

LANGUAGES = """
CREATE TABLE IF NOT EXISTS languages (
    iso_639_1 TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
"""


def format_manual_id(number):
    """Do not allocate a local ID that the archive format cannot represent."""
    if not 0 <= number < 10**18:
        raise ValueError('Manual ID exceeds the library format limit')
    return f'M-{number}'


def has_manual_ids(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_ids'").fetchone() is not None


def prepare_manual_ids(db):
    """Install and backfill once inside the caller's write transaction."""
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
