# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Cache and prepare TMDB artwork, keeping the library usable offline."""

import logging
import re
from io import BytesIO
from pathlib import Path

from gi.repository import GLib
from PIL import Image, ImageFilter, ImageStat

from .. import shared  # type: ignore
from .tmdb_provider import TMDBProvider


_BLANK_POSTER = f'resource://{shared.PREFIX}/blank_poster.jpg'
_BLANK_STILL = f'resource://{shared.PREFIX}/blank_still.jpg'
_IMAGE_PATH = re.compile(r'/[a-zA-Z0-9_-]+\.(?:jpe?g|png|webp)', re.I)
_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError, GLib.Error)


def _prepare(data: bytes, kind: str) -> tuple[bytes, bool]:
    """Decode before publishing; a partial or non-image response isn't a cache hit."""
    with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError('Unexpected dimensions for w500 artwork')
        image.load()
        if kind == 'poster':
            box = (max(0, image.width - 175), 0, image.width, min(175, image.height))
            with image.crop(box).convert('RGB') as corner:
                return data, sum(ImageStat.Stat(corner).median) < 3 * 128
        if kind in ('backdrop', 'still'):
            with image.convert('RGB') as rgb:
                result = (rgb.filter(ImageFilter.GaussianBlur(20))
                          if kind == 'backdrop' else rgb.resize((500, 281)))
                with result, BytesIO() as output:
                    result.save(output, 'JPEG')
                    return output.getvalue(), False
        return data, False


def _artwork(path: str | None, directory: Path, kind: str, fallback: str) -> tuple[str, bool]:
    if not path or not _IMAGE_PATH.fullmatch(path):
        return fallback, False

    target = directory / path[1:]
    candidates = [target]
    # A poster shown in search is already the correct size for the library.
    if kind == 'poster':
        candidates.append(shared.cache_dir / target.name)
    elif kind == 'preview':
        candidates.append(shared.poster_dir / target.name)

    for candidate in candidates:
        try:
            with candidate.open('rb') as stream:
                data = stream.read(8 * 1024 * 1024 + 1)
            if len(data) > 8 * 1024 * 1024:
                continue
            _, light = _prepare(data, 'poster' if kind == 'poster' else 'cached')
        except _ERRORS:
            continue
        if candidate == target or kind == 'preview':
            return f'file://{candidate}', light
        break
    else:
        try:
            data, light = _prepare(TMDBProvider.get_image(path), kind)
        except _ERRORS as error:
            logging.debug('Unable to retrieve %s: %s', kind, error)
            return fallback, False

    try:
        directory.mkdir(parents=True, exist_ok=True)
        GLib.file_set_contents(str(target), data)
        return f'file://{target}', light
    except (OSError, GLib.Error) as error:
        logging.warning('Could not save %s: %s', kind, error)
        return fallback, False


def poster(path: str | None) -> tuple[str, bool]:
    return _artwork(path, shared.poster_dir, 'poster', _BLANK_POSTER)


def preview(path: str | None) -> str:
    return _artwork(path, shared.cache_dir, 'preview', _BLANK_POSTER)[0]


def clear_previews() -> bool:
    """Remove only cached search art; never touch the saved library."""
    try:
        entries = tuple(shared.cache_dir.iterdir())
    except FileNotFoundError:
        return True
    except OSError as error:
        logging.warning('Could not read preview directory: %s', error)
        return False

    success = True
    for entry in entries:
        if _IMAGE_PATH.fullmatch('/' + entry.name):
            try:
                entry.unlink(missing_ok=True)
            except OSError as error:
                logging.warning('Could not remove preview: %s', error)
                success = False
    return success


def backdrop(path: str | None) -> str:
    return _artwork(path, shared.background_dir, 'backdrop', '')[0]


def season_poster(path: str | None, show: int, season: int) -> str:
    directory = shared.series_dir / str(int(show)) / str(int(season))
    return _artwork(path, directory, 'season', _BLANK_POSTER)[0]


def still(path: str | None, show: int, season: int) -> str:
    directory = shared.series_dir / str(int(show)) / str(int(season))
    return _artwork(path, directory, 'still', _BLANK_STILL)[0]
