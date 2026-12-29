# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

pkgdatadir = join_paths(get_option('prefix'), get_option('datadir'), meson.project_name())
providersdir = join_paths(pkgdatadir, 'src/providers')

sources = [
  '__init__.py',
  'title_source.py',
  'tmdb_client.py',
  'tmdb_watchlist.py',
  'trakt_client.py',
  'trakt_sync.py',
  'tmdb_provider.py',
  'images.py',
  'local_provider.py',
  'library_archive.py',
  'griffith.py',
  'library_compare.py',
  'library_query.py',
  'library_schema.py',
  'nextcloud.py',
  'series_progress.py',
  'library_location.py',
  'seriesguide.py',
]

install_data(sources, install_dir: providersdir)
