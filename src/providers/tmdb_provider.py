# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Desktop adapter: take a fresh snapshot of saved preferences per request."""

import os

from .. import shared  # type: ignore
from .tmdb_client import TMDBClient


class TMDBProvider:
    @staticmethod
    def get_key() -> str:
        if shared.schema.get_boolean('use-own-tmdb-key'):
            return shared.schema.get_string('own-tmdb-key')
        return os.environ.get('TMDB_KEY', '')

    @classmethod
    def _client(cls, lang: str | None = None) -> TMDBClient:
        return TMDBClient(
            api_key=cls.get_key(),
            language=lang or shared.schema.get_string('tmdb-lang'),
            offline=shared.schema.get_boolean('offline-mode'),
            version=shared.VERSION,
        )

    @classmethod
    def search(cls, query: str, lang: str | None = None) -> dict:
        return cls._client(lang).search(query)

    @classmethod
    def get_movie(cls, id: int, lang: str | None = None) -> dict:
        return cls._client(lang).get_movie(id)

    @classmethod
    def get_serie(cls, id: int, lang: str | None = None) -> dict:
        return cls._client(lang).get_serie(id)

    @classmethod
    def get_season_episodes(cls, id: int, season: int, lang: str | None = None) -> list:
        return cls._client(lang).get_season_episodes(id, season)

    @classmethod
    def get_image(cls, path: str) -> bytes:
        return cls._client().get_image(path)

    @staticmethod
    def _setup_languages(key: str) -> list:
        # First-run download and key validation work before going online.
        # Only this endpoint is used for these explicit setup actions.
        return TMDBClient(api_key=key, language='', offline=False,
                          version=shared.VERSION).get_languages()

    @classmethod
    def get_languages(cls) -> list:
        return cls._setup_languages(cls.get_key())

    @classmethod
    def check_key(cls, key: str) -> None:
        """Validate a candidate without changing credentials for active jobs."""
        cls._setup_languages(key)
