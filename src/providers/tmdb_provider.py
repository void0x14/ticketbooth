# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The small subset of the TMDB v3 API used by Ticket Booth."""

import json
import os
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .. import shared  # type: ignore


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The fixed HTTPS endpoints must not forward the user's key elsewhere.
        return None


def _fetch(url: str, limit: int) -> bytes:
    """Make one bounded GET. Errors must not include query text or API keys."""
    request = Request(url, headers={'User-Agent': f'TicketBooth/{shared.VERSION}'})
    try:
        with build_opener(_NoRedirect).open(request, timeout=10) as response:
            if response.status != 200:
                raise ValueError
            data = response.read(limit + 1)
            length = response.getheader('Content-Length')
            if not data or len(data) > limit or (length and len(data) != int(length)):
                raise ValueError
            return data
    except HTTPError as error:
        error.close()
        raise ConnectionError(f'TMDB returned HTTP {error.code}') from None
    except (OSError, HTTPException, ValueError):
        raise ConnectionError('Could not retrieve a complete TMDB response') from None


class TMDBProvider:
    _key = (shared.schema.get_string('own-tmdb-key')
            if shared.schema.get_boolean('use-own-tmdb-key')
            else os.environ.get('TMDB_KEY', ''))

    @classmethod
    def _get(cls, endpoint: str, *, key: str | None = None, **params) -> dict | list:
        if endpoint != 'configuration/languages' and shared.schema.get_boolean('offline-mode'):
            raise ConnectionError('Offline mode is enabled')
        key = cls._key if key is None else key
        if not key:
            raise ConnectionError('Missing TMDB API key')
        query = urlencode(dict(params, api_key=key))
        raw = _fetch(f'https://api.themoviedb.org/3/{endpoint}?{query}', 8 * 1024 * 1024)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise ConnectionError('Invalid TMDB JSON') from None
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
            elif data.get('id') == int(endpoint.split('/')[-1]):
                return data
        raise ConnectionError('Unexpected TMDB response')

    @classmethod
    def search(cls, query: str, lang: str | None = None) -> dict:
        return cls._get('search/multi', query=query, include_adult='false',
                        language=lang or shared.schema.get_string('tmdb-lang'))

    @classmethod
    def get_languages(cls) -> list:
        return cls._get('configuration/languages')

    @classmethod
    def get_movie(cls, id: int, lang: str | None = None) -> dict:
        return cls._get(f'movie/{int(id)}', language=lang or shared.schema.get_string('tmdb-lang'))

    @classmethod
    def get_serie(cls, id: int, lang: str | None = None) -> dict:
        return cls._get(f'tv/{int(id)}', language=lang or shared.schema.get_string('tmdb-lang'))

    @classmethod
    def get_season_episodes(cls, id: int, season: int, lang: str | None = None) -> list:
        data = cls._get(f'tv/{int(id)}/season/{int(season)}',
                        language=lang or shared.schema.get_string('tmdb-lang'))
        return data['episodes']

    @staticmethod
    def get_image(path: str) -> bytes:
        if shared.schema.get_boolean('offline-mode'):
            raise ConnectionError('Offline mode is enabled')
        return _fetch(f'https://image.tmdb.org/t/p/w500{path}', 8 * 1024 * 1024)

    @classmethod
    def check_key(cls, key: str) -> None:
        """Validate a candidate without changing credentials for active jobs."""
        cls._get('configuration/languages', key=key)

    @classmethod
    def set_key(cls, key: str) -> None:
        cls._key = key

    @classmethod
    def get_key(cls) -> str:
        return cls._key

    @staticmethod
    def get_builtin_key() -> str:
        return os.environ.get('TMDB_KEY', '')
