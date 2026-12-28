# Moving a Ticket Booth library

Use **Export** in the main menu, choose a ZIP file outside the active library,
then use **Import** on the receiving device. Transfer the closed ZIP through
your own storage, not the live SQLite database. The ZIP contains notes and
watch history in clear text. Ticket Booth does not send it to a service.

## Without a display

The installed launcher has two commands. Both use the same transfer code as
the app, without initializing GTK, settings, TMDB or the desktop session.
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

## Merge and archive format

- Import merges titles rather than mirroring deletions. For matching titles,
  the archive wins, including notes, watch state, seasons and episodes. Back
  up the receiving library first if it has edits you need to keep.
- Different manual titles can have the same local number. On collision,
  Ticket Booth matches by title, original title and release date or assigns
  a new number, then links seasons and episodes to the destination series.
- Version 2 stores UTF-8 JSON in data.json and one copy of each available
  local picture under images/ followed by its SHA-256 digest. No source
  image paths, API credentials, app preferences or logs are required.
- The importer also accepts the earlier unversioned format. Missing pictures
  omitted by that exporter use placeholders. A damaged version 2 picture
  aborts the database merge; an incomplete export does not replace a backup.

This is an explicit snapshot transfer, not automatic two-way synchronization.
