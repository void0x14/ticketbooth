# Copyright (C) 2023 Alessandro Iepure
# Maintenance & Enhancements Copyright (C) 2026 void0x14
#
# SPDX-License-Identifier: GPL-3.0-or-later

pkgdatadir = join_paths(get_option('prefix'), get_option('datadir'), meson.project_name())
moduledir = join_paths(pkgdatadir, 'src')

# Compile resources
blueprint_sources = files(
    'ui/gtk/help-overlay.blp',
    'ui/window.blp',
    'ui/about_dialog.blp',
    'ui/preferences.blp',

    'ui/views/main_view.blp',
    'ui/views/first_run_view.blp',
    'ui/views/db_update_view.blp',
    'ui/views/content_view.blp',

    'ui/dialogs/add_manual.blp',
    'ui/dialogs/add_tmdb.blp',
    'ui/dialogs/edit_season.blp',
    'ui/dialogs/message_dialogs.blp',

    'ui/pages/edit_episode_page.blp',
    'ui/pages/details_page.blp',

    'ui/widgets/theme_switcher.blp',
    'ui/widgets/poster_button.blp',
    'ui/widgets/search_result_row.blp',
    'ui/widgets/episode_row.blp',
    'ui/widgets/image_selector.blp',
    'ui/widgets/season_expander.blp',
    'ui/widgets/background_indicator.blp',
    'ui/widgets/background_activity_row.blp',
)

blueprints = custom_target('blueprints',
  input: blueprint_sources,
  # A directory timestamp can change during Meson reconfiguration, masking
  # edits to existing Blueprint sources. Track the compiler invocation instead.
  output: 'blueprints.stamp',
  capture: true,
  command: [find_program('blueprint-compiler'), 'batch-compile', '@OUTDIR@', '@CURRENT_SOURCE_DIR@', '@INPUT@']
)

# The stamp can be empty on two successive runs. Rebuild the bundle on the
# same pass as the .blp edit, not a later pass that notices new .ui files.
custom_target('ticketbooth_gresource',
  input: configure_file(
    input: 'ticketbooth.gresource.xml.in',
    output: 'ticketbooth.gresource.xml',
    configuration: conf
  ),
  output: 'ticketbooth.gresource',
  depend_files: blueprint_sources,
  depends: blueprints,
  depfile: 'ticketbooth.gresource.d',
  command: [
    find_program('glib-compile-resources', native: true), '@INPUT@',
    '--sourcedir', '@OUTDIR@', '--sourcedir', '@CURRENT_SOURCE_DIR@',
    '--target', '@OUTPUT@', '--dependency-file', '@DEPFILE@',
  ],
  install: true,
  install_dir: pkgdatadir,
)

configure_file(
  input: 'ticketbooth.in',
  output: 'ticketbooth',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir')
)

subdir('widgets')
subdir('dialogs')
subdir('providers')
subdir('models')
subdir('views')
subdir('pages')
subdir('app_logging')

# Install sources
ticketbooth_sources = [
  '__init__.py',
  'main.py',
  'window.py',
  configure_file(
    input: 'shared.py.in',
    output: 'shared.py',
    configuration: conf
  ),
  'preferences.py',
  'search_links.py',
  'background_queue.py',
]

install_data(ticketbooth_sources, install_dir: moduledir)
