# SPDX-License-Identifier: GPL-3.0-or-later
"""One foreground Trakt device session. No stored credentials or redirects."""

import json
import re
from gettext import gettext as _
from http.client import HTTPException, HTTPSConnection
from threading import Event
from time import monotonic


class TraktError(Exception):
    """Safe for display: never pass through a server body, header or URL."""


class _Status(TraktError):
    def __init__(self, code):
        self.code = code
        super().__init__(_('Trakt returned HTTP %d. Reconnect after checking your account.') % code)


class TraktClient:
    def __init__(self, client_id, version):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', client_id):
            raise TraktError(_('Enter your Trakt client ID, not the secret.'))
        self._client_id = client_id
        self._version = version
        self._token = None
        self._stop = Event()
        self._sent = set()

    def disconnect(self):
        self._stop.set()
        self._token = None

    def _request(self, path, payload=None):
        auth = path.startswith('/oauth/')
        headers = {'Content-Type': 'application/json', 'User-Agent': 'TicketBooth/' + self._version,
                   'trakt-api-version': '2', 'trakt-api-key': self._client_id}
        if auth:
            payload = dict(payload or {}, client_id=self._client_id)
        else:
            if not self._token:
                raise TraktError(_('Connect to Trakt first.'))
            headers['Authorization'] = 'Bearer ' + self._token
        conn = HTTPSConnection('auth.trakt.tv' if auth else 'api.trakt.tv', timeout=15)
        try:
            if self._stop.is_set():
                raise TraktError(_('Disconnected.'))
            # HTTPSConnection never follows redirects or retries a POST.
            body = json.dumps(payload).encode() if payload is not None else None
            conn.request('POST' if body else 'GET', path, body, headers)
            with conn.getresponse() as response:
                if response.status not in (200, 201):
                    raise _Status(response.status)
                limit = 4 * 1024 * 1024
                raw = response.read(limit + 1)
                if len(raw) > limit or response.length:
                    raise ValueError
                data = json.loads(raw)
                if not isinstance(data, list if body is None else dict):
                    raise ValueError
                return data, response.headers
        except (OSError, ValueError, HTTPException, RecursionError):
            raise TraktError(_('Could not read a complete response from Trakt.')) from None
        finally:
            conn.close()

    def connect(self, display_code):
        data, _headers = self._request('/oauth/device/code')
        url, user_code = data.get('verification_url'), data.get('user_code')
        code, interval, expires = data.get('device_code'), data.get('interval'), data.get('expires_in')
        if (url not in ('https://auth.trakt.tv/activate', 'https://trakt.tv/activate')
                or not isinstance(user_code, str) or not re.fullmatch('[a-zA-Z0-9-]{1,32}', user_code)
                or not isinstance(code, str) or not code
                or type(interval) is not int or type(expires) is not int
                or not 0 < interval < expires <= 3600):
            raise TraktError(_('Invalid Trakt activation response.'))
        deadline = monotonic() + expires
        display_code(url, user_code)
        while not self._stop.wait(interval) and monotonic() < deadline:
            try:
                result, _headers = self._request('/oauth/device/token', {'code': code})
            except _Status as error:
                if error.code == 429:
                    interval += 5
                elif error.code == 418:
                    raise TraktError(_('Trakt access was declined.')) from None
                elif error.code != 400:
                    raise
                continue
            token = result.get('access_token')
            if not isinstance(token, str) or not re.fullmatch('[a-zA-Z0-9._~-]+', token):
                raise TraktError(_('Invalid Trakt authorization.'))
            self._token = token
            return
        raise TraktError(_('The activation code expired. Connect again.'))

    def history(self):
        """Require a complete, consistent result before inferring absent watches."""
        seen = set()
        total = None
        page = 1
        while True:
            data, headers = self._request(f'/users/me/history?page={page}&limit=250')
            try:
                current, pages, count, size = (int(headers['X-Pagination-' + key])
                                               for key in ('Page', 'Page-Count', 'Item-Count', 'Limit'))
                if (current != page or not 0 <= count <= 250000 or size <= 0
                        or (pages != (count + size - 1) // size and (count or pages != 1))
                        or len(data) != min(size, count - len(seen))
                        or total not in (None, (pages, count, size))):
                    raise ValueError
                total = pages, count, size
                for event in data:
                    if (not isinstance(event, dict) or type(event.get('id')) is not int
                            or event['id'] in seen):
                        raise ValueError
                    seen.add(event['id'])
                    yield event
                if page >= pages:
                    if len(seen) != count:
                        raise ValueError
                    return
                page += 1
            except (TypeError, ValueError):
                raise TraktError(_('Trakt history changed or is incomplete. Refresh before syncing.')) from None

    def send(self, titles):
        """One reviewed batch only. Never infer dates or send a whole show."""
        if self._sent.intersection(titles):
            raise TraktError(_('Trakt has not reflected an earlier send. Refresh later.'))
        payload = {'movies': [], 'episodes': []}
        for title in titles:
            payload[title.kind + 's'].append({'ids': {'tmdb': title.tmdb}, 'watched_at': 'unknown'})
        try:
            self._sent.update(titles)
            result, _headers = self._request('/sync/history', payload)
            if (not isinstance(result.get('added'), dict)
                    or not isinstance(result.get('not_found'), dict)
                    or any(result['not_found'].values())
                    or any(result['added'].get(k) != len(v) for k, v in payload.items())):
                raise ValueError
        except (TraktError, ValueError):
            raise TraktError(_('Trakt may have saved some plays. Check history before syncing again. '
                               'Nothing was retried.')) from None
