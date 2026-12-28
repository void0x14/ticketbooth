# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re

from gi.repository import GObject


class SearchResultModel(GObject.GObject):
    """
    This class represents the object returned from the TMDB search endpoint.

    Properties:
        title (str): content's title
        year (str): content's release year
        description (str): content's description
        poster_path (str): API endpoint for the content poster
        tmdb_id (int): content's unique id in the API
        media_type (str): content's media type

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
    tmdb_id = GObject.Property(type=int, default=0)
    media_type = GObject.Property(type=str, default='')

    def __init__(self, d=None):
        super().__init__()

        if d is not None:
            self.tmdb_id = d['id']
            self.poster_path = d.get('poster_path') or ''
            self.description = re.sub(r'\s{2}', ' ', d.get('overview') or '')
            self.media_type = d['media_type']
            movie = self.media_type == 'movie'
            self.title = d.get('title' if movie else 'name') or ''
            self.year = (d.get('release_date' if movie else 'first_air_date') or '')[:4]
