# SPDX-License-Identifier: GPL-3.0-or-later
"""Title identity at the boundary between providers and the existing library."""

import re
from dataclasses import dataclass


# Same decimal width as library_archive, excluding 0 (not a TMDB title).
_TMDB_ID = re.compile('[1-9][0-9]{0,17}')


@dataclass(frozen=True, slots=True)
class TitleSource:
    """An external title, not a database key. Provider IDs are opaque strings."""

    provider: str
    kind: str
    external_id: str

    def __post_init__(self):
        if (self.kind not in ('movie', 'series')
                or not isinstance(self.provider, str) or not self.provider
                or not isinstance(self.external_id, str) or not self.external_id):
            raise ValueError('Invalid title source')
        if self.provider == 'tmdb' and not _TMDB_ID.fullmatch(self.external_id):
            raise ValueError('Invalid TMDB title ID')

    @property
    def tmdb_id(self) -> int:
        if self.provider != 'tmdb':
            raise ValueError('Not a TMDB source')
        return int(self.external_id)

    @property
    def library_id(self) -> str:
        # Only TMDB is representable without a new SQLite and archive format.
        if self.provider != 'tmdb':
            raise ValueError('Unsupported library source')
        return self.external_id


def from_library(kind: str, identifier: str, manual: bool) -> TitleSource | None:
    """Legacy SQLite and v1/v2 archives store TMDB numbers in per-kind tables."""
    if manual or not isinstance(identifier, str) or not _TMDB_ID.fullmatch(identifier):
        return None
    return TitleSource('tmdb', kind, identifier)


def from_tmdb_result(result: dict) -> TitleSource | None:
    """Ignore people, missing IDs and JSON booleans (a subtype of int)."""
    if not isinstance(result, dict):
        return None
    media, identifier = result.get('media_type'), result.get('id')
    if media not in ('movie', 'tv') or type(identifier) is not int or not 0 < identifier < 10**18:
        return None
    return TitleSource('tmdb', 'movie' if media == 'movie' else 'series', str(identifier))
