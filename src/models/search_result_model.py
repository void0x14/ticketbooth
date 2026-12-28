# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re

from gi.repository import GObject

from ..providers.title_source import TitleSource


class SearchResultModel(GObject.GObject):
    """
    This class represents the object returned from the TMDB search endpoint.

    Properties:
        title (str): content's title
        year (str): content's release year
        description (str): content's description
        poster_path (str): API endpoint for the content poster
        source (TitleSource): the provider, title kind and external ID

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'SearchResultModel'

    title = GObject.Property(type=str, default='')
    year = GObject.Property(type=str, default='')
    description = GObject.Property(type=str, default='')
    poster_path = GObject.Property(type=str, default='')
    source = GObject.Property(type=object)

    def __init__(self, source: TitleSource, d: dict):
        super().__init__()

        self.source = source
        self.poster_path = d.get('poster_path') or ''
        self.description = re.sub(r'\s{2}', ' ', d.get('overview') or '')
        movie = source.kind == 'movie'
        self.title = d.get('title' if movie else 'name') or ''
        self.year = (d.get('release_date' if movie else 'first_air_date') or '')[:4]
