# Moving a Ticket Booth library

Use **Export** in the main menu, choose a ZIP file outside the active library,
then use **Import** on the receiving device. Transfer the closed ZIP through
your own storage, not the live SQLite database. The ZIP contains notes and
watch history in clear text. Ticket Booth does not send it to a service.

## Without a display

The installed launcher uses the same transfer code as the app, without
initializing GTK, settings, TMDB or the desktop session.
Close the app before a command-line import so it reloads the new state.

    ticketbooth --export-library /path/to/library.zip
    ticketbooth --import-library /path/to/library.zip

For Flatpak, use the file picker or a path already accessible to the sandbox.
For example, with the development build and a private backup in its own data
folder (outside the live library):

    flatpak run io.github.void0x14.Ticketbooth.Devel --export-library "$HOME/.var/app/io.github.void0x14.Ticketbooth.Devel/data/library.zip"

The regular and development builds use their own app IDs below XDG_DATA_HOME.
An import initializes an empty destination if necessary. If a pre-migration
database exists, open the app once to migrate it. A successful command exits
with status 0. Failures print the cause to standard error and return nonzero.

## Read the watchlist without opening it

    ticketbooth --list-library
    ticketbooth --search-library "izmir"
    ticketbooth --inspect-library series M-1

These commands read an existing library without writing to it or connecting
to any service. List and search print a UTF-8 JSON array, sorted by title.
Search matches part of a title or original title, ignoring case and accents.
Inspect prints one JSON object with the title's notes and, for a series, its
seasons and each episode's watch state. Use the kind and ID from a list or
search result to identify a title; a movie and series can share the same ID.

Inspect also returns `source`: for example,
`{"provider":"tmdb","kind":"series","external_id":"42"}`. This is separate
from the local `id`. Existing databases and both archive versions store a
TMDB title as a non-manual record with a positive decimal ID in its movie or
series table. Manual entries, `M-` IDs and unrecognized IDs have a null
source and are not sent to TMDB for refresh. No migration or matching by
title is needed.

    ticketbooth --list-library | jq -r '.[] | select(.watched | not) | .title'

No matches give an empty array. A missing library or title reports an error
on standard error and exits nonzero. The JSON does not include artwork
paths, logs, or credentials. Inspect can include private notes.

## Merge and archive format

- Import merges titles rather than mirroring deletions. For matching titles,
  the archive wins, including notes, watch state, seasons and episodes. Back
  up the receiving library first if it has edits you need to keep.
- A manual movie or series has a local number such as `M-1` and a separate
  transfer identity. A renamed title updates its previous import, even if
  its number changed. Different identities stay separate, even for identical
  titles. On a number collision the importer allocates a free local number
  and links seasons and episodes to the destination series.
- Version 2 stores UTF-8 JSON in data.json and one copy of each available
  local picture under images/ followed by its SHA-256 digest. No source
  image paths, API credentials, app preferences or logs are required.
- The importer also accepts the earlier unversioned format. Missing pictures
  omitted by that exporter use placeholders. A damaged version 2 picture
  aborts the database merge; an incomplete export does not replace a backup.

### Compatibility of manual titles

Opening the desktop library or successfully importing a ZIP initializes
the `manual_ids` table once. Each `M-` or manually flagged movie and series
gets a random 128-bit ID. Edits preserve it; removing it and adding it again gives
it a new ID. The original tables and their local keys do not change.
Export and query commands stay read-only. Exporting a database that has
not been upgraded yet produces a version 2 archive without these IDs.

In version 2 the optional top-level `manual_ids` object contains `movies`
and `series` maps from local numbers to unique 32-character lowercase hex
IDs. If present, both maps must be complete. Older readers ignore this
field and drop it on re-export. Do not open the upgraded database with an
older build: replacing a title there can reset its identity. Without
archive identities, number collisions still use
the old title, original title and release date match. Renames may duplicate
entries on that path. Two libraries upgraded separately do not acquire
shared IDs for previously copied titles.

A legacy manual title with a numeric ID is assigned a free `M-` number
when its number is already taken by a TMDB title. If the receiving library
instead has a manual title occupying an incoming TMDB number, the import
stops without changing the library. TMDB numbers cannot be reassigned.

This is an explicit snapshot transfer, not automatic two-way synchronization.
