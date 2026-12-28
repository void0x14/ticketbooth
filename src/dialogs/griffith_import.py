# SPDX-License-Identifier: GPL-3.0-or-later
"""Griffith file picker, non-destructive preview and import report."""

import logging
from gettext import gettext as _
from gettext import pgettext as C_
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .. import shared
from ..background_queue import ActivityType, BackgroundActivity, BackgroundQueue
from ..providers import griffith
from ..providers.local_provider import LocalProvider


def _message(window, title, body):
    dialog = Adw.AlertDialog.new(title, body)
    dialog.add_response('ok', C_('alert dialog action', '_OK'))
    dialog.set_close_response('ok')
    dialog.present(window)


def _run(window, title, work, done, error, release):
    """Keep file parsing and database work off GTK's main thread."""
    value = None

    def run(activity):
        nonlocal value
        try:
            value = work()
            return True
        except Exception as exc:
            # Do not log paths, movie titles, or content from a private backup.
            logging.warning('Griffith import: %s', type(exc).__name__)
            return False

    def complete(source, result, cancellable, activity):
        success = activity.activity_finish(result, activity)
        # The activity history must not retain an entire collection.
        activity.task_function = None
        if not success:
            activity.error()
        activity.end()
        if not window.get_visible():
            release()
        elif success:
            done(value)
        else:
            release()
            _message(window, _('Import failed'), error)

    BackgroundQueue.add(BackgroundActivity(ActivityType.ADD, title, run), on_done=complete)


def _confirm(window, preview, release):
    count = len(preview.movies)
    if not count:
        release()
        _message(window, _('No New Movies'),
                 _('Already imported from Griffith: {count}').format(count=preview.skipped))
        return

    def report(added):
        release()
        if added:
            LocalProvider.get_language_by_code.cache_clear()
            window.activate_action('win.refresh', None)
        _message(window, _('Import Completed'),
                 _('Movies added: {added}\nAlready imported: {skipped}').format(
                     added=added, skipped=count + preview.skipped - added))

    def respond(dialog, response):
        if response == 'import' and window.get_visible():
            _run(window, _('Importing Griffith movies'),
                 lambda: griffith.add(preview, shared.db, shared.PREFIX), report,
                 _('Could not save the movies. No changes were made.'), release)
        else:
            release()

    sample = '\n'.join('• ' + ' '.join(movie.title.split())[:60] for movie in preview.movies[:3])
    body = _('New movies: {count}\nAlready imported: {skipped}').format(
        count=count, skipped=preview.skipped)
    body += '\n\n' + sample + '\n\n' + _(
        'Movies will be added as manual entries without artwork. Existing entries will not change.')
    dialog = Adw.AlertDialog.new(_('Import from Griffith?'), body)
    dialog.set_body_use_markup(False)
    dialog.add_response('cancel', C_('alert dialog action', '_Cancel'))
    dialog.add_response('import', C_('alert dialog action', '_Import'))
    dialog.set_response_appearance('import', Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response('cancel')
    dialog.connect('response', respond)
    dialog.present(window)


def choose_griffith_file(window, release):
    error = _('Choose a full Griffith export (UTF-8 CSV or XML) or a Griffith SQLite backup (ZIP). '
              'Check the file for missing or invalid movie data. No changes were made.')

    def selected(dialog, result):
        try:
            path = dialog.open_finish(result).get_path()
        except GLib.Error as exc:
            release()
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                _message(window, _('Import failed'), error)
            return
        if not path or not window.get_visible():
            release()
            if not path:
                _message(window, _('Import failed'), error)
            return
        _run(window, _('Reading Griffith movies'),
             lambda: griffith.preview(Path(path), shared.db),
             lambda preview: _confirm(window, preview, release), error, release)

    picker = Gtk.FileDialog.new()
    picker.set_title(_('Import from Griffith'))
    filters = Gio.ListStore.new(Gtk.FileFilter)
    supported = Gtk.FileFilter()
    supported.set_name(_('Griffith exports and backups (CSV, XML, ZIP)'))
    for suffix in ('csv', 'xml', 'zip'):
        supported.add_suffix(suffix)
    filters.append(supported)
    picker.set_filters(filters)
    picker.open(window, None, selected)
