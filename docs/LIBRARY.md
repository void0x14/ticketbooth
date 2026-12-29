# Moving a Ticket Booth library

Use **Export** in the main menu, choose a ZIP file outside the active library,
then use **Import** on the receiving device. Transfer the closed ZIP through
your own storage, not the live SQLite database. The ZIP contains notes and
watch history in clear text. Import and Export do not contact a service.

## Sync with Nextcloud

1. In Nextcloud Files, copy the **WebDAV** address of an existing private
   folder, e.g. `https://cloud.example/remote.php/dav/files/alex/`. Create
   an app password in your Nextcloud security settings.
2. In Ticket Booth, turn off offline mode and choose **Menu → Sync with
   Nextcloud**. Paste the HTTPS address and enter your username and app
   password separately. Use a server you trust: the ZIP is protected by
   HTTPS in transit, **not encrypted inside Nextcloud**.
3. **Preview Changes** reads the folder's `TicketBooth.zip`. Review what
   each side will receive. Close the dialog to cancel, or confirm to create
   the ZIP, apply changes, upload, or record a matching shared version.
4. Repeat on another device using the same folder. Run sync again on the
   first device to pick up changes made elsewhere. Nothing runs on a timer.

The **whole library** is included when creating the file. Titles missing
from either device are copied back with available artwork; removal is not
propagated. For shared titles, sync merges notes, movie watch status and
TMDB episode progress using the [comparison rules](#compare-edits-before-importing).
Artwork changes, metadata, settings, manual episode edits and changes to
the episode list of an existing series are not merged. Episode air dates
are included with new series and existing dates are preserved in the server
archive. If the same field
has incompatible edits or no shared history, neither side wins. Compare
both libraries, reconcile the differing values, then preview again.

Ticket Booth keeps a private copy of the last shared manifest (including
notes, without images) under `nextcloud/` in its default app data folder,
separately for each selected library, account and address. For an older
selected library, the next sync can read that library's previous manifest
and save a new common version privately without deleting the old file.
The password and URL are not saved. The live SQLite
file is never sent. Only current version 2 exports with stable identities
are supported. The [comparison limits](#compare-edits-before-importing)
apply, plus 1 GiB per ZIP and total restored artwork, and 32 MiB per image.
Temporary staging requires extra disk space.

Use a direct [Nextcloud WebDAV](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/basic.html)
endpoint. Redirects and generic WebDAV servers are not supported. The client
requires Nextcloud's `nextcloud-checksum-update` DAV capability and matching
strong `ETag` and `OC-ETag` headers on existing files. It rechecks the folder
and version before sending a [conditional PUT](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1)
(`If-Match` for updates, `If-None-Match: *` for creation). Do not use a proxy
that strips these conditions. A server write and a local transaction cannot
be one atomic operation: if a connection breaks, the server may already
have accepted the file. Preview again rather than forcing a replacement.

## Sync your TMDB watchlist

Choose **Main Menu → Sync TMDB Watchlist** while online. You need a working
TMDB API key in Ticket Booth and a TMDB account. Sign in on the TMDB website
in your browser, not in Ticket Booth. Return and choose **I Approved Access**
to compare the lists. The displayed account is the one that approved access.

* **Add to Ticket Booth** shows watchlist titles missing from your library.
  Movies and series are matched separately by TMDB ID, not by name.
* **Add to TMDB** shows unwatched TMDB titles missing from the account.
  Only the selected movie or TV IDs and their type are sent for addition.
  Manual entries, notes and episode progress are never uploaded.

Choose a direction and check the additions you want. Nothing is selected by
default. **Select All** includes every page in that direction. Switching
directions clears the selection. Choose the button showing the destination
and count to apply; **Compare Again** lets you review the other direction.

Sync only adds titles. It never removes them, updates existing entries or
copies watch history. Removing a title on one side may offer it again in the
next comparison. Before each addition to TMDB, Ticket Booth checks that the
approved local entry is still present and unwatched. Changed or removed entries
are skipped and listed in the result. Stopping leaves confirmed additions in
place. If a request fails, compare again before retrying: TMDB may have
accepted a change even when its response didn't arrive.

The connection is kept in memory for this dialog only. Closing the dialog
requests sign-out from TMDB. If interrupted, revoke access in TMDB's settings.

## Choose a library folder

In **Preferences → Library Folder**, select an empty, private local folder to
create a separate library, or reopen a folder created here by the same build
type. Restart Ticket Booth to switch. **Use Default Folder** switches back
without deleting the other library. To copy existing titles, export from the
old library, restart with the new folder and import the ZIP. No automatic
move or merge takes place. Close the desktop before using commands: the
launcher reads the saved selection on each invocation.

The selected folder holds `data.db` (including notes, watch history and local
artwork paths) and the `poster`, `background` and `series` directories. Keep
it private and dedicated to this library. API keys, preferences, logs and
preview cache stay on this device. Only the folder path and library identity
are saved in `$XDG_CONFIG_HOME/<app-id>/library.json`. Flatpak uses the folder
picker, not a blanket filesystem grant. If access expires, reconnect the
folder or return to the default and select it again.

**Do not sync an open database.** For Syncthing or Nextcloud, prefer closed
ZIPs. If transferring a whole library, quit on both devices, finish syncing
all files and folders, then pause sync before opening on one device only.
The local writer lock cannot coordinate separate devices. Keep conflict
copies outside the live folder until you have compared backups. A missing
library, different database identity or extra file in the library root
blocks opening instead of silently creating a replacement.

## Import from SeriesGuide

Export **Movies** and **Shows** in SeriesGuide. In Ticket Booth choose
**Import from SeriesGuide…** from the main menu, select one JSON file and
confirm. Repeat for the other file. The regular **Import** action is still
for Ticket Booth ZIPs. With the app closed, the same importer works without
a display:

    ticketbooth --import-seriesguide /path/to/seriesguide-movies.json
    ticketbooth --import-seriesguide /path/to/seriesguide-shows.json

Both paths import into the active library, not necessarily the default folder.
A folder choice takes effect in the desktop app after restart. Both paths
report how many movies, shows and episodes were added, watch
marks and notes merged, and titles skipped. Back up first. Each file is a
separate transaction. Only local regular JSON files up to 32 MiB are accepted.
Conflicting identities, duplicate records or malformed input cancel that file,
not a previous import.

- All movies in the export enter the library. Collection and watchlist
  membership are not separate lists in Ticket Booth. Only a watched flag
  counts as watched; a skipped episode is not watched.
- Matching TMDB IDs add progress without unwatching anything. Local metadata
  and nonempty notes win. Shows can gain new seasons and episodes. A movie
  and a show with the same numeric ID remain separate.
- Use full [SeriesGuide exports](https://github.com/UweTrottmann/SeriesGuide/blob/dev/docs/backup-json-schema.md),
  not Lists or minimal import templates. Ticket Booth does not guess by title
  or convert TVDB or IMDb numbers to TMDB IDs. A legacy title, including a
  show with unmapped children, is skipped as a unit rather than importing
  incomplete watch progress.
- The importer makes no network requests. New titles use placeholder artwork
  until you refresh their metadata. Ratings, play counts, custom lists and
  notification settings are not transferred.

## Import movies from Griffith

In Griffith, choose **File → Export → CSV** or **XML** (the full list
plug-ins), or **File → Create backup** for a SQLite ZIP. In Ticket Booth
choose **Import from Griffith…** instead of **Import**. Check the number
of new and previously imported films and the sample titles before confirming.
No network connection or TMDB key is needed.

- Title (original title if blank), original title, year, runtime in minutes,
  genres, plot, notes and seen status become editable manual movie entries.
  An unknown year stays blank. No day or month is invented.
- Repeating an import, even in another format, skips films with the same
  Griffith number, original title (or title if missing) and year. Existing
  edits are kept. Changing those identifiers in Griffith can create another
  entry. Unrelated Ticket Booth and TMDB titles are not matched by name.
- This is not a complete Griffith restore. Artwork, ratings, cast, loans,
  other disc/catalogue fields and settings are not imported. Keep the original
  backup. Do not share it: it can include private preferences.
- Supported: UTF-8 CSV with headers, UTF-8 XML (`root/movie`) and a Griffith
  backup ZIP with `griffith.cfg` and a single root-level SQLite `.db` (up to
  512 MiB). Custom templates and older `.gri` databases are not supported.
  The importer accepts up to 100,000 movies and 32 MiB of CSV/XML or
  33,554,432 characters of mapped database fields. Invalid input aborts the
  import; a failed write rolls back all additions.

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

## Compare edits before importing

Keep a copy of the last ZIP shared by both devices. Export each device
again, then compare all three files in this order:

    ticketbooth --compare-library base.zip local.zip incoming.zip

This reads the ZIP manifests only. It never opens a live library, extracts
pictures, rewrites a ZIP or applies changes. It cannot verify that you picked
the right common base. **Import still replaces matching titles**. To keep
independent edits, use [Apply compatible edits](#apply-compatible-edits) instead.

For example, if you edited a note here and marked the movie watched on the
other device, the movie's `fields` will be
`{"notes":"local","watched":"incoming"}`. If you wrote different notes,
`notes` will instead be `"conflict"`: neither version is chosen. Identical
edits on both sides give `"both"`. Unchanged fields and titles are omitted.

The JSON report contains:

- `compared`: number of titles matched across all three archives by kind
  and either `manual_uid` or `tmdb_id`. The `ids` map gives each archive's
  local number, which can differ across devices.
- `episodes_compared`: number of matching TMDB episodes. An episode must
  have the same positive TMDB episode, season and series IDs in all three
  snapshots. Season and episode numbers alone are never identities.
- `changes`: decisions for movie and series notes, movie watch state and
  matching TMDB episode watch state. An episode entry has `kind: "episode"`,
  `tmdb_id`, `season_tmdb_id` and `series_tmdb_id`. No note text is printed.
  Null and empty notes are distinct. The series watch flag itself, artwork
  and other metadata are not compared.
- `conflicts`: number of fields where both sides changed the base differently.
- `unresolved`: records without a portable identity (`unknown_identity`,
  once per archive) or absent from at least one archive (`missing_record`).
  A missing record is **not** a deletion. Older manual records are never
  matched by name or local number. Manual episodes, even those belonging
  to a series with a portable ID, cannot be matched. Episodes with unknown
  progress, missing or inconsistent parent IDs or a changed parent are skipped.
  Duplicate IDs and ambiguous season numbers invalidate the comparison.

Status 0 means the report was produced, even if it contains conflicts or
unresolved records. This is not a check that an entire archive can be
imported. A missing or unreadable manifest returns a nonzero status. The
comparison reads up to 16 MiB of manifest data, 10,000 titles and 50,000
seasons and episodes combined per ZIP. Exceeding a limit fails instead
of returning a partial report.
These limits do not apply to normal import or export.

## Apply compatible edits

Close Ticket Booth on the receiving device and back up its library. Use the
**last export both devices shared** as the first argument and the other
device's new export as the second. The command cannot verify their history;
using the wrong base can overwrite changes.

    ticketbooth --apply-library-edits base.zip incoming.zip

No third export or saved comparison report is needed. Ticket Booth reads
both manifests first, then compares them with the current receiving library
and applies edits in one SQLite transaction. It checks again even if you
previewed the edits earlier. Neither ZIP is changed.

For each movie or series note, movie watch flag and matched TMDB episode
watch flag, the incoming value is written only when the local value still
matches the base. Local-only and identical edits stay as they are.
For example, a local note and a remote
movie watch change both survive. Repeating the same operation immediately
applies zero fields.

If the two devices watched different episodes, both edits survive. When
an episode is updated, completion is recalculated from **all** episodes on
the receiving device. An extra unwatched episode keeps the series open.
Completion clears the local new and upcoming release flags, as in the
desktop app. Partial progress leaves them alone. Notification preferences
are never copied or changed.

- **Status 0:** the JSON comparison report adds `applied`, the number of
  incoming fields applied (not derived series updates). Check `unresolved`:
  missing records and unknown identities are skipped, never added or
  deleted. No artwork, episode metadata or incoming series total is copied.
- **Status 3:** at least one field conflicts. The report identifies all such
  fields without printing notes. **Nothing is written**, including otherwise
  compatible fields; `applied` is zero. Reconcile the conflicting values on
  the devices before trying again.
- **Status 1:** a read or write failed. The receiving library must already
  exist. The comparison limits above apply to each ZIP; the receiving
  library has the same record limits and a 16 MiB limit on notes before
  and after the operation. Exceeding a limit cancels the transaction.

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

### Episode air dates

Expand a season to see when each episode aired or is due. **Today** refers
to the local calendar date, not a confirmed broadcast time or streaming
availability. The date does not change watch progress. Older libraries,
manual episodes and episodes without a valid date show **Air date unknown**.
Refresh an existing TMDB series to fetch dates with its season details.

Version 2 ZIPs may carry an optional top-level `episode_air_dates` map of
TMDB episode IDs to `YYYY-MM-DD` dates. Older readers ignore this map and
drop it on re-export. Episode rows themselves are unchanged.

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

Manual series also get a separate `manual_episode_ids` table on upgrade.
Editing a draft keeps its identity and current watch state, even if its
title, episode number or local database key changes. Delete and add again
to create a distinct episode. Version 2 ZIPs may include a top-level
`manual_episode_ids` object mapping each manual series UID to its complete
map of local episode IDs to unique 32-character lowercase hex UIDs. Older
readers ignore it and drop it on re-export. Restoring without this map
creates fresh episode identities, never guessed from episode numbers.
Compare and apply still skip manual episodes.

A legacy manual title with a numeric ID is assigned a free `M-` number
when its number is already taken by a TMDB title. If the receiving library
instead has a manual title occupying an incoming TMDB number, the import
stops without changing the library. TMDB numbers cannot be reassigned.

This is an explicit snapshot transfer, not automatic two-way synchronization.

## Sync watch history with Trakt

Open **Preferences → Trakt → Sync Watch History**. Connecting is optional.
Enter the public client ID from [your Trakt app](https://app.trakt.tv/settings/apps)
and approve the displayed device code on Trakt. Never enter a client secret or
Trakt password here. The token lives only in this dialog; closing it stops
polling and forgets the token. Manage linked apps on Trakt to revoke access.

Review the comparison and choose a direction:

- **Mark watched here** adds watches for matching films and episodes in
  Ticket Booth in one transaction. No data goes to your Trakt history.
- **Send to Trakt** adds up to 100 listed watches per confirmation. Only
  media IDs and an unknown watch date are submitted. Trakt can automatically
  remove watched items from its watchlist. Refresh to review the next batch.

Both actions recheck the comparison first. Repeated plays count once; the app
doesn't copy dates, ratings, notes or lists, undo watches, or create titles.
Episodes must match on TMDB episode and series IDs, season and episode number.
Manual entries and conflicts are skipped. If a remote play has no usable
TMDB ID, uploads of that type are withheld to avoid duplicate plays.
Episodes that have not yet aired are not synced in either direction.
Trakt has no duplicate protection for simultaneous uploads from other devices.
After an uncertain send, check Trakt before proceeding; there is no auto-retry.

**Offline:** Open a local JSON array from the [Trakt API](https://developer.trakt.tv/)
(`GET /users/me/history`, not a watchlist). This never contacts Trakt and
only offers local changes. With the desktop app closed you can also run:

```sh
ticketbooth --trakt-history history.json          # preview
ticketbooth --trakt-history history.json --apply  # add matched watches
```

History reads are limited to 250,000 plays, and local files to 32 MiB.
