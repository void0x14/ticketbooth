# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""TMDB v3 requests without desktop settings, GTK or environment access."""

import json
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class TMDBKeyError(ConnectionError):
    """The API key is missing or was rejected by TMDB."""


class TMDBNotFoundError(ConnectionError):
    """TMDB returned HTTP 404 for the requested resource."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The fixed HTTPS endpoints must not forward the user's key elsewhere.
        return None


def _fetch(url: str, limit: int, version: str, *, method='GET', body=None) -> bytes:
    """One bounded request. Don't expose query parameters or secrets in errors."""
    headers = {'User-Agent': f'TicketBooth/{version}'}
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode('utf-8')
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with build_opener(_NoRedirect).open(request, timeout=10) as response:
            if response.status != 200 and not (method == 'POST' and response.status == 201):
                raise ValueError
            data = response.read(limit + 1)
            length = response.getheader('Content-Length')
            if not data or len(data) > limit or (length and len(data) != int(length)):
                raise ValueError
            return data
    except HTTPError as error:
        error.close()
        if error.code == 401:
            raise TMDBKeyError('TMDB returned HTTP 401') from None
        if error.code == 404:
            raise TMDBNotFoundError('TMDB returned HTTP 404') from None
        raise ConnectionError(f'TMDB returned HTTP {error.code}') from None
    except (OSError, HTTPException, ValueError):
        raise ConnectionError('Could not retrieve a complete TMDB response') from None


@dataclass(frozen=True, slots=True, kw_only=True)
class TMDBClient:
    """One immutable configuration. Construction never contacts the service."""

    api_key: str = field(repr=False)
    language: str
    offline: bool
    version: str

    def request(self, endpoint: str, *, method='GET', body=None, **params) -> dict | list:
        if self.offline:
            raise ConnectionError('Offline mode is enabled')
        if not self.api_key.strip():
            raise TMDBKeyError('Missing TMDB API key')
        query = urlencode(dict(params, api_key=self.api_key))
        raw = _fetch(f'https://api.themoviedb.org/3/{endpoint}?{query}',
                     8 * 1024 * 1024, self.version, method=method, body=body)
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise ConnectionError('Invalid TMDB JSON') from None

    def _get(self, endpoint: str, **params) -> dict | list:
        data = self.request(endpoint, **params)
        if endpoint == 'configuration/languages':
            if isinstance(data, list) and data and all(
                isinstance(item, dict) and item.get('iso_639_1')
                and 'name' in item and 'english_name' in item for item in data
            ):
                return data
        elif isinstance(data, dict):
            if endpoint == 'search/multi':
                if isinstance(data.get('results'), list):
                    return data
            elif '/season/' in endpoint:
                if isinstance(data.get('episodes'), list):
                    return data
            elif type(data.get('id')) is int and data['id'] == int(endpoint.split('/')[-1]):
                return data
        raise ConnectionError('Unexpected TMDB response')

    def search(self, query: str) -> dict:
        return self._get('search/multi', query=query, include_adult='false',
                         language=self.language)

    def get_languages(self) -> list:
        return self._get('configuration/languages')

    def get_movie(self, id: int) -> dict:
        return self._get(f'movie/{int(id)}', language=self.language)

    def get_serie(self, id: int) -> dict:
        return self._get(f'tv/{int(id)}', language=self.language)

    def get_season_episodes(self, id: int, season: int) -> list:
        data = self._get(f'tv/{int(id)}/season/{int(season)}', language=self.language)
        return data['episodes']

    def get_image(self, path: str) -> bytes:
        if self.offline:
            raise ConnectionError('Offline mode is enabled')
        return _fetch(f'https://image.tmdb.org/t/p/w500{path}', 8 * 1024 * 1024,
                      self.version)
