# SPDX-License-Identifier: GPL-3.0-or-later
"""Watch progress based on the last aired episode already stored in the library."""

import re
from datetime import date
from itertools import chain, groupby


_RUNNING = {'returning series', 'in production', 'planned', 'pilot'}
DB_VERSION = 1  # First database revision with release-aware watch summaries.


def series_is_open(in_production, status, next_air_date, manual):
    if in_production or (not manual and (status or '').casefold() in _RUNNING):
        return True
    if manual or not next_air_date:
        return False
    try:
        return date.fromisoformat(next_air_date) >= date.today()
    except (TypeError, ValueError):
        return False


def last_aired(number):
    match = re.fullmatch(r'([0-9]{1,9})\.([0-9]{1,9})', str(number or ''))
    return tuple(map(int, match.groups())) if match else None


def episode_is_available(manual, latest, last_air_date, next_air_date, status, first_air_date, season, number):
    # Manual entries are the user's own episode list, not a provider schedule.
    if manual:
        return True
    if latest is not None:
        return (season, number) <= latest
    # Old imports may not include a last episode number. A planned premiere
    # without any known airing is not evidence that the listed episodes aired.
    if last_air_date:
        return True
    if next_air_date or (status or '').casefold() in {'planned', 'pilot', 'in production'}:
        return False
    try:
        return not first_air_date or date.fromisoformat(first_air_date) <= date.today()
    except (TypeError, ValueError):
        return True


def aired_episodes(meta, episodes):
    """Accept TMDB chronology without discarding local flags on future rows."""
    manual, number, *schedule = meta
    latest = last_aired(number)
    return [(identifier, season, episode, watched)
            for identifier, season, episode, watched in episodes
            if episode_is_available(manual, latest, *schedule, season, episode)]


def episodes_for(db, show_id):
    return db.execute('SELECT id, season_number, number, watched '
                      'FROM episodes WHERE show_id = ?', (show_id,))


def metadata_for(db, show_id):
    return db.execute('SELECT manual, last_episode_number, last_air_date, next_air_date, status, release_date '
                      'FROM series WHERE id = ?', (show_id,)).fetchone()


def season_states(db, show_id):
    """Return total, released and watched counts for each season in display order."""
    meta = metadata_for(db, show_id)
    if meta is None:
        return {}
    manual, number, *schedule = meta
    latest = last_aired(number)
    rows = db.execute('SELECT season_number, number, watched FROM episodes '
                      'WHERE show_id = ? ORDER BY season_number, number', (show_id,))
    result = {}
    for season, group in groupby(rows, key=lambda row: row[0]):
        total = released = seen = 0
        for _, episode, watched in group:
            total += 1
            if episode_is_available(manual, latest, *schedule, season, episode):
                released += 1
                seen += bool(watched)
        result[season] = total, released, seen
    return result


def refresh_progress(db, show_id, *, mark_notification_read=False):
    meta = metadata_for(db, show_id)
    if meta is None:
        return
    caught_up, watched_latest = _progress(meta, episodes_for(db, show_id))
    db.execute('UPDATE series SET watched = ?, '
               'new_release = CASE WHEN ? THEN 0 ELSE new_release END WHERE id = ?',
               (caught_up, mark_notification_read and watched_latest, show_id))


def _progress(meta, rows):
    episodes = aired_episodes(meta, rows)
    latest = last_aired(meta[1])
    watched_latest = latest is not None and any(
        (season, episode) == latest and watched for _, season, episode, watched in episodes)
    # A partial library response must not report completion while the known
    # latest released episode is still missing from the local library.
    caught_up = (bool(episodes) and all(row[3] for row in episodes)
                 and (meta[0] or latest is None or watched_latest))
    return caught_up, watched_latest


def normalize_progress(db, show_ids=None, *, mark_notification_read=False):
    """Repair summaries for several shows in one pass; never touch episode history."""
    rows = db.execute('SELECT s.id, s.watched, s.new_release, s.manual, s.last_episode_number, '
                      's.last_air_date, s.next_air_date, s.status, s.release_date, '
                      'e.id, e.season_number, e.number, e.watched '
                      'FROM series s LEFT JOIN episodes e ON e.show_id = s.id ORDER BY s.id')
    changes = []
    for show_id, group in groupby(rows, key=lambda row: row[0]):
        if show_ids is not None and show_id not in show_ids:
            continue
        first = next(group)
        episodes = (row[9:] for row in chain((first,), group) if row[9] is not None)
        caught_up, watched_latest = _progress(first[3:9], episodes)
        clear_notification = bool(first[2]) and mark_notification_read and watched_latest
        if bool(first[1]) != caught_up or clear_notification:
            changes.append((caught_up, clear_notification, show_id))
    db.executemany('UPDATE series SET watched = ?, '
                   'new_release = CASE WHEN ? THEN 0 ELSE new_release END WHERE id = ?', changes)
