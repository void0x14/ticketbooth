# Ticket Booth implementation status

The [README](../README.md) describes the goals. This table distinguishes
shipped desktop features from work that still needs a client, service or
measurement. A working part does not close the whole goal.

| Phase | Goal | Available | What remains |
| --- | --- | --- | --- |
| 1 | Sovereign Dependency Doctrine | Direct HTTP uses Python's standard library. The Flatpak build pins the Pillow source by digest. | Pillow and the GNOME runtime are still external dependencies. |
| 1 | Surgical Logic | Bounded metadata and image reads, cached artwork and background workers. | Measure memory and latency on large libraries before making performance claims. |
| 1 | UI/Logic Decoupling | [Archive operations and read-only library queries](LIBRARY.md) and the TMDB client run without GTK or GSettings. | Models and many view operations still use GObject and GSettings. |
| 1 | Details navigation | Movie and series details use one header. Back restores the source view. | Implemented for the desktop client. |
| 2 | Custom API Engine | The [TMDB client](../src/providers/tmdb_client.py) takes explicit settings from the [desktop adapter](../src/providers/tmdb_provider.py). Search, add, refresh and inspection share a [provider, kind and external ID](../src/providers/title_source.py). | Only TMDB can be fetched and mapped to current library and archive keys. |
| 2 | Smart Routing | Offline mode and cached artwork reduce network dependence. | No alternative-source selection or failover. |
| 2 | Shadow Architecture | SQLite stores related movies, series, seasons and episodes. [Manual title and episode identities](LIBRARY.md#compatibility-of-manual-titles) survive ZIP transfers, renames and local number collisions. | No shared device identities, change history or distributed conflict handling. |
| 3 | Android & iOS Port | The desktop layout adapts to small windows. | No native phone clients, Android or iOS build targets, or device releases. |
| 3 | Dynamic Feature Delivery | Settings are local. | No remote feature delivery or update channel. |
| 3 | Cloud-Agnostic Sync | [Nextcloud sync](LIBRARY.md#sync-with-nextcloud) previews and transfers new titles and compatible edits on demand. Offline [comparison](LIBRARY.md#compare-edits-before-importing) and [apply](LIBRARY.md#apply-compatible-edits) remain available. | No background sync, deletion propagation, manual episode matching or automatic conflict resolution. |
| 4 | Void Plugin System | [Search links](#search-links) open a chosen site in a browser. | This is not a plug-in loader. External metadata is not imported. |
| 4 | Data Liberation | [Import and export](LIBRARY.md) work from the desktop and terminal. Archives include library records and available artwork. | Not a full profile backup: settings and credentials are excluded. |
| 4 | System Integration | Linux notifications, file pickers and a desktop launcher action for manual entry (`ticketbooth --add-manual`). | No platform-specific mobile integration. |

## Search links

In **Preferences → Search Links**, enter an HTTPS search address such as
`https://www.imdb.com/find/?q={title}` and apply it. Use **{title}** exactly
once in a query value. Use a public search address without credentials or
access tokens. Remove a site with the trash button before replacing its URL.

Open a movie or series and choose a site under **Search Links**. The browser
receives the URL with the displayed title encoded into the query. Ticket Booth
does not add notes, IDs or API keys. Opening the details page alone sends
no search to these sites. The buttons are disabled in offline mode.

To preview the generated URLs without launching a browser, run
`ticketbooth --search-links "Dune"`. An empty list prints nothing.
