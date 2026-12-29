# SPDX-License-Identifier: GPL-3.0-or-later
"""TMDB v3 account access and additive watchlist reconciliation."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from threading import Event
from urllib.parse import quote

from .title_source import TitleSource, from_library, from_tmdb_result
from .tmdb_client import TMDBClient


@dataclass(frozen=True)
class Addition:
    source: TitleSource
    title: str
    destination: str
    added_on: str | None = None


def _outgoing(kind, key, title, manual, watched, added_on) -> Addition | None:
    source = from_library(kind, key, manual=manual != 0)
    if source and watched == 0:
        return Addition(source, title or key, 'tmdb', added_on)
    return None


def _read_library(database: Path):
    return closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True))


class Watchlist:
    """One browser consent, scoped to a dialog. No persistent account state."""

    def __init__(self, get_client: Callable[[], TMDBClient]):
        self._get_client = get_client
        self._client = get_client()
        self._token = None
        self._session = None
        self._account = None
        self.username = ''
        self.stop = Event()

    def _check(self):
        if self.stop.is_set() or self._get_client() != self._client:
            raise ConnectionError('Cancelled or TMDB settings changed')

    def _request(self, path, **kwargs):
        self._check()
        data = self._client.request(path, **kwargs)
        if not isinstance(data, dict) or data.get('success') is False:
            raise ConnectionError('Invalid TMDB account response')
        return data

    def authorize(self) -> str:
        data = self._request('authentication/token/new')
        token = data.get('request_token')
        if not isinstance(token, str) or not token or data.get('success') is not True:
            raise ConnectionError('No TMDB token')
        self._token = token
        return 'https://www.themoviedb.org/authenticate/' + quote(token, safe='')

    def connect(self):
        if not self._token or self._session:
            raise ConnectionError('Missing TMDB authorization')
        data = self._request('authentication/session/new', method='POST',
                             body={'request_token': self._token})
        session = data.get('session_id')
        if not isinstance(session, str) or not session or data.get('success') is not True:
            raise ConnectionError('No TMDB session')
        self._session = session
        self._token = None
        # Without an explicit account ID, TMDB resolves the approved user.
        data = self._request('account', session_id=session)
        account = data.get('id')
        if type(account) is not int or account < 1 or not isinstance(data.get('username'), str):
            raise ConnectionError('Missing TMDB account')
        self._account = account
        self.username = data['username'] or str(account)

    def disconnect(self):
        """Forget locally even if revocation is unavailable."""
        session, self._session = self._session, None
        self._account = self._token = None
        self.username = ''
        if session:
            if self._get_client().offline:
                raise ConnectionError('Offline')
            result = self._client.request('authentication/session', method='DELETE',
                                          body={'session_id': session})
            if not isinstance(result, dict) or (result.get('success') is not True
                                                and result.get('status_code') != 13):
                raise ConnectionError('Could not revoke TMDB session')

    def _remote(self) -> dict[TitleSource, str]:
        if not self._account or not self._session:
            raise ConnectionError('Not connected')
        titles = {}
        for media, path, label in (('movie', 'movies', 'title'), ('tv', 'tv', 'name')):
            page = 1
            total = None
            count = len(titles)
            while True:
                data = self._request(f'account/{self._account}/watchlist/{path}',
                                     session_id=self._session, language=self._client.language,
                                     page=page, sort_by='created_at.asc')
                pages, rows = data.get('total_pages'), data.get('results')
                if (data.get('page') != page or type(pages) is not int or pages < 0
                        or not isinstance(rows, list) or type(data.get('total_results')) is not int
                        or (total is not None and total != data['total_results'])
                        or (not rows and (pages > 1 or data['total_results']))):
                    raise ConnectionError('Incomplete TMDB watchlist')
                total = data['total_results']
                for row in rows:
                    if not isinstance(row, dict) or row.get('media_type', media) != media:
                        raise ConnectionError('Unexpected watchlist item')
                    source = from_tmdb_result(dict(row, media_type=media))
                    if not source or source in titles or not isinstance(row.get(label), str):
                        raise ConnectionError('Inconsistent TMDB watchlist')
                    titles[source] = row[label] or source.external_id
                if page >= pages:
                    break
                page += 1
            if len(titles) - count != total:
                raise ConnectionError('TMDB watchlist changed during download')
        return titles

    def preview(self, database: Path) -> list[Addition]:
        """Match by provider, kind and ID, never by display title."""
        remote = self._remote()
        additions = []
        occupied = set()
        with _read_library(database) as db:
            for kind, key, title, manual, watched, added_on in db.execute(
                    "SELECT 'movie', id, title, manual, watched, add_date FROM movies "
                    "UNION ALL SELECT 'series', id, title, manual, watched, add_date FROM series"):
                # Even a manual row with a numeric key occupies its local slot.
                occupied.add((kind, key))
                item = _outgoing(kind, key, title, manual, watched, added_on)
                if item and item.source not in remote:
                    additions.append(item)
        additions.extend(Addition(source, title, 'local') for source, title in remote.items()
                         if (source.kind, source.library_id) not in occupied)
        return sorted(additions, key=lambda item: item.title.casefold())

    def add(self, item: Addition, database: Path, add_local: Callable) -> bool:
        """Return False when the approved local record is no longer eligible."""
        self._check()
        if not self._account or not self._session:
            raise ConnectionError('Not connected')
        if item.destination == 'local':
            if add_local(item.source) is None:
                raise ValueError('Could not save title')
        elif item.destination == 'tmdb':
            kind, key = item.source.kind, item.source.library_id
            table = 'movies' if kind == 'movie' else 'series'
            # Fresh, indexed read immediately before the outbound request. A
            # long batch must not send a watched, removed or replaced title.
            with _read_library(database) as db:
                row = db.execute(f'SELECT title, manual, watched, add_date FROM {table} WHERE id = ?',
                                 (key,)).fetchone()
            if row is None or _outgoing(kind, key, *row) != item:
                return False
            data = self._request(
                f'account/{self._account}/watchlist', method='POST', session_id=self._session,
                body={'media_type': 'movie' if item.source.kind == 'movie' else 'tv',
                      'media_id': item.source.tmdb_id, 'watchlist': True})
            # v3 documents status_code without a success field (1: added,
            # 12: updated). A failed or ambiguous POST must not be retried.
            code = data.get('status_code')
            if not (type(code) is int and code in (1, 12)) and data.get('success') is not True:
                raise ConnectionError('Could not confirm addition')
        else:
            raise ValueError('Invalid destination')
        return True
