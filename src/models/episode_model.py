# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from dataclasses import dataclass

from gi.repository import GObject

from ..providers import images
from ..providers.library_schema import episode_air_date


@dataclass(frozen=True, eq=False)
class EpisodeDraft:
    """Distinct editor rows even when all visible fields are identical."""

    title: str
    number: int
    runtime: int
    overview: str
    still_path: str
    watched: bool
    id: str = ''  # Original local episode, never deduced from the new metadata.


class EpisodeModel(GObject.GObject):
    """
    This class represents an episode object stored in the db.

    Properties:
        id (str): episode id
        air_date (date | None): scheduled or past broadcast date, independent of watch state
        number (int): episode number in its season
        overview (str): episode overview
        runtime (int): episode runtime in minutes
        season_number (int): season the episode belongs to
        show_id (int): id of the show the episode belongs to
        still_path (str): uri of the episode still
        title (str): episode title
        watched (bool): whether the episode has been watched or not

    Methods:
        None

    Signals:
        None
    """

    __gtype_name__ = 'EpisodeModel'

    id = GObject.Property(type=str, default='')
    number = GObject.Property(type=int, default=0)
    overview = GObject.Property(type=str, default='')
    runtime = GObject.Property(type=int, default=0)
    season_number = GObject.Property(type=int, default=0)
    show_id = GObject.Property(type=str, default='')
    still_path = GObject.Property(type=str, default='')
    title = GObject.Property(type=str, default='')
    watched = GObject.Property(type=bool, default=False)

    def __init__(self, d=None, t=None):
        super().__init__()

        if d is not None:
            self.air_date = episode_air_date(d.get('air_date'))
            self.id = d['id']
            self.number = d['episode_number']
            self.overview = re.sub(r'\s{2}', ' ', d['overview'])
            self.runtime = d['runtime'] if d['runtime'] else 0
            self.season_number = d['season_number']
            self.show_id = d['show_id']
            self.still_path = images.still(d['still_path'], self.show_id, self.season_number)
            self.title = d['name']
            self.watched = False
        else:
            # Manual drafts still use the original nine fields.
            self.air_date = episode_air_date(t[9]) if len(t) > 9 else None
            self.id = t[0]  # type: ignore
            self.number = t[1]  # type: ignore
            self.overview = t[2]  # type: ignore
            self.runtime = t[3]  # type: ignore
            self.season_number = t[4]  # type: ignore
            self.show_id = t[5]  # type: ignore
            self.still_path = t[6]  # type: ignore
            self.title = t[7]  # type: ignore
            self.watched = t[8]  # type: ignore
