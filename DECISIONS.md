# Decisions

Choices made where the spec was open. Newest at the bottom.

## Phase 1

- **Library stays read-only, plugins included** (owner's choice; since replaced for one case: see
  [Delete series](#delete-series-the-one-way-the-app-changes-the-library)). Plugins add metadata, extra
  fields, scan hooks and buttons, but all their data goes into the database in `/data`. No
  write-back of ComicInfo.xml, no renaming.
- **Plugins are plain Python files** in `/data/plugins`, loaded at startup or via "Reload plugins".
  No sandbox: plugins run with the app's rights. The read-only mount is what protects the files.
  A broken plugin is logged and skipped. The built-in AniList/MangaUpdates providers (phase 2)
  will use the same `Plugin` interface (`app/plugins/builtin/`).
- **Plugin fields** are stored in a separate `plugin_field` table (series, plugin, key, value)
  instead of new columns, so plugins never need database migrations.
- **Sort order inside a series:** numbered books by volume, then chapter (a whole volume before its
  chapters, chapters without a volume after all volumes), then extras (by extra number), then
  unnumbered files (natural sort). Earlier all volume-only books came first and chapters after
  them by chapter number, so `v05, v06, v01 ch01` happened in series mixing whole volumes and
  chapters. The reference parser put unnumbered before extras; spec 4.3 says otherwise.
- **Frontend is a single page** (`app/web/index.html` + `app/web/static/{css,js,icons}`), no build step.
- **Pages are resized to fixed widths** (720/1080/1440/1800/2160/2880) picked from the screen size, so
  the disk cache gets reused. Resized pages are WebP. Page URLs include the file's mtime, so the
  browser can cache them forever and still notice changed files.
- **Synology junk folders** (`@eaDir`, `#recycle`, `#snapshot`, `__MACOSX`, dot-folders) are never
  scanned. `@eaDir` holds Synology thumbnails that would otherwise become fake books.
- **Empty series folders** are not shown until they contain a book.
- **Missing files** are hidden immediately and deleted from the database (with their progress) after
  30 days. If a whole library root disappears (share not mounted), nothing is marked missing.
- **Root vs PUID:** the container starts as root, switches to PUID:PGID only if that user can read the
  first library folder, otherwise stays root and logs why. Synology users rarely have uid 1000, and
  a library the app cannot read would look like an empty library.
- **No service worker.** Chrome only allows true "installed app" mode over HTTPS; on
  `http://192.168.1.215` "Add to Home screen" gives a shortcut and the reader uses the Fullscreen
  API instead. The Wake Lock API also needs HTTPS, so screen-awake only works via HTTPS (e.g. Tailscale serve).
- **Vertical reader tracks the page in the middle of the screen** (not IntersectionObserver), because
  lazy-loaded images shift the layout and made the counter jump ahead, which could mark a book read too early.
- **A completed book stays completed** when re-read from the start; only "Unread" clears it.
- **Migrations** are a hand-written list in `app/db.py` (`MIGRATIONS`) with a `schema_version` table.
  New databases are created from the models directly.
- **Local Python 3.14 for development**, Docker image uses Python 3.12 as the spec says.

## Phase 2–3 (metadata, filters, needs attention)

- **AniList was disabled by AniList itself on 2026-10-21** ("temporarily disabled due to severe stability
  issues", HTTP 403). So matching never depends on one provider: AniList first, then MangaUpdates.
  A provider that fails is skipped for 15 minutes (one log line, not one per series).
- **Fallback matches get upgraded.** A series matched via MangaUpdates only because AniList was down is
  flagged (`metadata_source.retry_primary`); every 6 hours the worker tries AniList again for those.
- **The owner picks the main source (#502).** Settings → Metadata → Sources has arrows; the order is the
  `metadata_order` setting (plugin ids), and AniList, MangaUpdates, then the rest only when it's empty.
  "Main" above means the first in that order: `retry_primary` is set when *it* was down, and
  `upgrade_to_primary` switches to whichever source is first now (or just drops the flag when that's
  already the series' source). A disabled source keeps its place in the order when others are moved.
- **All providers down ≠ failed.** The series stay "unmatched" and the whole queue is retried after
  30 minutes, instead of flooding Needs Attention.
- **MangaDex not added yet**: its API also returned 503 on the same day; it stays a phase 5 item.
- **MangaUpdates data mapping:** `type` gives format/country (Manhwa → KR …), the native title is the
  first associated title in that country's script, `bayesian_rating × 10` is the score, the top 20
  categories by votes become tags. MangaUpdates has no "English title" field, so that stays empty.
- **Search results carry full AniList data**, so an auto match costs one AniList request (+1–2 for the
  MangaUpdates link), not search + fetch.
- **Reading status is computed in SQL** (one aggregate subquery) so it can be filtered and sorted.
- **Filter state is in the URL hash** (`#/?genre=Romance&exclude=Horror&read=reading`). Tag chips cycle
  include → exclude → off. Sort moved from the top bar into the filter sheet.
- **Needs Attention badge** counts failed matches, unreadable files and duplicates. Chapter gaps and
  unsupported formats are listed but not counted (often expected).
- New DB columns (`match_candidates`, `metadata_source`, `banner_url`) are added by migration 1.

## Archive fixes (from the owner's real errors)

- **Format from the first bytes, not the extension.** ZIPs named `.rar` and RARs/7z named `.cbz` are common.
- **7-Zip as backup reader** (`7zz`, the 7-Zip project's static Linux build, checksum pinned in the
  Dockerfile; it was Debian's `7zip` + `7zip-rar` until Debian stable fell behind on 7-Zip fixes
  and scanners kept flagging it): Python's zipfile can't decompress
  Deflate64/PPMd (Windows/WinZip use them for big files) and gives "compression method is not supported".
  7-Zip also gives `.7z/.cb7` support and a second RAR reader.
- **Archives inside archives** (volume zip holding chapter zips) are read one level deep; pages are named
  `inner.zip!/001.jpg` and sorted naturally. The last inner archives are kept in memory (150 MB max).
- **A broken first page no longer breaks the book**: the thumbnail is taken from the first of 5 pages that decodes.
- **"No pictures found" now lists what the file contains**, so the owner can see why.
- **Books with errors are re-checked on every scan** (a replaced file clears its error), without marking the
  series as "updated" when nothing changed.
- More image types: `.jpe/.jfif/.bmp/.tif/.tiff`; TIFF pages are converted to WebP because browsers can't show TIFF.
- MIME types for `.webp/.avif` are registered at startup: the slim image has no `/etc/mime.types`.

## UI on Alpine.js

- **The UI uses Alpine.js 3.14.9** (owner's choice, allowed by the spec). Markup lives in `index.html`,
  data and actions in `app.js` (one `Alpine.data` component per page, one `Alpine.store("app")` for the
  route and shared state). Alpine is vendored in `static/js/vendor/alpine.min.js`: no CDN, works offline on the LAN.
- **The reader stays plain JavaScript** (`reader.js`): touch, swipe, zoom, preloading and scroll
  tracking are direct browser work. The router calls `Reader.open()` / `Reader.close()`.
- `common.js` holds helpers both use (`api`, `toast`, `settings`).
- **All pages are in one document** and shown with `x-show`, so the library keeps its loaded cards.
  Scroll position is handled by the router (`history.scrollRestoration = "manual"`): new pages open
  at the top, returning to the library restores its old position.
- Templates use `x-text` everywhere, so provider text can't inject HTML (no manual escaping needed).
- "Unread" on a single book now deletes its progress, so Continue doesn't jump to that book.

## CSS, settings, folders, formats

- **CSS split per feature** in `app/web/static/css/` (tokens, base, layout, library, series, match,
  attention, settings, reader), written with native CSS nesting.
- **Overrides without breaking things:** every built-in file is inside `@layer`. `/custom.css` (plugin
  `css` + `docker/mangavibe/custom.css`) is unlayered and loaded last, so it always wins without
  `!important`. Re-theming is done through the tokens in `tokens.css`.
- **Folder picker is server-side.** A browser's native folder dialog shows the phone/PC's own files,
  not the NAS, so Settings lists folders inside the container (system folders and `/data` hidden).
- **Removed libraries stay removed**: remembered in the `removed_libraries` setting, so a folder from
  `LIBRARY_PATHS` isn't re-added on the next start. Adding it again clears that.
- **Sort and filter are two menus.** Picking a sort closes its menu; the filter menu stays open while
  you select several things. Changing pages closes both.
- **EPUB:** pages follow the book's spine (reading order), not file names. A book whose spine has more
  text pages than pictures is a light novel: a text book (format `epub-text`).
- **Light novels are read by a plugin, not by the app** (Plugin API 14). The app only does what every
  reader needs: the scan keeps a text book as a book, its spine documents ("sections") count as its
  pages, so progress, Continue reading, Read/Unread, reading events and tracker sync work unchanged;
  the thumbnail is the EPUB's cover. A plugin with `reads = ["epub-text"]` and a reader from
  `MangaVibe.registerReader()` gets the whole reader screen; the app still owns opening, leaving,
  saving progress, Android back/volume keys and the wake lock. Without such a plugin switched on, text
  books are listed under "Not supported" again (worked out per request, so switching the plugin needs
  no rescan). Reaching the last section doesn't mark a text book read (it's a long chapter, not a
  page): the reader says `completed`. Where inside a section the reader is, is the plugin's own data.
- **A series of light novels matches the novel.** The matcher's penalty for `NOVEL` results turns
  around when most of a series' books are text books: then manga adaptations score lower.
- **PDF:** rendered page by page with PyMuPDF at 1600 px wide (JPEG). PyMuPDF is AGPL-licensed, which
  is fine for a personal, self-hosted app. It stays on 1.27 (#373): PyMuPDF 2.x adds a layout model
  and onnxruntime, numpy and pymupdf4llm (~150 MB installed) for text extraction, which we don't use.
- **7z/cb7** were already handled by the 7-Zip program in the image.

## Reader gestures, manual chapter numbers, per-series rescan

- **Paged reader zoom/pan is our own code** (Pointer Events + a CSS transform on the page), not the
  browser's page zoom, so the controls stay put. Pinch 1–5×, one-finger pan when zoomed (clamped so no
  empty space shows), double tap 2.5× at the finger, Ctrl + mouse wheel on desktop (issue #80). Zoomed past 1.6× the page
  is swapped for the full-resolution image so it stays sharp.
- **🔒 lock** turns zoom and moving off and returns to the fitted page. It's a per-device preference
  (localStorage), because it depends on the phone, not on the library.
- **Page turns slide**: on a swipe the page follows the finger, slides out and the next one slides in
  from the other side; taps and arrow keys use the same slide. Short swipes snap back.
- **Tap zones are separate from the reading direction** (issue #38, like Mihon's "invert tapping").
  Replaced by "No right to left" below: the invert went with the direction.
  Direction still sets page order, swipe, slide, slider and arrow keys; Settings → Reader can invert
  the tap sides (RTL: tap right for next) or pick a one-handed layout (everything is "next" except a
  narrow "previous" edge and a middle box for the controls) or turn tapping off. Arrow keys don't
  follow the invert: they point at the page on that side. Vertical mode has no tap paging, so
  nothing changes there.
- **Inverted taps are the default** (owner's choice, with the Android app): in right to left, tapping
  the right side turns forward, which is where the thumb is. Off gives the paper-book layout (left = next).
  The switch only applies to right to left: left to right always turns forward on the right (with
  the old "swap both ways", an inverted default would have sent LTR books backwards on a right tap).
- **Manual numbers per file** (Files tab → Edit): volume, chapter, "to chapter" (a range in one file),
  extra, hidden. Stored in the database next to the file's path (`override_*`, new column
  `override_chapter_end` via migration 2), never in the file. Only values that differ from the file
  name are stored, so "Use file name again" clears everything. They survive rescans.
- **Rescan this series** re-opens every file of that series (not only changed ones) and re-orders it.
  It waits for, or refuses during, a full library scan so the two never write at the same time.
- **Read state colours** in the book list: green edge + ✓ for read, accent edge + progress bar for started.

## Editing, posters, icons, Settings layout

- **Edit series** (✎ Edit, or click the poster): every field the owner changes is added to
  `locked_fields` and never overwritten by refresh/auto-match; "Unlock" hands fields back.
  Only changed fields are sent, so untouched ones keep following the provider.
- **Poster upload security** (`app/posters.py`): max 10 MB (never more is read), max 40 MP (no
  decompression bombs), must decode as JPEG/PNG/WebP/GIF/BMP/AVIF, always re-encoded to a new JPEG +
  WebP (EXIF and anything hidden is dropped), stored as `covers/<id>.jpg` regardless of the uploaded
  name. Provider covers and book-page posters go through the same function.
- **Every poster choice shows its picture first** (`GET /api/series/{id}/poster/preview`): the provider's cover is
  fetched by the server like a chosen one, and only once the Poster tab is open.
- **Link icons** are fetched by the server, not the browser (no tracking, no mixed content), only from
  public internet addresses (checked again on every redirect, so no NAS/LAN pages), size-limited,
  re-encoded to a 32×32 PNG and cached per host for a week. SVG icons (MangaUpdates only has one) are
  drawn to PNG with PyMuPDF; the SVG itself is never served, so scripts in it can't run.
- **Needs attention moved into Settings**, which now has a sidebar (a scrolling strip on phones).
  The badge sits on the Settings button (⚙, top right of the header; issue #107). Old `#/attention` links redirect.
- **Duplicates** are one card per chapter with the files side by side (thumbnail, pages, size,
  Open, Hide this one).
- **Ignoring rows**: errors, duplicate groups and chapter gaps can be marked as false alarms. Keys are
  stored in the `attention_ignored` setting; "Show ignored" brings them back.
- **One stylesheet for the app**: `css/main.css` declares the layer order and `@import`s the feature files; the
  server sends it with them in it (app/styles.py, #545), so the browser doesn't have to find and fetch 26 more
  files before it can draw. `/custom.css` has a link of its own after it. Static files are sent with `Cache-Control: no-cache` (browsers re-check, usually a quick
  304), so there are no `?v=` numbers to bump by hand.
- **Reader with a mouse**: only the left button starts a gesture; holding it moves the page when there's
  room to move; a drag never turns pages and never counts as a click; the browser's own image dragging
  is turned off (Firefox ignores the CSS rule, so also `draggable=false`).

## Review fixes

- **Upload size is limited before parsing**: an ASGI middleware refuses `/poster/upload` bodies over
  10 MB (by Content-Length, or by counting chunked bodies) with 413, so nothing big is spooled to disk.
- **Icon fetches connect to the IP that was checked** (Host header and TLS name stay the real host), so
  DNS rebinding can't turn a public name into a LAN address between check and connect. "No icon" is only
  cached when the site really answered; outages and 5xx are retried on the next view.
- **The badge polls `/api/attention/count`**, which reads only flagged rows; the full lists (they need
  every book for chapter gaps) load only while Settings is open.
- **Genre/tag filters use one URL parameter per tag** (`genre=a&genre=b`): tag names may contain commas.
- Library cards take their read counts from the same aggregate query used for filtering and sorting.

## Auto-update

- **Code updates without a new image** (issue #5). The image is the base (Python, unrar/7zip, pip
  packages); the app's code is downloaded from the newest GitHub release into
  `/data/code/<commit>/` and `docker/entrypoint.sh` starts it from there (`/data/code/current`).
  It survives a container Reset because it lives in `/data`. Repo: `UPDATE_REPO`;
  `AUTO_UPDATE=0` turns it all off.
- **GitHub releases, not a `releases` branch.** Releasing used to be a PR from `main` into
  `releases`; now it is one `gh release create`. The tag (e.g. `v1.4.0`) is what users see, the
  release page is the "What's new" link, and pre-releases are not offered (unless the owner picks
  the Pre-release channel, below). Versions are still
  stored by commit (`/data/code/<commit>/`), so the entrypoint and older installs work unchanged.
  The `releases` branch is kept, frozen at the first version that reads releases: installs from
  before that still poll the branch, update to that version, and from then on follow releases.
- **New pip packages are installed by the app** with `uv pip install --target /data/code/<commit>/deps`,
  only the lines that differ from the image's `requirements.txt`. uv picks the right wheel for Intel
  or ARM by itself. The image has uv instead of pip: pip bundles old copies of urllib3, msgpack and
  setuptools that security scanners flag.
- **A changed Dockerfile or entrypoint needs a new image**: the app compares them (line endings
  ignored) with copies kept in `/opt/mangavibe/image` and refuses the update with a message.
  GitHub Actions builds `ivokolarov/mangavibe` on Docker Hub (amd64 + arm64) for every published
  release, tagged `latest`, the version (`1.4.0`) and the commit, so published images always match
  a released version. Pre-releases don't get `latest`. Docker Hub because most Docker GUIs (e.g.
  Synology) search it by default; the copy on ghcr.io was dropped, as the guides never used it.
- **Safety**: a version is installed only if `import app.main` works in a separate process. After
  install the process re-runs the entrypoint with `exec`, so it works without Docker's auto-restart.
  A version that fails to start 3 times is replaced by the previous one by the entrypoint and
  remembered as failed. Database migrations only go forward, so going back is a last resort.
- **Daily check, user decides**: the server asks GitHub once a day (unauthenticated API, 4 requests);
  the page shows a toast that stays until **Update now**, **Skip this version** (stored on the server,
  for all devices) or **Later** (this browser, one day).
- **Going back on purpose** (issue #181): Settings → Updates lists earlier releases (two GitHub
  requests, only when the owner presses Show versions: releases, and tags for their commits), plus
  the versions still in `/data/code` and the image's own code, which need no download. Releases newer
  than the running one aren't listed; that's what Update is for. The version left becomes the
  skipped one (when it's the newest), so the toast doesn't offer it straight back.
- **The database across versions**: migrations still only go forward. Every install whose version
  has more migrations than the database copies it first (SQLite's backup, to
  `/data/code/.db-backups/schema-<n>.db`, newest 3 kept). Each version's migration count is found when
  it's tested (`import app.main` in a separate process) and kept in its `.info.json`. Going back to a
  version with fewer migrations needs a choice: put back the copy at its count (changes since then are
  lost), or keep the newer database (older code ignores columns it doesn't know, and its own
  migrations don't run again because `schema_version` is higher, but data a newer migration rewrote may
  confuse it). Without a copy, only "keep" is offered. The copy is put back right before the restart,
  after the switch, and a failed restore undoes the switch.
- **Update channel** (issue #354): Settings → Updates, admins only, stored on the server
  (`update_channel`). **Stable** (default) offers `/releases/latest`; **Pre-release** the newest
  non-draft entry of `/releases`; **Development** the newest commit on `main` (`/commits/main`), shown
  as `main @ abc1234`, with main's own commits since the running version as the change list (a merged
  PR is its title) and GitHub's compare page as the link. Only *which commit* is offered changes: the
  install, the image check, the three-failed-starts fallback and the database copy work as before.
  Each check also asks GitHub's compare (`running...offered`, one request, only when they differ): an
  offered version that is *behind* the running one isn't offered, so going back to Stable from a newer
  main offers nothing until a newer release is out (or the owner goes back on purpose). The check
  result remembers the commit it was compared with; after a switch it's asked again. Changing the
  channel checks right away. With Pre-release or Development, Go back also lists pre-releases.
  Not done: an image for `main` (a changed Dockerfile still needs the next release's image), and
  waiting for CI on the commit (the repo has no test workflow to wait for).


## Library filters: A–Z and filter panel (issue #48)

- **First-letter filter** (`letter=B`, `#` for the rest) is done on the server on the displayed title,
  so it follows Title language and falls back to the folder name. Titles in other scripts (Japanese,
  Korean…) and those starting with a number or symbol are under `#`. Empty title fields are now skipped
  in SQL like on the cards, so sorting and the letter match what is shown.
- **Filter, Sort and Letter are a toolbar in the library**, not icons next to the search (it wasn't clear
  what ⚲/⇅ were). Labelled buttons with a funnel, up/down arrows and "Az"; a button with something set gets
  an accent outline. Phones: above the quick filters; wide screens: same row, on the right.
- **Letters open in their own sheet** (# first, then A–Z, 48 px buttons), because a 27-letter strip was too
  small to tap on a phone. Picking a letter closes it, like Sort; the letter also shows as a `Starts with B` chip.
- **Filter sheet groups fold** (accordion, not separate modals: one place, fewer taps). Reading status is
  open by default, and any group with something selected opens when the sheet opens. Each heading shows
  how many options are on. Chips say their state with a symbol too (✓ include, ⊘ exclude), not colour only.
- **Length filters on the published totals** (metadata `chapters_total`/`volumes_total`), not the books
  on disk: simpler, and it's what tells a quick read from a long run. Owned counts can come later as
  an aggregate over books. Series with no total (ongoing, no metadata) don't match a range unless
  "Also show series with no known total" is ticked (`length_unknown=true`).


## Plugin API v2: reading events, plugin settings, callbacks (for tracker sync)

- **Tracker syncs (MyAnimeList, AniList…) are plugins, not built in.** Each lives in its own repo as one
  `.py` file the owner drops into the plugins folder. The app only gained general hooks, nothing
  site-specific.
- **Three reading events**: book started, book completed, series status changed (the status the app
  shows: manual choice, else worked out from progress). They fire only for the owner's own changes,
  not scans (a new chapter turning "completed" into "reading" isn't something the owner did) and not
  `ctx.set_reading_status` (so a pull from a tracker can't push itself back).
- **Events run on one background thread, after commit**, in order, with a fresh database session per
  plugin. Reading never waits for a website; a crashing plugin is logged and skipped. No retry queue:
  a tracker plugin can offer a "Sync all" button to catch up.
- **Plugin settings are text boxes** declared by the plugin (`SettingDef`), saved in the plugin's own
  settings. Secret values are never sent back to the browser. Buttons in Settings (`global_actions`) and
  a status line cover "Connect", "Sync all", "Connected as …".
- **`/api/plugins/<id>/web/<path>`** lets a plugin answer a GET itself (OAuth callback). `ctx.web_url()`
  builds the address from the last request's host, because the app doesn't know its own address
  (NAS IP, Tailscale, domain…).


## Plugin dropdowns on the series page

- **A plugin can show a dropdown** (`Choice`) under the reading status, e.g. the status on a tracker
  site, so the owner can change it there without opening the website. The plugin says which option is
  selected (`get_choice`) and is called when the owner picks one (`set_choice`).
- **`get_choice` must not call a website.** It runs every time the series page opens; it reads what the
  plugin saved. By default it's the plugin field with the same key, and that field is hidden while the
  dropdown shows, so the value isn't listed twice.
- **`get_choice` can return `False`** to hide the dropdown for one series (e.g. no MyAnimeList id), and
  `None` for "unknown". A crashing `get_choice` only hides its dropdown; the page still opens.
- **`ProviderError.status`** carries the HTTP code, so a plugin can tell "not found" (e.g. removing
  something that's already gone) from a real failure.


## Plugin updates from GitHub releases

- **A plugin names its repo** (`repo = "owner/name"`) and is updated from that repo's newest published
  release: the file with the installed file's name, at the release's tag. Releases, not the main
  branch, so a merge doesn't reach users until the author publishes it, the same as the app itself.
- **Never installed by itself: Update or Skip.** A plugin is code with full access to MangaVibe's data,
  so new code only goes in when the owner presses Update. The daily check (which follows the app's
  "Check for updates every day" setting and `AUTO_UPDATE=0`) only looks. A skipped version isn't
  offered again; a newer release is.
- **The new file is loaded on its own first** and must define a plugin with the same id; otherwise
  nothing changes. It's compiled from its text, not from a cached .pyc, which could belong to an
  earlier download of the same size and time. The old file goes to `plugins/.backup/`.
- **Permissions are declared, not enforced.** A plugin lists what it uses in `permissions` (short
  sentences). An update that adds an entry is installed only after the owner approves exactly the new
  ones (the install answers 409 with the list; the browser asks and sends them back). Python code in
  the same process can't be fenced in, so they tell the owner what changed rather than claim to stop
  anything.
- **Only single-file plugins in the plugins folder** are updated. Built-in plugins come with the app;
  package folders would need a different download.
- **Going back** (issue #181): the copies updates keep in `plugins/.backup/` can be put back with no
  download, and any published release can be installed by its tag (older ones too). Both go through
  the same checks as an update (loads, same id, new permissions approved), and the installed version
  is kept in `.backup/` in turn, so going forward again works the same way. Going back from the newest
  release skips it, so the daily check doesn't offer it straight back.

## A page per plugin

- **Settings → Plugins is a list; each plugin's settings are on its own page** (`#/settings/plugin-<id>`).
  With the settings, buttons and updates of every plugin under it, the list got too long to scan. A
  plugin gets a page (and a **Settings** button) only if it has settings, buttons or updates; the
  built-in metadata plugins have nothing to set, so they stay one row with a toggle. The row still shows
  the status line, and *Update X* when a new version is out, so nothing important hides behind the
  button. **Uses:** (the permissions) is a bullet list, on the plugin's page, or in the row for a
  plugin without a page; joined with dots it was a wall of text.

## Plugin API v3: drawing on reader pages

- **MangaVibe draws, plugins decide what.** The app only knows "boxes with text over a page"; OCR,
  translation or anything else lives in a plugin (the translator is a separate repo with a server on
  a PC with a GPU). Nobody gets those models unless they install that plugin.
- **Boxes are fractions of the page**, not pixels, so they fit every page width the reader asks for
  and every zoom. In paged mode the overlay layer copies the image's size and transform (watched with
  a MutationObserver), so zoom, pan, swipe and the page slide move it without being changed.
- **The reader asks per page, the plugin answers fast.** `page_overlay` reads what the plugin saved;
  a page that isn't ready answers `pending` and is asked again every 2.5 s while it's still being
  read. Asking is also the plugin's signal of what you're reading, so it can work on that page (and
  the next ones) first. No push channel: polling one page every few seconds costs nothing.
- **A switch per series, on the device.** Translation is wanted for the raw Japanese series, not for
  the rest, and it's a reading preference like the zoom lock, so it lives in localStorage.
- **Per-page data in its own table** (`plugin_page`), deleted with the book and when its file changes
  on disk (a forced re-read of an unchanged file keeps it), so a translation never belongs to an older
  version of the file.
- **Threads of the plugin's own** (`ctx.run_in_thread`). The shared plugin worker runs events one at a
  time; a translation queue that runs for an hour would hold up every tracker sync behind it. The
  thread watches `ctx.should_stop()`, which a reload, update or switch-off sets, so old plugin objects
  don't keep working after their file was replaced.
- **Book buttons sit in the reader**, not on every row of the book list: "translate this chapter" is
  something you want while reading it. Badges on the book list show how far a plugin got.
- **Hiding a box is the app's job, not the plugin's.** A wrong translation over the art should go away
  whatever plugin drew it. The × only shows while the reader's controls do, so it never sits on the
  text while reading, and it goes to the box corner away from the nearer bar (title bar at the top,
  controls card at the bottom) so the bar can't swallow the tap. Hidden boxes are kept on the server
  (all devices), keyed by position, so they stay hidden when the plugin redoes the page.
- **How boxes look is a reader setting, not a plugin one** (issue #78). Box opacity and a white outline
  around the text apply to every overlay plugin, so they're two reader settings (Settings → Reader,
  and quick switches in the reader options while an overlay is on), set as CSS variables on the
  reader (`--ov-bg-opacity`, `--ov-text-stroke`). The background is `color-mix()` of `--ov-bg` with
  transparent, so a plugin that colours its boxes with `--ov-bg` keeps the opacity setting. The outline
  is `-webkit-text-stroke` with `paint-order: stroke fill`, so it sits behind the letters, and the
  text gets padding of half the stroke so the fitted text isn't cut off at the box edge.
- **Per-series data of the plugin's own** (`plugin_series`, plugin API 4). A translator keeps notes on
  the characters and the story from chapter to chapter; `PluginField` would show them on the series
  page, and the plugin's settings are one blob the owner's Save rewrites. So a separate table, keyed
  by plugin, series and key, never shown, deleted with the series.
- **A page note in the top bar** (`Overlay.note`, plugin API 4), e.g. "Full context · Haruka, Taro".
  `message` is a status pill over the page, right for "Translating…" but too much for a line that's
  there on every page. The note sits under the chapter's name in the top bar, so it only shows while
  the controls do.
- **Live progress by asking, not pushing.** A translation queue changes the book labels and the plugin's
  status line for minutes. The series page asks a labels-only endpoint (`/api/series/<id>/badges`)
  every 3 s, and Settings asks for the status lines; after a minute without a change it's every 30 s
  (15 s in Settings), and nothing while the tab is hidden. Same reasoning as the reader's overlays: no
  push channel to keep alive, and a small query every few seconds costs nothing.

## Accessibility: read aloud, screen readers, page look (plugin API 5)

- **The plugin writes the words, the reader speaks them.** `Overlay.speech` is the page as plain text in
  reading order (e.g. the Manga Accessibility plugin's "Panel 1. … Haruka says: …"). A plugin is Python on
  the server and can't make sound on the reader's device, and a voice on the server would mean audio
  files per page; the device's own voice costs nothing and the reader picks it. Without `speech`, read
  aloud reads the boxes' text, so a translator gets it for free.
- **Browser speech synthesis, and Android's TextToSpeech in the app.** The app's WebView has no
  `speechSynthesis`, so the app adds `speak(id, text, rate)` / `stopSpeaking()` to its bridge and calls
  `MangaVibeApp.spoke(id)` when done. An older app without them shows no Read aloud switch.
- **Short parts.** Chrome stops one long utterance after about 15 s, so the text goes as one utterance
  per line (long lines cut after a sentence). Every stop raises a counter, so an `end` from a reading that
  was cancelled (Chrome sends one) never turns a page. The part being read is remembered (the browser's
  `start` event, the app's `MangaVibeApp.speaking`), so a new speed or voice carries on from that line at
  once; queued utterances keep the speed they were given.
- **Read once per page; "Turn pages by itself" goes on to the next page and chapter**, so a chapter can be
  listened to without touching the screen. A page with only a problem message (e.g. "set the server")
  is said but never turned, or a broken setup would skip through the whole book.
- **Screen readers get the same text** in a hidden `aria-live` region (TalkBack, NVDA, VoiceOver read it in
  the owner's own voice and speed). It stays empty while Read aloud is on, or the page would be heard twice.
- **The reader's options keep one row per thing, each opening a panel.** With plugins, page look and
  read aloud, the drawer had grown to twenty buttons. Now it has a **Page look** row and, last and after a
  line (so Fullscreen and Reader settings don't look like plugins), one row per plugin under **Plugins**
  with its On/Off. A row opens a panel that slides down over the drawer. **Everything a plugin brings is in
  its panel**: its switch, its book buttons, Read aloud (it reads the plugin's text) and the look of its
  boxes. Read aloud and the box look are one setting for all plugins, shown in each panel. The panel is
  built from what `/api/books/<id>` already lists (overlays and book actions, now with the plugin's
  `name`), so plugins don't change. The panel's ×, Escape, the Android back button or a tap on the faded
  drawer go back one step, to the drawer.
- **Each series has a reading direction, worked out when it isn't set** (`app/direction.py`). Replaced by
  "No right to left" below: only the series and library folder choices are left. It used to be
  the series' own choice or the global default, so a manhwa read right to left until someone noticed, and
  a plugin describing pages couldn't tell manga order from comic order. Now, in order: the owner's choice
  for the series; its metadata, where matched as from Japan is manga (`rtl`) and matched otherwise
  (manhwa, manhua, OEL, western) is `ltr` (by `country_of_origin`, since both sites call a manhwa
  `MANGA`); for a series that isn't matched, its library folder's direction (`library.reader_mode`,
  Settings → Library folders), so a folder of comics can say so; then Settings → Reader (manga unless
  changed). The reader and plugins (`ctx.reading_direction`) use the same answer, and the series page shows
  what "Automatic" comes to and why.
- **Speech settings are per device** (localStorage): voices differ from device to device. **Brightness,
  contrast and colours are reader settings** like the fit, a CSS `filter` on the page images only, so
  overlay boxes and controls keep their colours. "Inverted" is `invert(1) hue-rotate(180deg)` (colours keep
  their hue) and comes first, so lower brightness dims the white lines instead of lifting a black page.

## Android app

- **A WebView wrapper, not a native reader.** The reader is the web app; the app (`android/`) only
  shows the server on the whole screen and adds what a browser can't do over plain HTTP: no browser bars,
  the screen kept on (`FLAG_KEEP_SCREEN_ON`, where the browser's Wake Lock needs HTTPS) and the
  volume keys. New MangaVibe versions reach the app without updating it.
- **Android only.** An iPhone app needs a Mac and a paid Apple developer account, and the App Store
  turns down apps that are only a web view.
- **In this repo, released with the server.** `.github/workflows/android.yml` attaches
  `MangaVibe.apk` to every release, signed with one key from the repository secrets (Android refuses
  an update signed with another key). Not in the Docker image: running apps update their code from
  GitHub without a new image, so a bundled APK would go stale.
- **No Chrome install prompt, an intent link instead.** Chrome's own "install app" banner and
  `getInstalledRelatedApps()` need HTTPS, a Play Store listing and a fixed web address. The banner
  (Android browsers, library page, dismissible) and Settings → Android app use
  `intent://open#Intent;scheme=mangavibe;package=…;S.url=<page>;S.browser_fallback_url=<APK>;end`:
  Chrome opens the app if it's installed, and downloads the APK if not. The page goes along, so the
  app connects to that server by itself on its first start. A link for another server asks first.
- **The page and the app talk through two objects.** The app adds `window.MangaVibeAndroid`
  (`readerState(open, volumeKeys)`, `changeServer()`, `server()`, `version()`), and only answers the
  server's own page. The page adds `window.MangaVibeApp` (`volumeKey(dir)`, `back()`). Links to other
  sites open in the browser.
- **Volume down = next page**, one page per press (holding doesn't repeat). Vertical mode scrolls
  85% of a screen. It's a server setting like the other reader settings (`reader_volume_keys`), shown
  only in the app.
- **Back closes what's open first:** the reader's options, then the reader (as its back button does),
  then any sheet or dialog (they all close on Escape), and only then goes back in history.
- **Plain HTTP is allowed for every address**, since the server is at an address only the user
  knows, usually without HTTPS.

## No right to left: every paged series turns forward to the right

- **Pages or vertical, nothing else.** Digital manga and comics apps all turn forward to the right: → is
  the next page, a tap on the right goes forward, a swipe to the left brings the next page in. A right to
  left mode only made the controls disagree with every other reader (and needed an "invert tap zones"
  setting to undo it), so it's gone. `reader_mode` is `paged` or `vertical`, set on the series, else its
  library folder (since issue #145: its library), else Settings → Reader; the metadata (from Japan or not) no longer decides anything.
  Migration 4 turns stored `rtl`/`ltr` into `paged` and drops `reader_tap_invert`. What stays is the
  reading hand (Settings → Reader): it moves the buttons to the left or right thumb, not the page order.
  `ctx.reading_direction` keeps its name and returns `paged` or `vertical`.
- **A tap in the middle opens the menu.** It used to only show the bars, and the options needed a second
  tap on ☰. Now the bars and the options drawer come up together; a tap beside the drawer closes it and
  the bars hide on their own. Tapping off ("swipe only") and zoomed-in taps do the same.

## Delete series: the one way the app changes the library

- **The owner changed the read-only decision** (issue #104): they want to delete series they don't care
  about without leaving the app. Only that: a whole series folder, when the owner asks. Renaming, moving,
  tagging and converting files stay out of scope, and plugins still can't write to the library.
- **The mount is the switch.** Install docs now mount `/manga` read-write; `:ro` (Synology: Read-only)
  turns deleting off. No separate setting: the mount already says what the app may do, and a setting
  could disagree with it. The dialog tells apart a read-only mount (statvfs `ST_RDONLY`) and a folder the
  app's user (`PUID`) can't write to, since the fixes differ.
- **Only a series folder.** It must be a real folder (not a link) directly inside its library folder; the
  library folder itself and anything deeper are refused. It waits for, or refuses during, a full scan.
- **Folder first, then the database.** If some files can't be deleted (in use, no permission), the series
  stays and is rescanned, so what is left still shows up. Once the folder is gone the series row is
  deleted at once (not hidden for `KEEP_MISSING_DAYS` like a folder that disappears by itself): books,
  progress, tags, links and plugin data go with it through `ON DELETE CASCADE`; its poster, thumbnails,
  cached pages and ignored Needs attention rows are removed too.
- **Plugins** get `on_series_deleted(ctx, series)` just before (plugin API 6), to clean up their own data
  elsewhere.
- **No password, so anyone who reaches the app can delete.** `docs/away-from-home.md` says to mount
  read-only before opening it to the internet.

## Editions: counting volumes against the edition the files are from

- **AniList has one volume count** (usually the regular edition), so a complete kanzenban or
  omnibus set showed as Incomplete. **MangaUpdates lists every edition** in its status
  ("18 Kanzenban Volumes (Complete)") and in each English publisher's notes ("14 Omnibus; 3-in-1");
  these are parsed into `series.editions` (`app/metadata/editions.py`). Google Books and Open Library
  have page counts per printed book but need a key or miss many series, and their titles are messy.
- **Pages per file pick the edition.** The median pages of the volume files is stored in the
  numbering. A regular volume is about 200 pages; files at least 1.3× that are from a bigger edition:
  `regular volumes × 200 ÷ pages` estimates the count, and the nearest listed edition with fewer volumes
  (but not fewer than the highest volume number here) is used. Thinner files keep AniList's count.
- **The owner's pick wins** (Edit → Edition, `edition_volumes`). Not a locked field: a refresh
  updates the editions list but never the pick. AniList's count stays as the series' length.
- **Series matched earlier** get their editions in the background at start (one MangaUpdates request
  each, behind the owner's own requests).

- **Extras aren't guessed from file names** (owner's choice). They are written too many ways
  (`12+extra`, `12+omake`, `12.5`, chapter titles like "Something Special"), and a wrong guess left
  the chapter out of the count. A name's number is its chapter; the owner marks extras by hand.

## Libraries: Manga, Comics... apart from the folders (issue #145)

- **A library is a shelf in the code.** `Library` has been a scanned folder from the start, and plugins
  read `series.library_id` as the folder, so that stays. The new idea, what the app calls a *library*,
  is `Shelf` (table `shelf`; since Plugin API 8 the built-in plugin `app/plugins/builtin/libraries/`, see
  [Libraries as a built-in plugin](#libraries-as-a-built-in-plugin-plugin-api-8)). Folders and series point to one:
  `Library.shelf_id` (every folder has one) and `Series.shelf_id` (only when the owner moved it; None
  follows the folder). The SQL for "the series' library" is `shelves.shelf_column()`.
- **Moves never touch files and survive rescans.** The scanner never writes `Series.shelf_id`, so a
  rescan or restart can't move a series back. Edit, the multi-select's "Move to library" and the
  folder's Library setting are the only ways to change it.
- **Upgrade: one library per folder, named like it**, with the folder's old reading mode (migration 14
  adds the columns, `ensure_folder_shelves()` fills them at start). An install with one folder sees one
  library and nothing else changes. Two folders with the same name get two libraries ("manga (2)"),
  each keeping its own mode. The folder's `reader_mode` is cleared once copied, so it can't come back.
- **New folders get their own library too** (`shelf_for_folder()`), unless the owner already made one
  with that name and no folder in it ("Comics" made before adding /comics). `made_for_folder` marks the
  ones the app made: removing the folder removes such a library while it's empty, unless the owner
  renamed it, set its mode or gave it a password; a library the owner made always stays.
- **Deleting a library deletes no series.** Its folders go to another library (one without a password if
  there is one), series moved to it follow their folder again. The last library can't be deleted.
- **Reading mode per library, not per folder:** series, then its library, then Settings → Reader
  (`app/direction.py`). Right to left stays gone (see above), so it's only Pages or Vertical.
- **Home screen tabs.** The libraries are tabs above the library grid and Continue (with + to add one).
  With one library it's picked and "All" is left out; with more, "All" comes first and the last pick is
  remembered in the browser. The grid, filters, tag counts and Continue reading follow the pick
  (`shelf=` on the API). Needs attention has its own tabs (#634).

## Library passwords

- **No accounts, so a password per library.** It keeps a library private from others using the same app;
  it isn't protection from anyone who can read the files or `/data`. Settings → Libraries says so.
- **Only a hash is stored**: `hashlib.scrypt` (n=2^14, r=8, p=1, 16-byte salt), as
  `scrypt$n$r$p$salt$hash`. Changing or removing it needs the current one.
- **Unlocking gives the browser a signed token** in the HttpOnly `mv_unlocked` cookie, one per library:
  `id.lock_version.expiry.hmac`, signed with a random key kept in the `unlock_secret` setting, good for
  12 hours unless the owner picked another length (#636, below). A session cookie, so closing the browser forgets
  it. A changed password raises `lock_version`, which makes every old token useless.
- **"Until the tab closes"**: cookies can't follow a tab, so the page itself sends "lock everything" when
  a new tab starts (a flag in sessionStorage, which a reload keeps). "Lock now" takes the token out.
  Only a library that stays unlocked until Lock now is left open then.
- **The server checks, not only the page.** `LockGuard` (ASGI middleware) refuses everything under
  `/api/series/<id>`, `/api/books/<id>` and `/api/links/<id>` of a locked library's series: details,
  pages, thumbnails, posters, progress, plugin buttons, link icons, changes. The lists (grid, search,
  tags, Continue, Needs attention, counts) leave its series out (`shelves.visible()`). Renaming it,
  changing its mode, deleting it, moving its folder away or removing that folder all need it unlocked,
  since each would show or remove its series. The 403 says which library, so the page asks for its
  password and carries on.
- **Cheap for the reader.** LockGuard does nothing until some library has a password. After that it keeps
  the protected libraries and the library of each series, book and link it looked up for 10 seconds, and
  every move, password change or delete clears that at once; pages and thumbnails mostly don't touch the
  database.
- **Guessing is slow**: after 5 wrong passwords in a row each try waits (30 s, doubling, up to 15 min),
  per library, in memory.
- **Forgot it:** `CLEAR_LIBRARY_PASSWORD=<name or all>` for one start (the main way: it works whatever
  code the auto-update runs), or `python -m app.plugins.builtin.libraries.core clear-password <name>`.

## Saved searches instead of filter libraries

- **Tried first: a library made of filters** ("Isekai": the series of a library that match saved filters),
  with its own tab. The owner found it looked wrong next to real libraries, so a set of filters is
  a **saved search** instead: a name for the library page's query string (filters and sort, not the page),
  in the `saved_searches` setting (now the built-in plugin `app/plugins/builtin/saved_searches/`, see
  [Features as built-in plugins](#features-as-built-in-plugins-plugin-api-7)). The Saved button next to Filter / Sort / Letter
  lists them; picking one sets them on whichever library tab is shown. The same name again replaces it.
- **No new table**: a short list the page reads whole, like the ignored Needs attention rows.
- **The filters moved to `app/api/filters.py`** (from `app/api/series.py`) so the grid and every other list
  use the same code; `visible_series()` there adds what plugins allow (the libraries plugin: the library
  and lock conditions).

## Plugins and libraries

- **Nothing a plugin uses changed.** `series.library_id` is still the folder; `ctx.reading_direction()`
  now goes series → library → Settings → Reader; the plugin API version stays 6. A plugin's own database
  work (sync all, background queues) still sees every series: it runs on the server, and a password only
  decides what a browser sees.
- **Plugin buttons, overlays and pages of a locked library's series are refused** like the rest of its
  content (they live under `/api/series/<id>` and `/api/books/<id>`), until the library is unlocked.
- Checked against the owner's plugins (accessibility, MyAnimeList sync, official chapters, translate) and
  the examples: none read `Library`, the moved filter functions or the changed page markup. Their
  `/api/tags`, `/api/chat` calls go to Ollama, not to MangaVibe.

## Features as built-in plugins (Plugin API 7)

- **The core is the grid, the series page and the reader; features around them become plugins** that
  come with the app (`app/plugins/builtin/`), so the owner can switch one off in Settings → Plugins and
  anyone can write a replacement. Saved searches is the first; libraries and accounts are next.
- **A plugin can have its own API**: `router` (a FastAPI APIRouter) is served at
  `/api/plugins/<id>/api/...`. One mount (`PluginApi`, app/plugins/web.py) looks the plugin up on every
  request, so Reload plugins and switching one off work at once without restarting; off = 404.
- **And its own UI**: `html` puts markup into named slots of index.html (`<!-- slot:<name> -->`), and `js`
  is served as `/plugins/<id>.js`, run after app.js. The page loads with the switched-on plugins' markup
  already in, so Alpine sees it like its own. One script per plugin, so a mistake in one doesn't stop the
  app.
- **Switching one on or off doesn't reload the page** (first version did; the owner found it odd next to
  the other plugins' switches). Each slot stays in the page as a `display: contents` box and each
  plugin's markup has a box of its own, so app.js adds it (from `GET /api/plugins/<id>/ui`, plus its
  script and `/plugins/<id>.css`) or removes it; Alpine sets up added markup by itself. Scripts register
  in `MangaVibe.onStart()`, which runs at once when Alpine has already started. A script stays loaded
  once it ran; without its markup it shows nothing. Reload plugins still reloads the page.
- **Slots are added as features move out**, not ahead of time: `library-tools`, `library-filters`,
  `sheets` for now. `window.MangaVibe` (app.js) is the only JS a plugin should rely on; the rest of app.js
  can change.
- **Saved searches keep their data**: still the `saved_searches` setting, so nothing is migrated. Its
  address moved from `/api/saved-searches` to `/api/plugins/saved-searches/api/searches`.
- **Plugin CSS stays outside the layers**, after the built-in styles and before custom.css, so the
  owner's custom.css still wins over a built-in plugin's look.

## Libraries as a built-in plugin (Plugin API 8)

- **Libraries moved out of the core** into `app/plugins/builtin/libraries/` (core.py = the old
  app/shelves.py, api.py = the old app/api/shelves.py plus moving series and folders). Switched off, the
  app is one list of everything; the core no longer knows libraries exist.
- **The core got general hooks instead**, the same ones accounts will use:
  - `series_filter(ctx, request)`: SQL conditions for what a request may see, used by every list and
    count (`filters.visible_series`), multi-select and the "is any of these hidden" checks (attention
    ignore, removing a folder). **Not caught**: a failing filter fails the request rather than showing
    what it hides.
  - `middleware`: an ASGI middleware per plugin, chained by `PluginMiddleware` (rebuilt only when the set
    of plugins changes). LockGuard is the libraries plugin's.
  - `reading_mode(ctx, series)` → (mode, why): direction.py goes series → plugin → Settings → Reader;
    the series page shows the why ("the mode of Comics") instead of knowing about libraries.
  - `series_info()` (the series page's `plugin_data`), `on_start()` (start, Reload plugins, switched
    on), `on_folders_changed()`, `on_folder_removed()`, `can_switch_off()`.
- **Data stays where it was** (owner's choice): the `shelf` table and the `shelf_id` columns stay in
  models.py, unused while the plugin is off. No migration, nothing to lose; switched back on, `on_start`
  gives folders added meanwhile their library.
- **Switching it off is refused while a library has a password** (owner's choice), with the names in the
  message: off, those series would show to everyone.
- **Built-in plugins are imported under their real name** (`app.plugins.builtin.<name>`), once, so a
  folder plugin's modules and their state (password caches, the unlock key) exist one time, also after
  Reload plugins. Other folder plugins can now use relative imports.
- **The page:** more slots (home-top, select-menu, library-end, series-edit, settings, folder-row,
  attention-note) and events (`MangaVibe.on`: start, stop, denied, series-info, edit-open/-changed/-save,
  empty-library, folders-changed, settings-open). Lists follow `MangaVibe.setListScope()` (shelf=3 on the
  grid, tags, Continue and Needs attention calls); Settings pages come from `$store.app.settingsNav`.
  A 403 goes to `MangaVibe.denied()`, which the plugin answers by asking for the password.
- **Markup switched on later is set up by the page, not by Alpine's watcher**: added with the watcher
  paused, then `Alpine.initTree` box by box. With the watcher, one failing x-for stopped every other box
  from being set up. Slots inside a repeated part (a folder's row) are filled in the shown copies and in
  their `<template>`.
- **The grid's load key includes how often the lists changed** (`changes.lists`) instead of clearing the key to force a reload: clearing
  it let two loads of the same page run at once and add the same series twice.

## Accounts (Plugin API 9)

Owner's choices: login always required; per account: progress, favorites, saved searches, reader
settings; an admin picks the libraries each account sees (library passwords stay).

- **The core knows "who is asking", nothing about logins** (`app/users.py`). A context variable holds the
  request's user; the accounts plugin's middleware sets it. Without accounts it's the owner (id 1), who
  may do everything, so the app works as before. A context variable rather than a parameter: it reaches
  every query (they run in the request's thread, which copies it) without changing every function.
- **Per-user data in the core**: `progress.user_id` (one row per user and book) and `series_state`
  (reading status set by hand, favorite, last read, per user). Migration 15 moved what there was to user 1
  and dropped the old series columns; progress was rebuilt (SQLite can't drop its one-row-per-book rule).
  `Series.reading_status/favorite/last_read_at` stay as Python properties reading the current user's
  row, so most code didn't change; SQL uses `common.my_state()` / `my_progress_join()`.
- **The first account is user 1**: it gets everything read before accounts, can't be deleted and stays an
  admin (so there's always one). Switched off again, the app is the owner's with that reading.
- **Admins-only is marked in the core** (`dependencies=[users.manage]`): settings other than Reader,
  folders, scans, plugins, metadata and posters, matching, deleting, updates, plugin buttons; the library
  plugin's add/rename/delete/password/move. Everyone else may read, set their own status and favorites,
  mark read, keep saved searches and set Settings → Reader. The page hides what they can't use
  (`$store.app.admin`), but the server is what refuses.
- **Reader settings per user** are `user:<id>:<key>` settings over the shared ones (`personal_key()`);
  saved searches the same. Display settings stay the app's (admins).
- **Reading events only for the owner**: tracker plugins are set up once for the app; another account's
  reading mustn't go to the owner's MyAnimeList.
- **Accounts start switched off** (`enabled_by_default = False`, remembered in `plugins_known`): an update
  must not start asking everyone to log in. Switched on, the next page asks for the first admin; anyone
  who opens the app before that could make it, like most self-hosted apps on first run.
- **Login**: scrypt hashes (`app/passwords.py`, shared with library passwords), wrong guesses slow down
  per name (a wrong name counts too, so names can't be found by trying). A signed cookie for 30 days;
  changing a password raises the account's version, which logs it out everywhere else. Stored in the
  `accounts` setting: a short list, no table, like the plugin settings.
- **Which libraries an account sees** is the libraries plugin's (`libraries_access` setting); its
  series_filter and LockGuard treat a library the account may not see like a locked one that no password
  opens (it isn't even listed). Its checkboxes go into the accounts page through the `account-row` slot,
  a slot inside another plugin's markup, so neither plugin imports the other.

## Watching the library folders

- **The system reports changes** (`app/scanner/watcher.py`, `watchdog`: inotify, ReadDirectoryChangesW,
  FSEvents), like Jellyfin's real-time monitoring, so nothing is read while the folders are quiet. The
  6-hour full scan stays, for anything the watcher can't see.
- **One series folder at a time, after it goes quiet**: events are gathered per series folder (the
  folder right inside the library folder) and it is scanned `WATCH_DELAY` (10) seconds after its last
  change, so a copy in progress is scanned once, when it's done. Only that folder is scanned
  (`walker.scan_folder`), with the same incremental rules as a full scan; a deleted folder hides its
  series. It takes the scan lock without waiting: during a full scan the folder waits for the next round.
- **Reading isn't a change**: opened/closed-without-writing and attribute events are ignored. Windows
  reports file reads as changes all the same, so a scan after a change doesn't reopen broken books
  (that would be a change again, and so on); full scans still re-check them.
- **Polling where the system reports nothing**: network shares (cifs, nfs) don't hear about changes
  made by other computers, and Docker Desktop's Windows folders (9p) report nothing (tried in WSL). On
  Linux, `/proc/self/mountinfo` tells the file system of each library folder; those are checked every
  30 seconds, as is a folder the system can't watch (inotify's limit). `WATCH_FOLDERS=poll` checks every
  folder that way, `0` turns watching off.
- **A check reads the folders' times, not the files'** (`app/scanner/poller.py`): watchdog's own polling reads
  every file each time, and a library with loose pages has hundreds of thousands, too much for a NAS. Adding,
  removing or renaming a file changes its folder's time; the files of a changed folder are followed for an hour
  after the last change, as a copy can pause. FAT and some cloud mounts don't change a folder's time, so the names
  are compared every 10 minutes, and each time once that found something. A file written over in place is left to
  the full scan. After a check it rests 10 times as long as the check took, 30 seconds to 10 minutes.
- **A checked library that's away is not a deleted one**: the checker is kept and compares when it's back. An
  empty library folder counts as away too, as an unmounted share's folder is empty.
- **The library folders are re-read every minute**, so added, removed and remounted folders are picked
  up without hooks in the API.

## Zip folders (built-in plugin)

The owner asked for it: a library of loose pages had about 475,000 files and 16,000 folders, more than Linux watches.

- **Built in, off by default**, like Optimize: it replaces library files, which needs the scanner's lock and the page
  cache, and those aren't in the SDK.
- **What it finds is the scanner's** (books of the format `folder`), so the page reads no drive.
- **The images stay where they are until they're deleted** (`swap.py`): first the `.cbz` is written and read back, gets
  its name and is saved as the book. So there's a whole copy in plain sight at every moment. An earlier version moved
  them into a hidden folder first, and a power cut or an unmounted share could leave them there for good.
- **A note of each swap is a flushed file**, not a row: the database (`synchronous=NORMAL`) may forget its newest commits
  in a power cut. The commit that moves the book is flushed too. An interrupted swap is finished or undone by what is on
  the drive, whichever keeps a whole copy; while its library isn't there it waits, and when no copy is whole nothing is
  deleted.
- **Zip all zips what was counted**: the list says which folders it has, and the server refuses when they changed.
- **Stop also switches "by itself" off**: it would go on with the same folders a few minutes later.
- **Only folders with nothing else in them**: a cover next to the chapters doesn't make the series' folder a book to zip.
- **By itself only after two looks 10 minutes apart find the same folder**, so a copy in progress isn't zipped.

## Optimize (built-in plugin)

Owner's choices: JPEG XL by default, lossy only; replace the originals once checked, no copy kept;
JPEG pages are converted too.

- **A plugin, off by default** (`enabled_by_default = False`): it's the second thing in the app that
  changes the owner's files (after Delete series), so an update mustn't put a button on every series
  page that does that. It uses the plugin API's own buttons, settings, status line and book badges, so
  it has no markup or script of its own.
- **JPEG XL is fine for the reader**: the reader asks for pages at the screen's width, and those are
  sent as WebP whatever the file holds (and cached), so a JPEG XL page costs ~15 ms more to show once.
  Other comic apps may not read JPEG XL or AVIF; the setting says so and offers WebP.
- **Checked before anything is replaced**: the new book is a hidden `.mvopt-…` file next to the old
  one (scans and the watcher skip dot files). Every converted page is decoded once; the archive is
  read back (`testzip`), and its pages must be the old ones in the old order with the new extension.
  A new extension that would change the natural sort, or two pages that would get the same name
  (`001.png` and `001.jpg`), keep the page or the book as it is.
- **Swapped under the scanner's lock, and the book row updated at once** (path, size, mtime): the next
  scan sees an unchanged book, so the row and everything keyed by it stay: progress, manual numbers,
  plugins' page data (same pages, same order). Before swapping it checks the old file's size and
  mtime against what was converted; a file changed meanwhile is left alone.
- **A page must get 10% smaller** or it stays: no quality lost for a few bytes. On JPEGs saved at very
  high quality (official releases, ~97), *High* (JPEG XL 92) often stays under that, so most pages are
  kept; *Normal* gets them to ~73%.
- **The new file looks like the old one**: EXIF rotation is applied, a colour profile (Adobe RGB, CMYK)
  is converted to sRGB (a profile that can't be read keeps the page), unused alpha is dropped, and a
  page is made grey only when every pixel is grey (checked at full size: a thumbnail averages a small
  coloured title away).
- **A folder book's pages are swapped one by one**: new page in, old one out; an old page that can't be
  removed takes its new one out again, so no page is ever there twice, and the row is updated to what
  was swapped.
- **Read-only, no permission and a full drive aren't remembered** as a book's result (`Blocked`): the
  series stops there, and the books are tried again once that's fixed. Optimize all leaves out library
  folders that can't be written and says why.
- **The queue is changed under one lock, read fresh each time**, by the worker and the buttons alike.
  A button that finds the worker still running (finishing, stopping, or an old plugin object after
  Reload plugins) leaves a note, and the worker starts a new one for the plugin that is on now.
- **RAR and 7z become `.cbz`** (nothing writes them), keeping the book's row; the old file is deleted
  only once the new one is in place, and if that fails the new one goes, so a book is never there twice.
- **Conversion runs without the scanner's lock** (minutes per book); only the swap holds it, waiting
  for a full scan to finish rather than refusing.
- **One worker, half the CPU cores for the encoder**, so reading stays smooth on a NAS. The queue is a
  setting (`optimize_queue`), so "Optimize all" carries on after a restart. Per book, what happened
  is kept as the plugin's series data at the file's size and mtime: a done book (or one with nothing
  to convert) isn't tried again until its file changes; a failed one is retried by "Optimize this
  series", not by "Optimize all".
- **One notification per press of a button** (#638), not per series. Next to the queue there's a job for each
  (`optimize_jobs`: its series that aren't done, the books, bytes and failures so far), changed in the same step as
  the queue, so it survives a restart too. A series can be in two jobs (its own button and Optimize all) and counts
  in both. Stop drops the jobs with the queue, so nothing is sent.
- **A series in a locked library isn't named in the notification** ("A series is optimized: …"), also when it was unlocked
  as the button was pressed: the inbox shows without the password. A library's own name is shown, as its tab is.
- **A series that only waits as part of Optimize all keeps its button**: pressing it puts the series first. "Waiting to
  optimize" is for one whose button was pressed. While a series is being worked on, its button says so whoever started it.
- **"One library" is what the app calls a library** (a Shelf), not a scanned folder: a series moved by hand goes with the
  library it shows in. Without the Libraries plugin there's one list, so no picker.

## Design refresh: two themes, icons, motion

- **Two full themes from the same tokens** (`css/tokens.css`): dark stays the default, light has its
  own accent (deeper, readable as text on white), state colours and softer shadows. `color-scheme`
  follows the theme, so native lists, scrollbars and date fields match. New tokens: `--accent-soft`,
  `--hover`, `--glass`, `--shadow-sm` / `--shadow` / `--shadow-lg`, `--backdrop`, `--radius-pill`,
  `--ease`. `--accent-text` is dark in the dark theme (the coral is light) and white in the light one.
- **Theme setting gets "Match device"** (`theme: auto`), and **the top bar has a sun/moon button**.
  The setting is the app's (admins, everyone gets it); the button is this device's own choice
  (`localStorage "theme"`), so a phone can be dark while the desktop is light, and people who aren't
  admins can pick too. Tapping the button back to what the app's theme gives, or choosing a theme in
  Settings on that device, ends the device's own choice, so it follows the app (and the OS) again.
  `<html data-theme>` is always `dark` or `light` (`applyTheme()` in `common.js`), so custom.css
  rules for `[data-theme="light"]` keep working. An inline script in `<head>` sets the theme used
  last before the first paint (no flash).
- **Later: the sun/moon button left the top bar.** You pick a theme once, so it took room in the bar
  for nothing. The theme moved to Settings → Display only, and became each person's own setting
  (like Settings → Reader, starting from the owner's): people who aren't admins see the Display page
  with just that row. Per-device choices went with the button (the old `localStorage "theme"` is
  cleared, or it would win over the setting with no way to change it); "Match device" covers a
  phone in dark and a desktop in light.
- **One SVG sprite for icons** at the top of `index.html` (`<symbol id="i-…">`, line icons on a 24
  grid), used as `<svg class="ic"><use href="#i-star"/></svg>` or `icon("star")` in scripts. It
  replaces the emoji and text symbols (they looked different on every device and sat off-centre).
  No icon font, no extra request, and they take the text colour. Settings menu icons are sprite names;
  a plugin may still give any character (`navIcon()` shows it as text). The reader keeps its own.
- **Motion is short and only when something appears**: a page fades in, a sheet slides up (a dialog
  grows in on desktop), menus open from their corner, the theme change fades, a favorite's star
  bounces. All of it is CSS (`@keyframes` in `base.css`), and "reduce motion" on the device switches
  it off in one rule.
- **Checkboxes that switch something on are drawn as switches** (a settings row, a plugin row); other
  checkboxes are a rounded box. Both are the real `<input type="checkbox">`, restyled.
- **Bars are see-through** (`--glass` with a backdrop blur), covers have a hairline so white covers
  don't melt into the light page, and the bottom navigation marks the current page with a pill.

## Desktop reader, fullscreen, the controls' auto-hide (issue #80)

- **The wheel scrolls, it doesn't zoom.** A page taller than the window (fit width, original size,
  zoomed) scrolls; at its end the wheel turns the page. A spin of the wheel (events less than
  250 ms apart, a touchpad swipe with its momentum too) either scrolls or turns, never both: the page
  stops at its end, and the next spin turns it. So it can't fly through a chapter, and you never miss
  the bottom of a page. Scrolling back up shows the previous page from its bottom. A page that fits
  turns at once. Ctrl + wheel zooms (a touchpad pinch arrives as Ctrl + wheel). Zoomed in, the wheel
  only moves the page, like taps then don't turn it.
- **A page taller than the window starts at its top**, on phones too (it used to open at its middle).
  Leaving a zoom, or a swipe that snaps back, keeps the place instead of jumping to the middle.
- **Keys:** ← → turn; ↓ ↑, Page Down/Up and Space / Shift + Space go down a page by a step, then on
  to the next (a held key stops at the end of a page); Home/End; F fullscreen. Vertical mode gets the
  scrolling keys too. Keys go to a focused slider or dropdown, not to the page as well.
- **On a computer back and fullscreen are in the top corners**, not stacked over the card by the
  thumb; the mouse at the top edge brings the controls up like the bottom edge, and the pointer hides
  when it rests while reading. Dragging and click zones stay. Two-page spreads are left for later:
  they need the overlays, zoom and the page count to work on two pictures at once.
- **The controls go away when you read on:** turning the page hides them (not while the drawer is
  open or they're in use), and a tap in the middle while they're up hides them instead of opening
  the drawer again. The 5 seconds stay the default: with these two, the timer only matters when you
  leave them up and do nothing.
- **Fullscreen comes back after the phone took it**: when it ends while the page is hidden (locked,
  another app) or just as it comes back (browsers send that event late), the next tap goes fullscreen
  again; browsers allow fullscreen only on a tap. Leaving it yourself (Esc, the back gesture, the
  button) is kept. Going to the next chapter stays fullscreen (the reader isn't closed in between).

## Plugin tools on the page being read (Plugin API 12)

For Manga Translate's editor (change the text, move and style boxes, read text that was missed).

- **The editor is the plugin's, not the reader's.** The reader only gives a plugin's script what it
  can't know itself: a `book_actions` button it may handle in the page (the `book-action` event; a
  handler that returns `true` keeps the server out of it), what is being read
  (`MangaVibe.reader.where()`), and a way to draw the overlays again (`MangaVibe.reader.redraw()`).
  Before, the plugin had to find these in the reader's markup, which can change in any version.
- **No button without the plugin.** The button is one of the plugin's `book_actions`, so it's in the
  plugin's panel of the reading options only while that plugin is installed and switched on. The
  reader has no edit button of its own.
- **Not an `Action` field** (e.g. `client=True`): an older MangaVibe would refuse the unknown
  argument and the plugin wouldn't load. With the event, the same plugin file runs on both: where
  nobody handles the button, `run_book_action` gets it as before.

## Remote control: an MCP server (Plugin API 13, issue #192)

So an assistant, and later a voice through the Manga Accessibility plugin, can use the whole app.

- **A plugin of its own, off by default** ("Remote control (MCP)", the `mcp/` folder plugin in
  [manga-vibe-mcp](https://github.com/ivokolarov0/manga-vibe-mcp)): it's a new way into the app, so
  installing it mustn't open it. It first came built in (`app/plugins/builtin/mcp/`, 2.17.0) and was
  moved to its own repo right after, like the other optional plugins: most people won't use it, it
  shouldn't sit in every install as an extra way in, and it can be released on its own pace. What it
  needs from the app stays here as Plugin API 13 (`McpTool`, `run_mcp_tool()`, `find_user()`,
  `users.SCOPE_KEY`, `MangaVibe.screenCommand()`, the reader API, the `mangavibe.internal` scope mark),
  so saved searches and libraries keep their tools, with app-side tests in `tests/test_plugin_api13.py`.
  **After updating from 2.17.0** the plugin is gone (`MOVED` in app/plugins/__init__.py): its id is
  forgotten from `plugins_known` and added to `plugins_disabled`, so installing it later starts it off
  like a new plugin and old keys don't work again until the owner switches it on; whoever had it on is
  told in Settings → Plugins where it went (`plugins_moved`), until it's installed. The keys stay in
  the settings, for when it is. The paths below (`protocol.py`, `screens.py`...)
  are in that repo. The owner switches it on; then everyone makes
  their own keys in Settings → Remote control (a page every account sees).
- **Two kinds of tools.** *Data* tools (search, filters, a series, Continue, settings, marking read)
  answer from the server, so they work with no screen open. *Screen* tools act on an app the person
  has open: navigate, turn pages, press buttons, say what is shown.
- **Data tools call the app's own API**, as an ASGI request through the whole app (every middleware,
  so the plugins' guards too), as the key's person. Not the route functions directly: those take
  FastAPI dependencies, and calling them would skip LockGuard and `series_filter`. This way a tool can
  never do more than the person could in the app: owner-only settings stay owner-only, a locked
  library stays locked (the unlock is a browser cookie, which an assistant doesn't have). The calls
  are marked so `RememberAddress` doesn't take their made-up host as the app's address. `api_request`
  opens the rest of the API the same way, for anything without a tool of its own.
- **Screens poll for commands** (long polling: each open page asks, and waits up to 25 seconds;
  `screens.py`). Not a WebSocket: uvicorn has no WebSocket library in the image, and an extra
  dependency for this isn't worth it. Not an event stream: a poll is a plain request that gets through
  every proxy and the Android WebView, and a page that goes away just stops asking. Kept in memory:
  MangaVibe is one process. State changes (shown, touched, moved to another page) are sent at once on
  their own, so the poll is never cut short; a cut poll could lose a command handed to it.
- **Which screen**: the one asked for (its id or a part of its name), else the person's screen that is
  shown and was touched last. Only their own screens: with accounts, each person's are apart.
- **Generic over specific for the UI.** `screen_describe` lists the controls the page shows (in the
  dialog or sheet on top, or the reader's open panel, else the page) with their accessible names and
  state, each with a ref; `screen_press` / `screen_fill` / `screen_key` use them. That reaches every
  button, including plugins' and future ones, the way a screen reader does, so voice control can't
  fall behind. Specific tools are added where saying it is easier (navigate, the library's filters, the
  reader's page and book); the reader got a small API for them (`MangaVibe.reader.state/step/goTo...`),
  doing what its buttons do. A test checks that the tools' filters, sorts and settings match the page's.
- **Keys, not the login.** An MCP client has no cookie, and a person's password shouldn't sit in a
  config file. A key is `mvk_<user id>_<secret>`; only its SHA-256 is kept (the secret is random, so a
  slow hash adds nothing), in the person's own `mcp_keys` setting, so deleting an account deletes its
  keys (`users.forget`). A key is checked by the plugin's middleware, which runs before the accounts
  plugin's; it puts the user in the request's scope (`users.SCOPE_KEY`), and AccountsGuard takes a
  user found there instead of asking for a login. Only server code can put it there.
- **Who a key belongs to** is asked of the plugins (`find_user`, Plugin API 13), so the MCP plugin
  doesn't import the accounts plugin. Without accounts only the owner (1) exists: a key made by
  someone else while accounts were on stops working when they're switched off.
- **The protocol is written out** (`protocol.py`, ~100 lines): JSON-RPC over Streamable HTTP,
  stateless, answers as JSON (no stream, no sessions). The `mcp` package would bring its own
  dependencies for a handful of methods. `/mcp` is the address (short, to type into a client); the
  middleware hands it to the plugin's own route. Calls with an `Origin` from another site are refused,
  as the spec asks (else any web page could drive the app from someone's browser). The key may also
  come as `?key=` for clients that can't set headers.
- **Plugins add tools** both ways: `mcp_tools` + `run_mcp_tool()` on the server, and
  `MangaVibe.screenCommand()` in the page (offered while a screen with the plugin is open). Not an
  `Action` field: a new class (`McpTool`) an older MangaVibe doesn't import would stop the plugin
  loading, so plugins that want to run on both import it inside a `try`. Saved searches and libraries
  have tools of their own as examples.
- **Settings changed by an assistant show at once** on the person's open screens (a command with no
  answer wanted, `MangaVibe.reloadSettings()`), and series changes make them reload their lists.
- **Not done here**: Claude's website and phone app connect from Anthropic's servers, which can't reach
  a server at home, so they need a public HTTPS address and OAuth; MangaVibe stays off the internet.
  The voice part is the accessibility plugin's (a follow-up there).

## The app as a hub (issue #202)

The owner shouldn't be stuck with a part of the app they don't like: the library page, the series
page, the cards, the filters, a Settings section. So MangaVibe becomes a **hub**: a small core, and
plugins that together make the app, each of which can be switched off and replaced. Until now plugins
could only *add* (slots, hooks, events); this adds *replacing*. It's done in steps (#203–#211), each a
Plugin API version, and the app works after every one.

- **The core keeps** only what no plugin can safely do, or what every plugin shares: the plugin
  manager, **Settings → Plugins and safe mode** (so a broken plugin can never lock the owner out), the
  data (series, books, progress, users, plugin storage), file access, the HTTP server and events, the
  page shell (routing, slots, `window.MangaVibe`), and the jobs with their contracts and tests.
- **Built-in plugins aren't special** (#209): they'll use only the public SDK, so a replacement can
  always do what they do. **Views own markup, not logic** (#205–#207): loading, saving progress,
  marking read, deleting are SDK calls, so a replacement can look different but can't lose data.
- **Reading status stays in the core** (#210): it's worked out in SQL and in Python, which must agree.

### Jobs (Plugin API 15, issue #203)

- **A job is a part of the app** a plugin does: `provides = {"library-query": 1}`, the number being
  the version of the job's contract. `requires` names the jobs it needs another plugin to do. The jobs
  are listed in `app/contracts/` and added there as parts of the app become plugins (none in this step:
  it only adds the framework).
- **Exclusive jobs, one plugin at a time.** Switching one on switches the other off, after the other's
  `can_switch_off()` agrees (libraries with a password can't be replaced silently). Settings asks
  first ("This replaces …"). Two on anyway (switched by hand in an older version): the one the owner
  picked last wins (`jobs_chosen`), else one of the owner's own over a built-in, and the other is
  switched off when the plugins load.
- **A new plugin for a job already done starts off**, so installing a replacement never takes over by
  itself; the owner picks it. A fresh install gets the built-in one (new built-ins are settled first).
- **Required jobs** can't be left undone: switching off the only plugin doing one is refused (409),
  so the way to change it is to switch on the replacement.
- **Blocked, not switched off.** A plugin that can't run (a job or contract version this MangaVibe
  doesn't have, a need no running plugin meets) stays switched on but is left out of `enabled()`, like
  a switched-off one, with the reason in Settings. It starts by itself once the reason is gone (e.g.
  the plugin it needs is switched on). Blocking is worked out again whenever the plugins, switches or
  jobs change, from a cheap key, so code that changes `disabled` directly (tests) stays right. A need
  is met only by the same contract version: v2 of a job may give something else than v1.
- **Switching returns what started and stopped** (the plugin, the one it replaced, the ones whose
  need is met now), so the page adds and takes out their markup without reloading, and each newly
  running plugin gets `on_start`.
- **Safe mode is `/?safe=1`**: the page is put together with the built-in plugins only (markup,
  scripts and styles), with a bar on every page. The server keeps running every plugin: what breaks
  the app in practice is a page that won't draw, and this is enough to reach Settings → Plugins and
  switch the culprit off. The page always links `/custom.css`; the safe page sets a session cookie that
  `/custom.css` reads (plugin CSS and custom.css are left out), and the normal page clears it.

### The page from Jinja templates (issue #213)

- **Jinja2, on the server only.** The page was one 1600-line `index.html` with `<!-- part:x -->` and
  `<!-- slot:x -->` comments replaced as strings. Replacing a view (#205) needs blocks, includes and
  pieces with arguments; Jinja is Python's Blade (`extends`, `block`, `include`, macros), Starlette
  knows it, and it's one small dependency. No template engine in the browser (Handlebars and the
  like): Alpine already draws there, a second one would be two ways to do the same thing.
- **No clash with Alpine**: Alpine uses `x-text` and `:attr`, never `{{ }}` (the markup had none), so
  in a template `{{ }}` is always Jinja.
- **Split by what will be replaced**: `page.html` includes `shell/`, `views/` (one per view),
  `settings/` (one per section), `sheets/`, `dialogs/`; its regions are `{% block %}`s. The two parts
  became macros in `ui/macros.html` (`setting_rows(rows)` takes the list, so the three copies of the
  `<template x-for>` around it went too).
- **Slots are a function**, `slot("name")`: a name not in `SLOTS` is an error, so a typo fails the page
  and its test instead of leaving a slot nobody fills. A plugin's own markup isn't a template (its
  `{{` stays text, and a plugin can't run code in the page's templates through it); a slot it holds for
  others stays a `<!-- slot:x -->` comment, filled one level deep as before.
- **Strict**: autoescape on (plugin markup goes in as `Markup`), `StrictUndefined`, a test that every
  template is used. Compiled once, reloaded when a file's time changes.
- **The same page**: the rendered page was compared with the old one with every built-in plugin on;
  apart from comments and line breaks it's identical. Plugin templates (a view plugin extending a
  built-in view and changing one block) come with the views, #205, since which plugin's template is
  used depends on which plugin does the view's job.

### Library filters and sorting as a plugin (Plugin API 16, issue #204)

- **The first job, `library-query`**: exclusive and required. The filters and sorts lived in four
  places that had to agree (the SQL in filters.py, the sorts in `list_series()`, the lists in app.js,
  and a copy of the parameters in saved searches). Now there's one: the built-in plugin's
  `query_schema()`, and everything else reads it (`GET /api/library/schema`).
- **The schema is data, the UI draws it by kind** (choice, tags, length, toggle, letter, text). A
  plugin adding a `choice` gets its group, chips and saved searches with no markup; the kinds with a UI
  of their own (tags, length, letter) show only when the plugin has them. A whole UI of its own is the
  views' business (#205).
- **The plugin gets a `ListQuery`, not the request's query.** The core builds what may be seen
  (missing series, other plugins' `series_filter`, the library), and applies it again after the plugin,
  so a filter plugin can't show a locked library's series even if it builds a new query. The core adds
  the last sorts (title, id) so paging stays stable whatever the plugin sorts by.
- **The reading counts are joined by the core, after the plugin** (`lq.reading()` only makes the
  subquery). Joining inside the plugin was easy to get wrong: `lq.query = lq.query.filter(
  lq.reading_status() ...)` looks up `.filter` on the query before the join, and loses it (a cartesian
  product, caught by running the tests with SQLAlchemy warnings as errors).
- **Falling back**: a plugin that fails with anything but an `HTTPException` is logged and the built-in
  one is asked instead (`manager.doing(job)`), the first use of the hub's fallback rule.
- **Numbers**: FastAPI used to refuse a bad `year_min` (422); the plugin reads raw query parameters, so
  `number()` refuses them the same way. `year_min`, `year_max`, `score_min` of 0 still mean no limit.
- **Saved searches `requires` the job** and keeps the parameters its plugin names, so a replacement's
  own filters are saved too.
- **Contract tests** (`tests/contracts/`) run through the app's API against every plugin doing the
  job: the built-in one and the example that extends it. Remote control (manga-vibe-mcp) still has a
  copy of the built-in filters and sorts; its test now compares with the built-in plugin. It could read
  `GET /api/library/schema` instead, and then follow a replacement too. (It does from v1.1.0,
  manga-vibe-mcp#2, keeping the copies for older MangaVibe.)

### Views a plugin can replace, starting with the cards (Plugin API 17, issue #205)

- **A view is a template in the plugin's `templates/` folder**, not markup in a Python string (the issue
  first said `views = {"card": markup}`). With #213's Jinja templates, a view plugin can extend the
  built-in view and change one block, which is what most people want ("the same card, without the
  line under the title"). A folder plugin's `templates/` is reachable as `@<plugin id>/<path>`.
- **`{{ view("card", layout=...) }}`, a function, not a template name the loader swaps.** Which plugin
  draws a view depends on the switches and on safe mode; a loader that gave different files for the
  same name would fight Jinja's template cache. The function picks the plugin and renders
  `@<id>/views/card.html`, a name that always means the same file.
- **The page keeps the card's link**, the view is what's inside it: the link opens the series and does
  multi-select (pointer handlers, `aria-pressed`), which a card plugin shouldn't have to copy or could
  break. `layout` is `library` or `continue`; grid and list are one markup and CSS, as before.
- **Failing safe**: the view is rendered on its own, inside try; a missing template or an error falls
  back to the built-in plugin's and is logged, so a broken card never breaks the page. Settings shows it
  too (`warnings`), worked out by rendering the plugin's view alone, with a slot() that notes which
  slots it used: that's also how a missing `card-badges` is found, without loading the page.
- **Reload on switch**: views are drawn when the page is put together, inside Alpine `x-for` templates,
  so switching a view plugin reloads the page instead of swapping markup in place.
- **`MangaVibe.ui`**: the helpers the built-in card used from app.js (`cardSub`, the "Updated…" line)
  and the ones the next views will need, as public names. The built-in card uses only those.

### The series page as a view (Plugin API 18, issue #206)

- **The logic moved out first.** `seriesView()` mixed loading, actions and display. Now
  `MangaVibe.series` (an Alpine store, `seriesController()` in app.js) has the data and every action, and
  loads what the route shows by itself (an `Alpine.effect` on the route, and `onDataChanged()`). A page of
  one's own can't get marking read or deleting a folder wrong: it calls them.
- **Actions return, they don't open things.** What's on screen (the ⋯ menu, dialogs, "show more", the
  number form) is the view's: `deleteInfo()` then `delete()`, `numbersForm()` then `saveNumbers()` (true
  when saved), so a view decides how to ask and show.
- **The built-in page is a plugin with a script**: its markup and `seriesPage()`, which uses only
  `window.MangaVibe`. Its names are the old component's, read through to `MangaVibe.series`, so the
  markup barely changed.
- **The built-in view plugins' scripts are always loaded**, on or off (and served): their view is the
  fallback, and a page that extends theirs uses their component. Tracking which plugin drew a view and
  loading only its script was tried first; it missed the extending case.
- **Blocks** (`head`, `about`, `details`, `side`, `tags`, `books`) so a page can change one part. A block
  left out with a slot in it (e.g. `books` holds `book-row`) is reported like any missing slot.
- **Checked in Firefox** (Playwright): loading, favorite, read/unread, reading mode, the Files tab's
  number form, the delete dialog and moving to another series, with the built-in page and with a page
  that extends it while the built-in plugin is off.

### The library page and Continue reading as views (Plugin API 19, issue #207)

- **`MangaVibe.library` and `MangaVibe.continue`**: `library()` and `continueView()` became stores, as the
  series page did. Watching outside a component needed a small `watchValue()` (an `Alpine.effect` that
  only calls back on a change); the sentinel the endless scroll watches is the view's element, handed over
  with `watchEnd(el)`, and the scroll after a page change uses the page's own section.
- **Two plugins, not one**: one plugin doing both jobs would be switched off whole when someone replaces
  only Continue, leaving the library page's job to the fallback.
- **The card links are macros the page gives** (`library_card()`, `continue_card()`): a library page can
  lay the grid out its own way but can't break multi-select (hold, shift-click, the click after a hold),
  and the card is always the card view's.
- **`MangaVibe.bind(store)`**: the built-in library page's component is just the store's names. Plugins'
  markup in `select-menu` and `library-end` was written against those names (`bulk()`, `selCount`,
  `selMenu`), so a page that binds the store keeps them working. Functions are bound to the store, so
  `this` is right whoever calls them.
- **Checked in Firefox** (Playwright): all series load, the quick buttons, chips and Clear all, the list
  view, hold to select (without opening the series), tap and Select all, a bulk action, numbered pages,
  Libraries' Move dialog from the select menu, and Continue reading.

### Dialogs, the top bar and Settings' sections (Plugin API 20, issue #208)

- **The dialogs' logic stays in the core** as the components `editSeries()` and `fixMatch()`; the
  markup is the plugins'. They're one-off forms nothing else reads, so a store (as for the pages) would add
  nothing: a dialog of one's own uses the same component, and its saving and matching are the app's.
- **The top bar must keep the Settings button**: a view can now have *parts*, markup the page gives and the
  view must draw (`settings_link()`). Leaving one out isn't only a warning, the built-in view is drawn
  instead: a top bar without Settings would leave the owner no way to Settings → Plugins (except safe mode).
- **Settings' sections are optional views**: nothing is drawn while no plugin does the job, instead of
  falling back to the built-in one, so switching a section off takes it away. Their menu entries come from
  the server, the running plugins' `settings_pages` in the page (`MV_SETTINGS_PAGES`), not from the plugins'
  scripts: a built-in section plugin's script would be loaded even while it's off (built-in view scripts
  always are), and would add its entry back.
- **One plugin per section**, five classes in one package: one plugin for all of them would be switched
  off whole when someone replaces only Display.
- **Settings -> Plugins, a plugin's page and Needs attention stay in the core.** Needs attention as a job
  plugins can add lists to is #219.
- **Switching a plugin for any job the page draws reloads it** (`page_jobs` in `GET /api/plugins`).
- **Checked in Firefox** (Playwright): the menu in its order, every section, a setting saved, switching
  Updates off in Settings -> Plugins (gone after the reload), the Edit dialog saving, Fix match with its
  sources, and the search box.

### Needs attention lists as a shared job (Plugin API 21, issue #219)

- **A shared job**, `attention:list`: any number of plugins add lists. The app's six are the built-in
  "Needs attention" plugin's, with the same row keys, so what the owner ignored stays ignored after the
  update. The core keeps what every list shares: ignoring, "Show ignored", the counts and the frame.
- **The core asks per list** (`attention_rows(ctx, key, request)`), not one call for everything: a list
  that fails is logged and empty, the others still show. The built-in lists lost the one big pass that
  shared its queries; each is still only the flagged rows, and the badge (asked every minute) has
  `attention_count()`, which loads only ids and keys, as before.
- **Ignoring looks the row up** instead of telling the series from the key's shape (`err:<book>` →
  its series): a plugin's keys can be anything, and a row the request can see is exactly one it may
  ignore, so a locked library's rows can't be ignored (403, as before). The page sends the list, so only
  that one is worked out.
- **The menu and the help come from the server** (`MV_ATTENTION_LISTS` in the page), like Settings' pages;
  the red counts follow each list's `alert` instead of a list in app.js.
- **Each list's markup is its plugin's template** (or a plain one), drawn into the core's frame under
  `x-if="kind === '<key>'"`; the list key is a plain name, so it's safe in the attribute.
- **A taken key is left out**, first come first served: a plugin can't replace a built-in list by its key
  (it replaces the built-in plugin by switching it off, then its key is free).
- **Checked in Firefox** (Playwright): every list in the menu with the right red counts, each list's rows,
  a plugin's list in the plain template, and ignoring and restoring a row.

### Built-in plugins use only the public SDK; saved searches are the job's (Plugin API 22, issue #209)

- **The SDK is a module of names, `app.plugins.sdk`**, re-exporting the rows, settings, password hashing,
  the parser's sort, the reading modes, title display and the metadata helpers from where they live. The
  built-ins import those from it, so the app can move its insides while the names stay. Not wrappers on
  `ctx` for everything: `get_setting(db, key)` etc. are already plain functions, and a second way to do
  the same would only be more to keep.
- **A test walks `app/plugins/builtin/`** (AST imports) and fails on anything outside the SDK and the
  plugin's own package. What remains is listed with its reason and the list must stay exact, so it only
  shrinks: the Optimize plugin rewrites library files (scanner lock, archives, cached pages), and the
  libraries plugin's env setting and command line. Their scripts are checked for the app's page globals
  (`api`, `toast`...): none, they already used `window.MangaVibe`.
- **Saved searches are the `saved-searches` job's data** (shared job), in `jobs:saved-searches`, moved
  there by migration 18 for the owner and every account, so a replacement plugin sees everyone's lists.
  Libraries' assignments stay the libraries plugin's: libraries aren't a replaceable job yet.
- **Deprecation rule**: a name leaves the SDK only after one minor version of warning.

### The parser, the matcher and book labels as server jobs (Plugin API 23, issue #210)

- **Three jobs, each a built-in plugin with the code that was in the core**: `scanner:parser`
  ("File name parser"), `metadata:matcher` ("Title matcher") and `book:label` ("Book labels"). The core's
  `parse()`, `matcher.clean_query/score/pick` and `book_label()` keep their names and ask the plugin
  doing the job (`ask_job()` in `app/plugins`), so the scanner, the metadata service and the lists didn't
  change, and every existing test passes as it was.
- **Plain functions, not `ctx` hooks**: they're asked per book and per result (a scan parses thousands of
  names, a list labels every book). Going through the plugin costs about 13 µs a call.
- **A broken replacement falls back to the built-in one** (logged once per plugin and hook), even when
  the built-in plugin is off, as for the views. Only `book:label` can be left with nobody doing it: then
  books are called by their file names.
- **The order of a series' books stays the core's** (`Parsed.sort_key`, revisions, duplicates): it's
  what the owner's own numbers and hiding work on. A parser only gives the numbers.
- **Switching the parser reads the numbers again** at the next library scan: the scan remembers which
  plugin and version read each library (`jobs:scanner:parser-used`). Only the names are read again, not
  the files, and the book rows stay, so progress and page data are kept. The first scan after this update
  only remembers the parser.
- **Reading status stays in the core**: it's worked out both in SQL and in Python, and they must agree.

### The image reader as a plugin (Plugin API 24, issue #211)

- **`reader.js` is the reader host now; the built-in "Image reader" plugin draws the pages.** The split
  follows what other plugins depend on: the host keeps the bars and the reading options, progress, the end
  card, overlays, plugin buttons, read aloud, fullscreen and the Android keys, so a translator or read
  aloud works whoever draws the pages. The plugin has the paged and vertical drawing, zoom and pan,
  gestures, the wheel and keys, the fit, the zoom lock and the page look, moved over unchanged.
- **Registered like a reader of its own** (`registerReader(id, "images", …)`, Plugin API 14), with what
  the host needs on top: `pageBox()` for overlays, `modes`, `key()`/`wheel()`, and its options in the drawer
  (`drawer()`/`bindDrawer()`). `setMode` stays the host's (it sets the series' mode and opens the book
  again), so the reader only says which modes it draws; with one, the mode switch is hidden.
- **Overlays follow an element, not a mode.** Before, paged mode copied the image's transform and vertical
  mode put a layer in each page box. Now the host does the first for any page element the reader names,
  which covers both (and a replacement) without the reader knowing about overlays.
- **The drawer's rows come after the reader opens**, so they show its settings; the reader's rows sit in a
  `display: contents` wrapper, so the drawer's layout (and the phone order) is as before.
- **The built-in reader's script is always in the page** (like the built-in views) and the book lists
  who draws it (`image_readers`): when the plugin doing the job fails to open, the built-in one does,
  even switched off.
- **Its styles stay in reader.css**: plugin CSS is unlayered (it's for overriding), and the pages' rules
  belong in the reader's layer. The fit classes moved from `#reader` to the pages' area.
- **No browser tests in the suite** (it has no browser): the contract test checks the server side and the
  script's registration; the reader was clicked through in Firefox with Playwright (paged, vertical, zoom
  with an overlay, the drawer, the end card, `MangaVibe.reader.*`, a replacement reader and a broken one).

### AniList recommendations as a built-in plugin (Plugin API 26, issue #244)

- **A built-in plugin, not core**: `app/plugins/builtin/anilist_recommendations/`, using only the SDK. A
  panel in the existing `series-end` slot, filled by its own route, so the series page and its contract
  don't change, and switched off it leaves nothing behind on the page.
- **Asked for after the page shows, not in `series_info()`**: AniList can be slow or down, and the series
  page must not wait for it. The panel fetches `/api/plugins/anilist-recommendations/api/series/<id>`
  and stays hidden while there's nothing (no match, no recommendations, AniList down): no error shown.
- **Kept per series with `set_series_data`**, with an expiry (the "days" setting, a week by default), so
  a series page asks AniList at most once a week. A failure keeps what was saved and asks again after
  15 minutes, not on every view. A lock per series stops two views asking twice. Requests go through
  `ctx.http` (the AniList throttle, 30 a minute) with one retry, so a page view never waits minutes.
  Library and title language are applied when answering, not when saving, so they never go stale.
- **Covers saved on the server by default** ("cache"): the browser then only talks to MangaVibe, covers
  show offline, and AniList's image server sees one request per cover ever. Hotlinking is the setting
  for owners who'd rather not use the disk (a few hundred KB per series). Hotlinked images go with
  `referrerpolicy="no-referrer"`. The cover route only downloads covers the series' saved answer lists,
  and only from `anilist.co` hosts, so it can't be used to fetch anything else.
- **`ctx.cache_dir` (Plugin API 26)**: plugins had nowhere to put files. It's under the data folder's
  `cache`, so it's clearly something that can be thrown away.
- **Series already in the library** (same `anilist_id`, and visible to the person asking) link to their
  page and use their own poster, so a locked library's series never shows up.
- **On by default**: the app already talks to AniList for metadata, and the panel only shows for series
  matched there.

### MangaBaka in the recommendations: "If you liked this" combined, "Readers also like" (no API change)

- **The same plugin, not a second one**: the two sites' lists are merged into one row, which needs both
  in one place. The plugin is renamed *Recommendations* but keeps its id `anilist-recommendations`, so
  its settings, saved answers and covers carry over (and the `anilistRecs()` panel name stays).
- **MangaBaka's public API**: `/v1/series/<id>/similar` (shared tags) and
  `/v1/series/<id>/readers-also-like` (shared library activity), 24 at most each. A series matched on
  MangaBaka uses that id; otherwise `/v1/source/anilist/<id>` or `/v1/source/my-anime-list/<id>` finds
  it, so series matched on AniList get MangaBaka's rows too. Three requests per series, once a week
  by default, through `ctx.http` (MangaBaka's throttle). Kept under its own key (`mb`) with its own
  expiry and failure retry, so one site being down never hides the other's rows.
- **Combined by AniList id**: every MangaBaka entry names its AniList id, so a series both name is one
  row, AniList's, with its gaps (cover, year, kind, titles, ids) filled from MangaBaka's. Shared,
  AniList-only and MangaBaka-only rows take turns. Not "shared first": the sites often share half
  their list (Berserk: 9 of 24), and with "up to 10" MangaBaka's own picks then never showed.
- **Status and what's out on each card**: the status as a pill on the cover's top corner (a coloured
  dot plus the word, so it costs no card height and doesn't rely on colour alone), and "18 vol. ·
  162 ch." as one short line under the kind and year (the full "18 volumes" doesn't fit 120px).
  Merged rows fill a missing count from the other site, which mostly matters for series still coming
  out: AniList leaves their counts empty, MangaBaka counts the chapters so far. A series in the
  library shows its own page's status and totals. AniList's saved answers carry a save version
  (`ANILIST_SAVE`), so older saves without these fields are asked for again on the next view.
- **Readers also like stays its own row**, as on MangaBaka: it's a different signal (what readers own,
  not what's alike), and taking out what the first row shows would often empty it.
- **Library series are found by AniList, MyAnimeList or MangaUpdates id** (MangaBaka gives all three),
  or by a MangaBaka match (`metadata_source`) for a series matched only there, and shown once per row
  even when the two sites name it by different ids; never the series itself.
- **One place builds the rows** (`core.rows()`), for the page and for the cover route: they must agree
  on every row's key, or a card asks for a cover the route can't find.
- **An answer of an unexpected shape counts as the site being down** (`ProviderError`): logged, the
  saved rows kept, asked again after 15 minutes. So a change at MangaBaka empties only its rows,
  never the whole panel with a 500.
- **Older saves outlive a failed refresh**: AniList's answer saved before `ANILIST_SAVE` (its "for" the
  bare id) is never fresh, but while AniList can't be reached it's still shown, not replaced by nothing.
- **Adult**: MangaBaka's `pornographic` rating counts as adult, like the MangaBaka provider's search
  (not `erotica`, which MangaBaka gives to mainstream seinen).
- **Cover keys**: AniList id as before (old saved covers still match), `mb<id>` for series only
  MangaBaka names. The cover route only takes those shapes, only covers the saved answers list, and
  only downloads from `anilist.co` and `mangabaka.dev` hosts.

### Reader: moving the mouse brings up the controls (issue #254)

- **Any real movement over the pages shows the bars** (not the drawer), like the top and bottom edges
  did before; they hide again after `reader_autohide`. Touch and pen are unchanged.
- **8 px from a resting point, not per event**: the pointer has to get 8 px away from where it was
  when the bars last hid, when it last rested (the 2 s after which the pointer hides), or after the
  last movement that counted. A mouse that jitters on its own surface wanders back and forth around
  that point and never gets there, so it doesn't bring the bars or the pointer back while you read.
- **Not while dragging, and not just after the bars hid**: a held button only moves the resting
  point, and for 600 ms after the bars hide (a click that turned the page) a movement doesn't bring
  them back.
- **JS, not CSS**: `:hover` can't tell how far the pointer moved, and the bars are shown by `showUi()`.

### Other languages (issue #263, Plugin API 27)

- **gettext `.po` files** (the owner's choice), not JSON: translators' tools (Poedit, Weblate) read them,
  they carry plural rules, and the English text as the key means a missing translation is just English.
  `messages.pot` is the template; `bg`, `de` and `ja` are the first languages.
- **Read by the app itself** (`app/i18n.py`), no Babel and no compiled `.mo` files: a small reader, one
  less dependency and no build step. Plural rules come from each file's `Plural-Forms`: on the server
  through Python's `gettext.c2py`, in the browser as a function made from the same expression, which is
  checked to hold only `n`, numbers and operators first. A fraction (1.5 seconds) takes the form of 2.
- **One helper everywhere: `t()` and `tn()`**, in Jinja, in Alpine expressions and in scripts, with
  `{name}` placeholders (not `%(name)s`) so the same text works on both sides. `N_()` marks Python texts
  that are translated later. `python -m app.i18n` finds the texts by reading the code, so they must be
  plain strings; it also brings the `.po` files up to date, and a test fails until it has been run.
- **Templates are translated on the server** (the page is drawn per request anyway); texts that change in
  the browser are translated there from the language's texts, which the page carries (`MV_I18N`). So
  changing the language reloads the page instead of swapping texts in place.
- **The language is a personal setting** (`language`: `auto` or a code), like the theme. `auto` takes the
  first language of the browser's `Accept-Language` that the app has, else English.
- **Plugins** ship `i18n/<lang>.po` next to their `__init__.py`. Their texts are added for words the
  app's files don't translate; they can't change the app's own words.
- **Step by step**: this first step has the machinery, the picker, and the top bar, banners, toasts and
  Settings → Display / Reader / Android app translated. The rest of the page moves to `t()` in the next
  steps, then a test that fails on text written straight into a template.
- **Step 2a, the rest of Settings**: Library folders, Metadata, Updates, Plugins, a plugin's page, Needs
  attention, the folder picker, Libraries and Accounts. Jinja's `t()` escapes the translation and fills in
  its placeholders, so markup (a `<code>`, an Alpine-bound `<b>`) can sit inside a translated sentence
  without the translation itself ever being HTML. Plugin markup (not Jinja) uses `th()` for that.
- **Texts that come from the server through the API** (job labels and descriptions, plugin categories, the
  Needs attention lists' labels) are marked `N_()` and translated in the browser with `t()`; the API stays
  language-free. Built-in plugins' names, descriptions and permissions, and the server's error messages,
  are a later step.
- **Step 2b, the library and the series page**: the library page, its filter / sort / letter sheets,
  multi-select, cards, Continue reading, the series page, the Edit and Fix match dialogs, Saved searches,
  AniList recommendations and Settings → Backup. The library-query schema keeps English labels (assistants
  read it too) marked `N_()`; `deriveLib()` translates them once, so the sheets, chips and saved searches
  all show the page's language. A text with a number in it is one translated sentence per unit ("{n}+
  chapters", "Up to {n} volumes") instead of English words joined around the number. Book labels ("Vol 1")
  and errors from the server stay English until the server-texts step.
- **Server texts: every request runs in the person's language** (the `Language` middleware in app/main.py,
  innermost, so the accounts plugin has said who is asking: their setting, else Accept-Language). Then the
  server just calls `t()`: book labels ("Bd. 1 Kap. 1"), error messages, plugins' names, descriptions,
  permissions, settings and buttons in the API, status lines, the reading-mode reason. Not for files
  (pages, thumbnails, posters, static: no words, no extra database read) and not for the server's own calls
  for assistants (`mangavibe.internal`): those keep the app's English words.
- **Error messages are translated on their way out** (one exception handler) instead of at each of ~120
  `raise`: `HTTPException(404, "…")` texts are found by the extractor, which reads Python with `ast` (so
  text split over lines is one msgid, and comments don't count). Messages with values are `t()` with
  placeholders. The client no longer looks at an error's words (Fix match checks the 503 status).
- **Step 3, a test against text written straight in** (tests/test_no_hardcoded_text.py): pattern checks, not
  a full HTML/JS parser. They look where people read text (between tags, the attributes a screen reader or
  a tooltip shows, the Alpine bindings that set text, and toast / confirm / prompt), and count a quoted
  value as text only when it starts with a capital letter or holds two words, so values like 'files' and
  class names pass. Text a script puts into `textContent` or `innerHTML` some other way isn't checked:
  those few places are covered by review and by the reader's markup going through `esc(t(…))`.
- **Step 2c, the reader**: reader.js builds its markup as strings, so every translated text that goes into
  `innerHTML` is escaped (`esc(t(…))`); the image reader (a plugin) uses `MangaVibe.t` and its own
  `escHtml`. Messages only for developers (`console.error`) stay English.

### Languages are a plugin (Plugin API 94)

- **The app is only English**; `bg`, `de` and `ja` moved to manga-vibe-ext-languages. Translating every new text
  three times in every change cost time and tokens, and made the `.po` files conflict between branches, for
  languages the owner doesn't use. Here a text only goes in `messages.pot`, by a command; the plugin catches
  up now and then, and until then a new text is English.
- **`Plugin.languages` says which are languages.** Many plugins ship an `i18n/de.po` with only their own few
  texts: taking every plugin file as a language would offer a German that is almost all English.
- **The language plugin's file stands where the app's own did**: under the owner's words, over the other
  plugins', and its plural rule counts. So nothing changed for the owner's files (#508) or other plugins.
- **A saved language that's gone** (the update without the plugin, or the plugin off) is the browser's or
  English, and counts again when the plugin is there. With only English, Settings → Display → Language says
  where to get more.
- **The plugin's tests don't ask for complete translations**, only that the files can be read and keep their
  placeholders: else every new text in the app would fail them.

### Built-in plugins that move to a repo of their own

- **The Top bar moved too**, as the tenth. Until it has arrived the Sidebar is drawn (the built-in fallback, which
  brings its own stylesheet when it's switched off; safe mode and a broken navigation had it without its look). On an
  install from before the redesign, where it was only the default, it isn't installed and the Sidebar takes over, as
  `NEW_DEFAULTS` meant (`job` in its `MOVED` entry).
- **Accounts, Content limits and Libraries stay built in**: a plugin that moves is missing until its download worked,
  and without these three nobody logs in, a child's account sees everything and locked libraries are open.
- **Nine extras moved out**, each to a `manga-vibe-ext-*` repo with its own releases: features not everyone uses,
  which need only the SDK. Random manga, Collections, Import reading, New books, Recommendations, Reading stats,
  Release calendar, Saved searches and Want to read. Activity log, Offline reading and Optimize stay built in
  (owner's decision). Older sections here that call one of the nine built in, or name its folder, are from before.
- **What's theirs in the core stays**: the `saved-searches` job and its data, the redirects from their old Settings
  addresses, and the new books notification (it links to the library without the New books plugin).
- **The demo still shows them**: demo/build.py installs them from GitHub the way an update does, so building it needs
  the internet.
- **Collections' folder is `manga_collections`**: one called `collections` hides Python's own module from anything
  run in its repo.
- **An update takes nothing away.** Whoever had one on gets it installed by itself (`install_moved()` in
  app/plugin_sources.py, a background thread right after the start). Its id, settings and tables are the same, so
  it carries on where the built-in one stopped. Remote control (MCP) only gave a notice and started off, on
  purpose: it's a way into the app. These aren't.
- **The release is named in `MOVED`**, not "the newest": it's the one this MangaVibe was checked with, and it asks
  for what the built-in plugin was already doing, so there's nothing for the owner to approve. A later release is
  an ordinary update, with new permissions asked for.
- **What still has to move is worked out, not saved** (seen before, on, not there, never arrived): a failed
  download is tried again (after a minute, then 2, 4, ... up to an hour), and so is a backup from before the move
  imported later. Once one has loaded from the plugins folder it's in `plugins_moved_in`, so uninstalling it, or
  deleting its folder, doesn't bring it back.
- **One that was off isn't downloaded**, and a new install starts without them (Get plugins has them).
- **Not stopped by `AUTO_UPDATE=0`**: that turns off looking for updates. This asks GitHub once, only for something
  that was in use, and without it a feature would vanish on a server updated by hand.

### Export and import (issue #262)

- **One .zip**: `manifest.json` (app, file format, schema = migrations the database has had, version,
  date, counts), a copy of `mangavibe.db` made with SQLite's backup API (consistent while the app
  writes), `covers/` (an uploaded poster exists nowhere else) and `custom.css`. The whole database
  rather than a JSON dump of chosen tables: it already holds the library data, every user's progress,
  the accounts and all settings, plugins' included, and its migrations already know how to bring an
  old one up to date. Caches and the manga files stay out; so do plugins installed into
  `/data/plugins` (code, not data: their settings go along, install them again).
- **Versions**: a file whose format or schema is newer than this app is refused ("Update MangaVibe
  first"), checked in the manifest and again in the database itself. An older one is migrated on its
  own copy (`db.migrate()`, the code `init_db()` uses) before anything is replaced.
- **Import replaces everything**, after a confirm. No merge: matching users, series and books between
  two databases by name and path is a feature of its own, and "replace" is what moving or restoring
  needs. The database being replaced is copied to `/data/backups/before-import-<date>.db` first (the
  newest 3 are kept).
- **No restart**: the file's database is copied over the running one with SQLite's backup API and
  the connections are dropped, then plugins are loaded again. A restart only exists in the Docker image
  (`updater.restart()`), not in development or on Android. While it runs, the scanner's lock is held
  and the metadata worker waits (`worker.busy`) and its queue is emptied: their ids would point at
  the other database's series.
- **Books are matched by path.** Every book is marked to be read again (`mtime = -1`), the thumbnail
  and page caches are emptied (kept by book id, which now means other books), this server's
  `LIBRARY_PATHS` are added and a scan starts. Progress of a book that isn't there is kept like any
  missing file's: hidden, removed after 30 days; a library folder that's missing as a whole is left
  alone, so it can be mounted and scanned.
- **Tokens are left out by default** (the GitHub token and plugin settings marked `secret`; the copy
  is VACUUMed so they aren't left in free pages). "Include tokens" puts them in. Password hashes
  (accounts, locked libraries) and the keys that sign logins always go along: without them nobody
  could log in after an import.
- **A page of the core's** (Settings → Backup, like Plugins), not a plugin's section: restoring has to
  work whatever the plugins do. Admins only. Export is a plain download link; import sends the file as
  the request body (not a form), written straight to the data volume.

### Automatic backups (issue #594)

- **No scheduler or cron library:** a thread looks at the clock every 20 seconds, and `app/schedule.py` (a small cron
  parser too) works out what's due from the last try, which is saved. So a restart changes nothing, a sleeping
  computer catches up, and any number of missed times make one backup.
- **The server's time zone, also when the clocks change:** a skipped time comes as much later as the clocks moved,
  one that comes twice counts once. A cron expression that runs every hour skips the repeated hour.
- **File names in UTC** (`mangavibe-auto-<date>-<time>Z.zip`): their order stays right. Age comes from the name, not
  the file's date, which copying changes. Only such names are ever listed, sent or deleted.
- **A backup counts only once it's whole:** written as `.tmp`, the database and every byte of the zip checked, then
  renamed. "The newest that works" is a quick look at each file's manifest; when none can be read, nothing is deleted
  (the folder may be on a share that's having trouble).
- **A failure waits for the next time** and stops the clean-up until a backup works. The admins get one notification
  (Problems), taken back by the next backup that works.
- **A backup that was made is told too**, in a category of its own (Backups), so it can be muted without missing the
  failures. Good or bad news, there's one notification: each replaces the one before, or a daily backup would fill
  the inbox.
- **An import forgets the last try** in the file, or restoring an old backup would make a new one at once. This
  server's clean-up rules stay too: the file's could delete its backups without anyone being asked. An export and an
  import never run together (a lock).
- **A try is noted before it starts**, so a backup that takes the server down (out of memory) isn't due again after
  every restart; the next start tells the admins it was interrupted and removes the half-done copies.
- **The folder is `/data/backups`, not a setting (yet):** the page says it's the same disk as the data.

### Random manga (Plugin API 28, issue #275)

- **A plugin, not core**: built in at first, now
  [manga-vibe-ext-random-manga](https://github.com/ivokolarov0/manga-vibe-ext-random-manga) (see
  [Built-in plugins that move](#built-in-plugins-that-move-to-a-repo-of-their-own)), using only the SDK and the query
  API. Buttons in the existing `library-tools`, `nav-items` and `series-actions` slots; switched off,
  nothing is left on the page.
- **Picked on the server**, with `ORDER BY random()` over the same series the library grid starts from
  (not missing, `visible_series()`), so locked libraries are never picked. The status filter is
  `ListQuery.reading_status()`, the status the app shows (a manual one, else worked out from progress),
  each person's own.
- **From the library shown**: the page sends the lists' scope (`MangaVibe.listScope()`, new in Plugin
  API 28, e.g. the libraries plugin's `shelf=3`). Not the library page's filters: a random pick is for
  "anything", and Pick another works the same from any series page.
- **Pick another** shows only on the page the last pick opened. `current` is never picked again;
  `recent` (the last 50 picks, kept in the page) are avoided while anything else is left, so rerolling
  doesn't bounce between two series.
- **Settings are the owner's**, like every plugin setting, and on by default (Yes/No dropdowns: plugin
  settings have no switch). Nothing left gives a message saying why, not a silent nothing.
- **Room on phones**: the library page's tools (Filter, Sort, Letter, Saved) were already 8px wider than a
  400px phone; the row now scrolls sideways like the quick filters, and Random is only its icon there.
  The Sidebar's entry is in its column only: the phone bar has no room for a fourth tab. The bar now
  styles `button.nav-entry` like its links, as docs/PLUGINS.md already said it did.

### The activity log (Plugin API 29, issue #279; step 1 #280)

- **Writing is the core's, keeping is a plugin's**: `activity.log()` (app/activity.py) only builds the entry
  and sends `on_activity`; the built-in Activity log plugin stores it. Switched off (or replaced), nothing
  breaks, and with no plugin listening `emit()` skips the queue: log() costs nothing.
- **In the background**: the entry goes through the plugin worker like the reading events, so a request
  that logs never waits for the database write. The time and who are taken when log() is called, not
  when it's stored.
- **Who**: a small core middleware (`activity.Requests`) marks the requests; inside one, the user is
  `users.current()` (read at log() time, after the accounts guard set it), with the client address and
  `via: "key"` when the scope carries a user (the MCP server). Outside a request it's *System*
  (`user_id` None): background threads don't inherit the request's context. Not logged in (a failed
  login) is user 0, the accounts plugin's NOBODY.
- **Kinds, not sentences**: an entry keeps the kind, a summary (the name of the thing at the time) and
  details, so step 3's page can say it in the reader's language. The kinds and their groups are listed
  once, `activity.KINDS`; a plugin's own kinds are allowed (`<id>.<what>`) and fall in *other*.
- **Secrets can't get in**: details are cleaned before they leave log(): any key whose name says it's a
  password, token, secret, key, cookie or hash is dropped, at any depth; details over 8000 characters
  are replaced by a note.
- **The plugin's own table**, not a model in app/models.py: made with `create_all(checkfirst)` when the
  plugin starts (app start, switched on, after a backup import) and again if it's missing when an entry
  comes. It keeps the user's name at the time, so a removed account's entries still read well. Paged by
  id (`before`), which is also the order entries were written in.
- **The API is the plugin's**: `/api/plugins/activity-log/api/entries` (like every built-in plugin's), not
  `/api/activity`; the whole router is admins only (`dependencies=[manage]`).

### What the activity log records (issue #279, step 2 #281)

- **Logged where the change is made, after it's saved**: in the API route (or deleting.py, the walker,
  the updater), after the commit, so a refused or failed action leaves no entry. The list is in
  docs/PLUGINS.md (The activity log).
- **Logging in is the account's**: the login request has nobody logged in yet, so the entry is written
  `acting_as` the account. A failed login is user 0 (not logged in), with the name tried and why, never
  the password; the address is the entry's. A failed library unlock is logged the same way.
- **Scans**: one someone starts logs `scan.started` as theirs and `scan.finished` (as System: the
  scanner's thread) with counts the walker now keeps (new and missing series, new, changed and missing
  books). The app's own scans (at start, every few hours) log only a `scan.finished` that changed
  something, or the log would fill with nothing. Rescans of one series (the watcher) aren't logged.
- **Settings**: only the app's (an admin's); each person's own (theme, reader, page size) are theirs.
  A secret plugin setting and the GitHub token say only that they changed or were cleared.
- **Metadata by hand only**: editing, a poster, the series' reading mode, Fix match, Unmatch, Refresh
  (one series, or many from the multi-select as one entry). Automatic matching isn't logged: it's the
  app's own work on every new series.
- **Updates**: `update.started` from the request; `update.finished` at the next start, when the version
  differs from the one last started (setting `running_version`), so it's there after a restart and also
  for a new Docker image; `update.failed` from the updater's thread.
- **Not there, so not logged**: merging series, deleting one book and removing a plugin aren't things
  the app does (their kinds were taken out of KINDS). MCP keys are the Remote control plugin's
  (manga-vibe-mcp): it can log `account.key_created` / `account.key_removed` itself.
- **Switching the Activity log off isn't in it**: the entry is written by the plugin, which is off by
  the time it would be. Switching it on again is its first entry.

### Settings → Activity (issue #279, step 3 #282)

- **The plugin's page**, added from its script (`MangaVibe.settingsPage` in "start", right after Plugins,
  only when `$store.app.admin`), like Accounts: switching the plugin on or off adds or removes it without
  a reload. Not `settings_pages`, which only counts when the page loads. The API is admins only anyway.
- **Sentences in the page, not on the server**: an entry keeps its kind and values; activity_log.js says
  it (`SAID`, one `MV.t()` per kind, so the extractor finds them) in the reader's language. Who comes
  first, in bold, and the sentence has no subject ("Ivo · Deleted the series X"), so one text works for
  everyone. A plugin's own kind shows as its kind and summary. A test checks every kind of the app has
  its sentence.
- **Days and times in the browser**: grouped by the local day (Today, Yesterday, then the date); the time
  is relative for the last six hours (`Intl.RelativeTimeFormat`, moving on every 30 s), else the clock
  time; the full date is the `<time>`'s title. The date filter sends the local day's start and end as
  UTC moments, so "today" means the admin's today.
- **Each entry a `<details>`**: native, keyboard and screen reader friendly; the marker sits right before
  the time, no heading inside the summary, and the link to the target goes in the opened part (an
  interactive element inside `<summary>` is a trap). The details' common names and values are
  translated; others show as they are.
- **Failures stand out**: kinds ending in `.failed` or `_failed` (a failed login or unlock, a plugin that
  didn't start, an update that went wrong) get a warning tint and bar.
- **Paging by scrolling**: an `IntersectionObserver` near the end loads the next 50 (`before`), with a
  Show more button as a fallback; an answer to an older filter is dropped (a sequence number).
- **Search on the server**, every word anywhere (summary, name, kind, address, details as JSON text),
  with `%` and `_` escaped; the people filter comes from the log itself (System and "not logged in" too,
  and accounts that are gone, under their last name).
- **Dividers between entries** (`.activity-entry ~ .activity-entry`), never under the last one (#245).

### Keeping, clearing and exporting the activity log (issue #279, step 4 #283)

- **Keep entries for 30 days, 90 (default), a year or forever**: the plugin's own setting (`keep_days`),
  set on the Activity page, not on the plugin's page in Settings → Plugins: it's where the admin looks
  at the log. Changing it is logged like any plugin setting.
- **The clean-up is the plugin's thread** (`ctx.every`, Plugin API 82; `ctx.run_in_thread` before): at start, then every 24 hours, checking
  `should_stop()` every second, so a reload, switching off or a backup import (which waits for plugin
  threads) never waits long. A shorter time removes at once, in the request. Removing old entries isn't
  logged: it would be an entry a day about nothing.
- **Clearing is logged**: after the delete, `activity.cleared` with the count, by the person who did it,
  so an empty log always says why. Asked first with the app's usual confirm(); the toast says how many.
- **CSV on the server, streamed**: what the filters show, read in batches of 500 by id, so a long log
  never sits in memory; a session of its own, as the response outlives the request's. The column names
  and "System" are translated before streaming (the language belongs to the request). Times in UTC and
  in the admin's zone: its IANA name when the server knows it (the Docker image has tzdata), else the
  browser's current offset. A byte order mark for spreadsheet programs, and a `'` before a cell starting
  with `= + - @` (CSV injection: a summary is what someone typed, e.g. a login name).
- **The backup leaves the log out by default** ("Include the activity log", off): it holds addresses and
  failed logins, which a file kept elsewhere shouldn't carry unasked. The copy keeps the table, emptied,
  and is VACUUMed. app/backup.py names the table (`ACTIVITY_TABLE`): the one place the core knows a
  plugin's table, as the backup is the core's. Importing a file without the log empties this server's,
  like everything else an import replaces; the import itself is then the first entry.

### The Home page (Plugin API 30, issue #291)

- **Home is `#/` and always there; the library moved to `#/library`** (the owner's choice: no switch to turn
  Home off, which made every library address depend on a setting). Every library address is built in one
  place (`libraryAt()` / `libraryUrl()` in app.js), so filters, sorts, the search box, paging and saved
  searches (they keep only the query) all go to `#/library?…`. An old `#/?genre=…` address (a bookmark, a
  plugin's link) is replaced with `#/library?genre=…`, so nothing saved breaks.
- **The rows are the app's and the plugins', the page is a view**: `view:home` (built in: `home_page/`) only
  draws `MangaVibe.home.sections`. A plugin that replaces the page keeps every row; one that adds a row
  (`home_sections` + `home_section()`) works with any page. The app's own rows (Continue reading, Recently
  added, Recently updated) are the core's (app/api/home.py), like Continue reading's API.
- **One call for the page** (`GET /api/home`): every shown row with its 10 cards, the empty and hidden
  ones left out. A plugin's row that fails is logged and left out. A plugin's series row gives `Series` rows
  and the core makes the cards, filtered again with `visible_series()`, so a plugin can't show a locked
  library's series by mistake, and every card looks like the library's.
- **Recently updated is new books, kept in `Series.books_added_at`** (migration 20). `updated_at` was no
  good: the scanner sets it when books go missing or are read again too. The scanner sets `books_added_at`
  only for a new book in a series that has been here more than an hour (a folder still being copied in is
  part of adding it), so a new series isn't in both rows. The library's "updated" sort (the row's See all)
  orders by it first, then by `updated_at`, so both start with the same series. The migration takes
  `updated_at` for series it set more than an hour after they were added.
- **Hardened after review**: a plugin row that's made wrong (not strings, `see_all=None`) or there twice is
  logged and left out instead of failing Home; tiles without an id (or twice) are dropped; only the newest
  `/api/home` answer is used (quick library tab switches); unchanged rows aren't drawn again; Home keeps its
  scroll when you come back; Settings' saves go one after another, each with the order as it is then;
  every row hidden says so on Home, with a button to Settings.
- **The Libraries cards show a random series' cover**, a different one each time Home loads. They're wide
  (the owner asked for media-server style library cards): `HomeSection(shape="wide")`, 16:9, twice a series
  card's width, the big poster cut to fit (from its upper part, where faces and titles mostly are) and
  darkened so the library's name, written large across it, reads on any cover; the count under the card. The
  name under it stays for screen readers only (the one on the picture is `aria-hidden`).
- **Home is across the libraries, with no tabs**: the library tabs show on the Library and Continue only,
  and Home's call sends no list scope, so its rows are everything the person may see (a locked library's
  series stay out: the plugin's `series_filter()` still runs). The Libraries row is how Home opens one.
  Its cards and the sidebar's libraries call the plugin's `choose(id)`: on the library and Continue it
  only switches what they show, anywhere else it picks the library and opens `#/library` (a locked one asks
  for its password first). The Libraries row is at the top of Home by default (`HomeSection.order`: 10, the
  app's own rows 20–40) and has a card for every library, even when there's only one (the owner's call).
- **Per person**: `home_layout` (`{order, hidden}`) is a personal setting. A row someone never put in
  order (a plugin switched on later) comes after theirs, in the default order.
- **Settings → Display → Home page**: the rows as setting rows (dividers between
  rows, #245), each with a drag handle (HTML drag and drop, `setData` for Firefox), up / down buttons for the
  keyboard and touch (`aria-disabled` at the ends, so focus stays on the button) and a show box.
- **The carousels are Embla Carousel** (8.5.2, MIT, vendored as `static/js/vendor/embla-carousel.umd.js`
  like Alpine: no CDN, works offline). A hand-made drag on a scrolling row was buggy (snapping fighting the
  drag, clicks after drags); Embla does mouse and touch dragging with momentum, stopping at a card, no click
  after a drag, and keeps up with cards added or removed. Chosen over Swiper: about 7 KB gzipped against
  ~40 KB plus CSS, no styles of its own, no framework. Options: `align: "start"`, `containScroll:
  "trimSnaps"`, `slidesToScroll: "auto"` (the arrows move a screen of cards), `skipSnaps` (a strong swipe goes
  past several), `watchFocus` (Tab brings the card into view; the viewport's own scroll, which the browser
  also does on focus, is undone), a short `duration` with reduced motion. The viewport is found in the row's
  own element on the next tick (its `$refs` aren't there yet in `init()`), and the instance stays out of
  Alpine's reactive data. Without the script the row still scrolls natively, with CSS snapping.
- The arrows only with a mouse (`hover: hover`) and only while there's somewhere to go. The cards are
  the card view (`home_card()` draws Continue reading's for that row, the library's for the others), with
  `content-visibility` off so cards out of sight aren't blank while swiping.

### The UI kit (Plugin API 31, issue #294; step 1 #295)

- **Our own kit, not a library.** Web Awesome/Shoelace (some components behind a paid tier), Basecoat,
  Pines and Penguin (Tailwind and a build), Pico, Oat and Kelp (a look of their own that fights
  `tokens.css`) were looked at and turned down by the owner. The pieces were already in the app, scattered
  over `base.css`, `layout.css` and `series.css`; the kit puts them in one place, documents them
  (`docs/UI-KIT.md`) and shows them all at `/kit`.
- **Plain class names stay** (`.btn`, `.panel`, `.modal`): plugins already use them, so no `mv-` prefix.
  The kit is built with today's look; the new look (#302, #303) comes last, through the tokens and the
  kit, so it reaches every page and plugin at once.
- **A `kit` cascade layer between `base` and `layout`**, one file per piece in `css/kit/`. Pieces that were
  in `base` and `layout` keep their place against the page rules (layout, components, pages still win), so
  nothing changed on screen (Firefox screenshots of every page, dark and light, wide and phone, compared
  pixel for pixel with main). Only the round `.icon-btn` and `.menu-pop` moved down from the `pages` layer;
  that lets the hover the app always meant for `.icon-btn` show (the pages layer used to cover it).
- **No `:where()`**: plugin CSS and `custom.css` are outside every layer, so they already win whatever the
  specificity; wrapping the kit in `:where()` would only have reordered its own variants. What a plugin
  gets instead is **custom properties per piece** (`--btn-bg`, `--panel-radius`, `--dialog-width`…) that
  fall back to the tokens: set on a box, they change only the pieces inside it; unset, the piece follows
  the theme.
- **Behaviour in a registry, `MangaVibe.kit`**: a piece is `{ options, setup(ctx) }`, and its directive
  (`x-dialog`) asks for it each time an element starts, so `extend(pluginId, name, fn)` or
  `define(pluginId, name, piece)` reach every use without touching markup; `data-kit-options` changes one
  use. Like `MangaVibe.on`, a plugin's changes count only while it's on. Events are `kit-close` etc. (a
  hyphen, not a colon, so `@kit-close` works in Alpine), cancelable, so a plugin can stop a piece without
  replacing it. `x-dialog` now ignores Escape for dialogs that aren't shown (it ran every closed dialog's
  close before).
- **The kit page is `/kit`, not a view of the app**: a page of its own (`app/web/kit/kit.html`), so the
  app's page doesn't carry it, open without logging in (no data on it, only public files). It loads the
  app's CSS with plugins' and `custom.css`, so a theme shows there; it's in English, like the docs.

### Dialogs for the keyboard and screen readers (Plugin API 32, issue #294, step 2 #296)

- **The markup stays; `x-dialog` does the rest.** Moving to a native `<dialog>` with `showModal()` would
  have given the focus and the page behind for free, but every dialog of the app and of plugins'
  (`.modal`/`.sheet` shown with `x-show`) would have had to change. Instead `x-dialog` watches its element
  (a MutationObserver on `style`, `hidden`, `class`, `x-cloak`, and its cleanup for `x-if`) and sees it show
  and hide, so plugins get it without changing anything.
- **The page behind is `inert`**: everything beside the dialog and beside each of its parents, given back
  when it hides. Live regions (the toast) are left out, so they're still read. A dialog opened from another
  takes itself out of what the first made inert. Tab also goes round inside the box: `inert` keeps the focus
  out of the page, not out of the browser's own bar.
- **The focus goes to the box, not the first field**, unless something has `autofocus` (or the option
  `focus: "field"`): on a phone a focused field opens the keyboard over half of the dialog (the Edit
  dialog's title). A screen reader still reads the dialog's name. Focus a component put in already (the
  library password) stays.
- **The name is the `.sheet-head`'s `<b>`**, which every dialog already has, else `data-kit-label` or the
  first heading; a dialog whose content waits for data (the Edit dialog's `x-if`) is named when its title
  comes.
- **The focus goes back** to what opened it; an item of a menu that closed is hidden by then, so it goes to
  the menu's button.
- **Only the top dialog closes** on Escape, a backdrop click or the Android back button (which sends
  Escape), and a listener that called `preventDefault()` on the Escape (a menu inside the dialog, #297)
  keeps it open.
- **No scrolling behind**: `overflow: hidden` on the root while a modal shows, with `scrollbar-gutter:
  stable` only when there was a scrollbar, so nothing moves sideways.

### Menus (Plugin API 33, issue #294, step 3 #297)

- **`x-menu="menuOpen"` binds to the page's own state**, so the open flag stays where it was
  (`menuOpen`, `selMenu`, `$store.accounts.menuOpen`) and plugins' items that say `menuOpen = false` (the
  docs told them to) keep working. The directive reads and sets the expression (`ctx.get()`/`ctx.set()`,
  as `x-model` does) and follows it with Alpine's `effect`. A plain `x-menu` keeps the state itself, for
  plugins that don't want any.
- **The kit owns the button's click**, the click outside and Escape: the markup lost its `@click`
  toggles, `@click.outside` and `@keydown.escape` (a test checks every `.menu`). Two toggles on one
  button would cancel out.
- **The APG menu button pattern**: `role="menu"`/`menuitem`, the items out of the Tab order (`tabindex=-1`)
  and reached with the arrows, Home/End and a letter; Tab closes. The focus only moves into the menu when
  it was opened from the keyboard (a click with `detail === 0`, or Up/Down); a mouse click leaves it.
- **Escape is used up**: the menu calls `preventDefault()`, a dialog around it leaves an Escape that was
  already used, and the library's select bar now does too (Escape in its ⋯ menu closed the menu *and*
  ended the selection). A dialog's own Escape is used up the same way.
- **The click outside is a `click`**, like Alpine's `@click.outside` was, not `pointerdown`, so a click a
  script makes still closes it.
- **Staying on screen without anchor positioning**: after it opens, `place()` measures the pop-up and
  flips it (`data-kit-align="start"`, `data-kit-side="top"`). A few lines that work in every browser the
  app runs in (older Android WebViews included), without depending on CSS anchor positioning.
- **Popovers** (`popover: true`) share the open and close but not the menu roles or keys: any content,
  Tab moves through it, and the focus leaving it closes it.

### Tabs and choices (Plugin API 34, issue #294, step 4 #298)

- **The markup keeps choosing**: every tab row and choice already had its picked button's class (`.active`,
  `.on`) and an `@click` that picks, often with more behind it (`setTab()` writes the address, `choose()`
  may ask for a password, `setSort()` closes the sheet). `x-tabs` and `x-choice` don't take that over: they
  read the class (a MutationObserver sees it change) and, on an arrow key, move the focus and `click()`
  the button, so the page's own `@click` runs. Nothing to bind, and the hand-written `role` /
  `aria-selected` / `aria-checked` / `aria-pressed` are gone (a test checks).
- **Automatic picking, `manual` where picking does more**: the APG's default for tabs and radio groups is
  that the arrows pick. Where picking closes something or starts something (the sort-by list and the
  reading mode close their sheet or dialog, Fix match's sources search, a locked library asks for its
  password), `manual` makes the arrows only move and Enter pick.
- **The grid / list switch is a radio group** now, not two `aria-pressed` buttons: it's one choice of two.
- **Panels by `data-tab` / `data-tab-panel`** inside the tabs' parent, which is where every panel already
  sits; ids are made when missing.
- **Which button is picked doesn't depend on being on screen**: a group in a closed sheet or a hidden page is
  read while hidden, and opening the sheet changes nothing inside the group, so the kit looks at the
  button's own `x-show` / `hidden` instead.
- **The move dialog's `.options` stay plain buttons**: each one moves the series, it's a list of actions.

### Fields and setting rows (Plugin API 35, issue #294, step 5 #299)

- **One directive for both shapes**: `x-field` on a `.field` (the Edit dialog's: `<label>`, `.hint`, the
  control, `.error`) and on a `.setting-row` / folder card `.lib-option` (a name, a `<small>` hint, the
  control). It finds the parts, gives them ids and ties them together; a MutationObserver looks again when
  an error appears or an `x-if` adds the control.
- **Named by the name alone**: a setting row is a `<label>` around everything, so its hint was read as part
  of the control's name ("Find metadata automatically For new series after each scan"). The control now
  gets `aria-labelledby` the name and `aria-describedby` the hint. That needs the name in an element of
  its own: the few rows whose name was a bare text got a `<span>` (a test checks).
- **Errors**: a field's `.error` is `role="alert"` (read out when it appears) and makes the control
  `aria-invalid` (a red border) while it shows: the libraries' unlock dialog uses it. A form-wide error
  (login, Fix match, the folder picker) is a `<p class="err" role="alert">`.
- **Switches are `role="switch"`**, but only the checkboxes the CSS draws as switches (`.switch`, right in
  a `.setting-row` / `.row-buttons` / `.lib-option`): the Home rows' show-boxes stay checkboxes.
- **`.setting-row` and the Settings card moved to the kit layer** (`css/kit/rows.css`), with
  `.settings-card` for a card outside Settings. Settings' pages stay cards by themselves. Every page looked
  the same afterwards (the step 4 screenshots; the only differences were two libraries added to the
  test data).
- **Plugins' old `.edit-form label` fields keep working**: `edit.css` keeps those rules, so a plugin's
  `series-edit` field written the old way still lines up; the built-in ones are `.field`s now.
- **No range piece**: the only range is the reader's page slider, which has its name and shows the page.

### Toasts, progress, badges, loading and tooltips (Plugin API 36, issue #294, step 6 #300)

- **The toast isn't its own live region any more**: the visible `#toast` (with its Undo button) is plain,
  and the text goes to two hidden regions, `#toast-say` (`role="status"`) and `#toast-alert`
  (`role="alert"`, for errors). Switching one element's `aria-live` or role between messages isn't read
  reliably, and a live region with a button in it reads the button too. A region is emptied before the new
  text, 50 ms later, so the same message twice is read twice.
- **An action makes the toast wait**: at least 6 s, and paused while the mouse or the focus is on it, so
  it can be reached (WCAG 2.2.1). Only then can it be clicked (`pointer-events`), so a plain toast never
  sits in the way of a tap.
- **`toast.timer` is now a number per toast**, not a timer: the reader's "start of book" toast compares it
  to know its toast is still the one showing.
- **Badges with words**: an `aria-label` on a plain `<span>` isn't read (no role), so the cards' icon and
  number badges and the plugins' "needs attention" dot are `role="img"`. A card's reading bar is
  `aria-hidden`: its line of text already says "Reading · 3/10".
- **Skeletons only for the first load**, in the grid they fill (the library, Continue reading, Home's
  rows), `aria-hidden`, with "Loading…" in a hidden status. Later pages keep the spinner line.
- **`x-tooltip` replaces `title` on icon buttons**: a `title` never shows on keyboard focus nor on a
  phone, and is read by some screen readers after the name. The tooltip shows on hover (after 400 ms) and
  on keyboard focus (`:focus-visible`), not after a tap; it's `aria-hidden`, and the button's name is the
  same words (it fills in `aria-label` when there is none). A click the keyboard made (`detail === 0`, the
  grid/list switch's arrows) leaves it showing.
- **The progress bar is the kit's `.progress`**, named by the line above it (`aria-labelledby` through
  Alpine's `x-id`) with its value as a percentage; without `aria-valuenow` it slides (kept moving slowly
  with "reduce motion", like the spinners).

### The built-in plugins on the kit (Plugin API 37, issue #294, step 7 #301)

- **Most of it was done by the earlier steps**: the menus, tabs, choices, fields, dialogs, tooltips and
  toasts the built-in plugins draw were moved onto the kit as each piece was made. What was left was looked
  for with a scan of the plugins' CSS (any rule on a kit class setting a look property) and of their
  markup (own SVG icons). It found Saved searches (its own button, empty state and icons) and Random manga
  (its icon, three copies).
- **Saved searches**: the Save search button is a `.btn.small` made a dashed pill with `--btn-bg`,
  `--btn-border` and `--btn-radius` (pixel-identical, at rest and on hover); its empty state is the kit's
  `.empty` (the one visible change: its icon in a soft circle like every other empty state), tightened in
  the sheet with the new `--empty-gap` / `--empty-padding`; the delete button got `x-tooltip`; its icons are
  the sprite's.
- **A `shuffle` icon in the sprite** for Random manga, which had the same SVG three times.
- **Two tests keep it so**: a built-in plugin's CSS may only change a kit piece through custom properties,
  and its markup takes icons from the sprite (the image reader's JS keeps its own set).
- **The reader stays as it is**: its bar, options drawer and panels are a design of their own over the page
  (large touch targets, dark over any page), not copies of kit pieces, and they already do what the kit
  does (`aria-expanded`, `inert` while closed, Escape closing the panel, then the drawer, then the reader;
  the options' switches are `aria-pressed` buttons with their state written next to them). Its end card's
  button was already the kit's `.btn`.
- **Examples**: the Sakura theme shows the two ways to restyle (tokens, and a piece's custom properties);
  the plugin reference has a menu, a field and a tooltip in a slot.

### The new look: tokens, fonts and the kit (Plugin API 38, issue #294, step 8 #302)

- **The approved redesign's first half** (the mockup and spec are on #302): the tokens and the kit's
  pieces. The pages' layouts (sidebar, Home hero, series header, filter bar, grouped Settings) are step 9.
- **Warm darks** instead of the blue-grey ones, hairline borders (`rgb(255 238 226 / 0.08)`), a new
  `--surface3` and `--faint`. The orange stays. **Old token names stay** (`--surface2`, `--border`…): only
  their values changed, so plugins and `custom.css` keep working.
- **The accent's gradient** (`--accent-gradient`) on primary buttons, progress bars, switches and ticked
  checkboxes. Its other end, `--accent-2`, is *made from* `--accent` (relative colour: lighter, the hue
  turned 25° towards yellow; mixed with white where relative colours aren't supported), not a fixed orange:
  an owner's `custom.css` with a blue accent would otherwise fade from blue into orange.
  `--btn-primary-glow` is new because the light under a primary button can't be mixed from a gradient.
- **Bricolage Grotesque (titles) and Plus Jakarta Sans (the rest), vendored** in `static/fonts/` as
  variable woff2 (from Fontsource 5.3.0), split by script with `unicode-range`, with their OFL licences.
  No CDN: the app works offline. They have no basic Cyrillic or Japanese, so Bulgarian and Japanese text
  falls back to the system fonts in the stacks. `h1`, `h2` and a dialog's title use the display face.
- **The segmented's chosen one is a raised tile** (as in the mockup's Settings), not filled with the
  accent; `.segmented.accent` keeps the filled look. Its buttons have no 110px minimum any more
  (`--segmented-min`).
- **Choices right in a setting row**: `inline: true` in `SETTING_ROWS` draws a `.segmented`; `x-field`
  names it like any control. The macro's rows became `<div>`s: a click on a `<label>` presses the first
  button inside it. A click on the name still flips the switch or focuses the dropdown (a click handler).
  Which rows use it is step 9's.
- **Sizes**: controls keep their 40px height (the top bar's height depends on it); radii grew (12px,
  cards 20px, covers `--radius-cover` 15px, dialogs 24px).

### The redesign's pages (issue #303, step 9)

One PR per page, on step 8's tokens and kit.

- **Navigation: the sidebar is the default.** The Sidebar plugin (it already listed the libraries) is on
  by default and the top bar is the alternative. An existing install changes over once, on the update
  (`NEW_DEFAULTS` + `jobs_defaults_seen` in `app/plugins`), only when the top bar was doing the job as the
  untouched default: not when the owner had picked a navigation (`jobs_chosen`), nor over a plugin they
  installed. A generic table rather than a one-off, for the next built-in default that changes.
- **The column**: the logo is its top (the top bar's `.brand` widened to the column and given its colour, so
  no markup moved and a nav plugin's contract is unchanged); the bar's line runs under the page only;
  Settings at the bottom under a line. The libraries have coloured dots (their place in the list picks
  from six colours: there's no colour per library to store) and their series counts. The account menu
  stays in the top bar's `topbar` slot: moving it would change that slot's contract.
- **The phone bar floats**: a rounded glass bar clear of the edges, the current page's whole entry tinted
  with the accent. Both nav plugins share it (`layout.css`); the top bar's "Navigation bar: Top" tabs keep
  their own look.
- **Home: Continue reading is the hero.** The first series of the Continue reading row, big, at the top,
  with up to three more under "Also reading" and "See all" past four, in place of that row (so hiding the
  row in Settings hides the hero too). The backdrop is the cover itself, blurred and saturated under a
  dark veil (CSS only, no colour extraction), the same in both themes since it's a picture. The hero always
  comes first, whatever the row's place in the person's order: it's the page's one thing to do.
- **Covers**: 15px corners and a deeper shadow everywhere a series card shows; the carousel's track got
  room at the bottom so the shadow isn't cut off. Wide tiles (the libraries) write their name bottom-left
  in the display face.
- **Series page**: the cover blurred behind the top of the page instead of AniList's banner (the banner is
  missing for most series and a different picture; the cover always matches). Year, score, status, type
  and genres are glass pills over the title (54px at most), then "by" the authors (links to their
  series), books and unread. Continue, the status and star / Edit / ⋯ are one row beside the cover; the
  Continue button says where, with the page under it (`page_count` added to the series' `continue`).
- **The books are a grid of covers** (each book's first page): read ones faded with a check, the one
  being read with its progress and an accent ring, a round button to mark one read. **The list stays**,
  behind a grid/list switch kept per browser, because it has what the grid hasn't room for (read up to
  here, the `book-row` slot for plugins' buttons).
- **Wide screens: one grid, as before the redesign** (about across, details and the other panels two side
  by side, tags, the books across). A first try put the books on the left and everything else in a 330px
  column on the right; the owner turned it down: the important bits were all squeezed to the right and a
  long book list left a big empty space under the column. Phones: the same order in one column (#583). The
  books came right after about there at first, which pushed the details, links and tags below the whole
  book list.
- **Library**: a big title, the library picked in the sidebar (read from `$store.libraries` with `?.`, so
  the page still says "Library" without the Libraries plugin) with its series count, then one bar on a card:
  the quick filters as quiet chips (the one on in the text colour, inverted), then Filter, Sort, Letter,
  plugins' tools and the grid / list switch (moved up from the count line). The line under the bar is only
  for numbered pages now. The quick filters have no counts: the API gives the total of the current filter
  only, and five more counts per load weren't worth it.
- **Settings: titled cards, inline choices, switches.** `SETTING_ROWS` entries got `group` (the title of the
  card a row starts), and Display and Reader draw them with `setting_groups` (cards under the page's title,
  which has a line under it). Two or three short choices are `inline` (a segmented in the row); On/Off rows
  became switches (`check`); long lists and long words (Tap zones, Fit, the overlay percentages) stay
  dropdowns. The Home page's rows are small cards with a switch, gaps instead of dividers. Pages of other
  plugins are unchanged: a section is a card unless it has `.settings-groups`.
- **Continue reading**: the library's big title with a count. Its cards' bar shows how far into the book to
  go on with (what the line under the card says, "p8/12"), not the whole series: early in a long series
  that was a sliver. The bar is inset and rounded with the accent's gradient, like the mockup's.
- **Chromium**: every page checked in Chromium (Playwright's, 156) at 1280 and 400 wide, dark and light,
  as well as Firefox: the same. Needs attention keeps its layout; the new tokens and kit carry it.

### The library's Added filter and the kit's date picker (Plugin API 40, issue #322)

- **The filter**: `added_from` and `added_to` (days, `2026-10-01`; either may be left out), a new schema kind
  `dates` in the library-query plugin, so the filter sheet, the pill ("Added: 1 Oct – 15 Nov"), the
  Filter button's count and saved searches come from the schema, as for the other kinds. Named
  `added_from`/`added_to`, not the issue's bare `from`/`to`: the library's URL holds every filter, and a
  later date filter (read, updated) needs names of its own.
- **Whole days in the person's time zone.** The page sends the browser's time zone (`tz=Europe/Sofia`) with
  the library's requests while a dates filter is on; it isn't a schema parameter, so the URL and saved
  searches keep the days, not the zone (a link opened elsewhere means that reader's days). Without one
  (assistants) it's UTC. `app.plugins.query.day_range()` turns the days into UTC times: from the start of
  the first day to the start of the day after the last. `tzdata` is a requirement now: Python on Windows
  has no time zones of its own (the Docker image has the system's).
- **A date picker of our own** (kit piece `date`, `x-date`), not `<input type="date">`, which looks
  different in every browser and ignores the theme. The field stays a text field (typing works; it reads
  the language's order and month names); the calendar is a combobox's dialog with a grid (the ARIA date
  picker pattern). Days are `"YYYY-MM-DD"` strings worked out on UTC dates, so summer time can't shift
  one. The week's first day comes from `Intl.Locale` week info, and where the browser has none (Firefox)
  from the language's region. A from/to pair is two fields in a `.date-range`; a pick the wrong way round
  swaps them. The quick picks set *from* only ("since"), so a saved "Last 7 days" stays the days it was
  saved with rather than pretending to move.
- **Where the calendar goes**: inside the dialog the field is in (the filter sheet), so that dialog's
  focus trap, `inert` and Escape keep working around it; on a phone a bottom sheet over its own backdrop,
  and a tap sets `inputmode="none"` for the moment so the phone's keyboard doesn't come up.
- Its keys and typing are tested in node on the piece's own methods (`move()`, `parse()`), as the kit
  has no browser tests; the clicks were checked in Firefox and Chromium at 1280 and 400 wide.

### Our own confirm and prompt dialogs (Plugin API 39, issue #323)

- **`MangaVibe.confirm`, `MangaVibe.prompt` and `MangaVibe.ask`** replace the browser's `confirm()` and
  `prompt()` everywhere (about 30 calls). They return Promises, so every caller became `async`. In the
  app's own code they're `kit.confirm(…)`; the built-in plugins use `MV.confirm(…)` like any plugin.
  A test fails on a `confirm(`, `prompt(` or `alert(` call in the app's and the built-in plugins' code.
- **A native `<dialog>` with `showModal()`**, not another `x-dialog`: the browser keeps the rest of the page
  out of reach (top layer, inert) and it can be opened from plain script without markup in a slot. It's
  made for each question and removed after, so an `x-dialog` opened later can't make it inert. It joins
  the kit's list of open dialogs, so an `x-dialog` under it leaves Escape and Tab alone; Escape is taken in
  the capture phase and stopped, so neither the dialog under it nor the reader sees it. The Android back
  button cancels it before anything else, even over the reader. Two at once queue up.
- **A piece without a directive**, like the toast: `ask` in `MangaVibe.kit`, with `build()`, `focusIn()`
  and `open()` as methods so a plugin can change one part.
- **Better than the native ones**: a title and the text apart, a list (a plugin's permissions; no more "•"
  lines), the button saying what it does, red (`.btn.primary.danger`, new) for what deletes or replaces, and
  Cancel focused first then. A prompt's button waits until something is typed, and `check()` says why what
  was typed won't do (the account password's 8 characters) instead of the server's error after closing.
- **The database choice** after going back to an older version was two `confirm()`s in a row ("Cancel to
  see the other choice"): now one question with three buttons (`ask`).
- **A plugin button's `confirm` text** uses it too, with the button's label as the title and the word on
  the button that goes ahead: the texts plugins already send fit without a change.
- **Its look** is the kit's dialog (dialog.css): a sheet from the bottom on phones with full-width
  buttons (the main one on top), a small box in the middle (480px) on wider screens.

### A series' ids on other sites in a table of their own (Plugin API 42, issue #332, step 1)

- **`series_external_id` (series_id, site, value)** replaces the four id columns on `series` (`anilist_id`,
  `mal_id`, `mangaupdates_id`, `mangadex_id`). A provider's `"ids": {"<site>": "<id>"}` keeps any site, so a
  new site needs no core migration. One row per series and site (the primary key), an index on
  `(site, value)` for the lookups by id (recommendations, the same-match list). Migration 21 copies the
  columns in and drops them.
- **The source's own id is kept too**, under the provider's id, unless its `ids` give one for that site:
  MangaBaka's id was only in `metadata_source`, and only while MangaBaka was the source. A MangaBaka
  entry merged into another one keeps the one it is now (the `ids` win over the id that was asked for).
  The migration copies `metadata_source` in the same way. For a merged MangaBaka entry that's the id that
  was asked for, not the one it is now; the next refresh (or the weekly one for releasing series) puts
  the right one, as the `ids` win. Not worth a network call per series in a migration.
- **A provider's id is keyed like the rest** (lowercase, `_id` taken off), and AniList and MAL ids that
  aren't numbers are left out, as `int()` refused them before; `series.anilist_id` is a number or `None`.
- **Kept like before**: a refresh adds and changes ids but doesn't drop the ones it doesn't give (the
  MangaUpdates id found by title); unmatching and a manual match clear them all.
- **Values are strings.** The site's own kind of id varies (MangaUpdates' are too big for some clients,
  MangaDex's are UUIDs); a plugin that wants a number converts it.
- **The old names still work**: `series.anilist_id`, `mal_id`, `mangaupdates_id`, `mangadex_id` read and set
  the rows (numbers for AniList and MAL, as before), also in queries (`Series.mal_id.is_not(None)`, a
  subquery). Not in a bulk `query.update()`, which raises an error (with `{"mal_id": …}` one saying what to
  use instead; with `{Series.mal_id: …}` SQLAlchemy's own). Three of the owner's plugins (MAL sync, official chapters, sources) use them; their tests pass
  unchanged. New code uses `series.ids`, `series.external_id(site)`, `series.set_external_id(site, value)`
  and `Series.has_external_id(site, values)`. The old `"anilist_id"` keys in a provider's `ids` still work.
  `ID_FIELDS` stays in the SDK (deprecated); `ID_SITES` and `SeriesExternalId` are new.
- **What changes for clients**: the series API has `ids`; the same-match attention rows say
  `{"site": "anilist", "id": …}` instead of `{"field": "anilist_id", …}`, and group series by any site
  (two series with one MangaBaka id are listed too). A group's ignore key is its series, so a group the
  owner marked "Not a problem" shows again when another series joins it (also when the MangaBaka ids
  that come with this change link one in). Kept: a series that joins is something new to look at.

### Fields only one site has: series_meta (Plugin API 43, issue #332, step 2)

- **`series_meta` (series_id, source, key, value JSON)**, one row per series, source and key. A provider's
  `fetch()` may return `"extra": {key: value}`; `apply()` makes that source's rows match it (a key it no
  longer gives goes, `None` values are left out). No migration: the table is new and empty.
- **One odd value doesn't fail the match**: a value JSON can't hold (a date, a set, NaN) or a key that isn't
  1–64 characters of text without spaces around it is left out with a warning in the log; the rest is kept.
  Keys aren't trimmed: `" rating"` and `"rating"` would silently become one.
- **Its own table, not `plugin_field` / `plugin_series`**: metadata belongs to the source and goes when
  the source changes (a manual match, unmatching, the upgrade from a fallback to AniList); a plugin's own
  data doesn't.
- **Locks**: `"extra"` in `locked_fields` keeps them all, `"extra:<key>"` one key, whichever source gave
  it, through refreshes and unmatching, like the other locked fields. There's no editor for these values
  yet: `PUT /api/series/<id>/metadata` with `"lock": ["extra:content_rating"]` sets one (and `"unlock"`
  hands it back), nothing in the page does yet.
- **`series.meta_value(key)`** without a source prefers the current metadata source's value, then the
  sources by name, so a value kept by a lock from an earlier match doesn't win over the new source's.
- **What the series page shows**: only the keys the provider names in `extra_fields`
  (`FieldDef(key, label, options=[(value, label)])`), in the details list after the plugin fields, with
  the label and the value's label translated by the server (`extra` in the series API: source, key,
  label, value, text). The rest is kept and in the API (`meta`) for plugins and clients, but not shown:
  a raw key and value isn't something to put in front of the reader. `FieldDef` got `options` for this.
- **MangaBaka's content rating** is the first one (safe, suggestive, erotica, pornographic). AniList's
  "adult" flag is a different scale, so it isn't put into the same key.
- **The rule from now on**: a field most providers have, that the library filters or sorts on, is a
  column on `series` (a core migration, rare). Everything else is `series_meta`: fine to keep and show,
  poor to filter and sort in SQL.

## The bookcase: one spine per volume (issue #337)

A third books view on the series page, next to Grid and List (both stay): a wooden shelf with one spine
per volume. Four steps, one PR each; the mockup the owner approved is linked in the issue.

### Volumes from the files (Plugin API 44, step 1)

- **`app/bookcase.py`, not "shelf"**: `Shelf` is already the code's name for libraries
  (app/plugins/builtin/libraries). The page may say "Shelf"; the code says bookcase.
- **Worked out on the server from the numbers only** (the owner's own numbers win), so a client or a
  plugin page gets the same spines; `GET /api/series/<id>/bookcase` gives book ids, the page joins them
  with the books it already has (`MangaVibe.series.shelf`), so reading progress stays live without
  asking again.
- **A volume** is its whole-volume files, else the chapter files carrying its number (`v03 c021`). Chapter
  files of a volume that is also here as a whole file go into `also` and off the shelf: nothing shows
  twice. A chapter file without a volume number that falls inside a volume's known chapters joins it.
- **Empty slots** for every gap, and up to the edition's volume count (`edition_of()`), but only when
  something here is numbered by volume, and not past the last volume when there are loose chapters or
  files without numbers: those may be the missing volumes. Grouping chapters into volumes (the owner's
  split, MangaDex's lists, a guess from page counts) is step 4. The count comes from what is numbered by
  volume, chapter files with a volume number too (numbering() calls those "chapter"). Slots stop 20
  past the count (or the volumes here), so a year read as volume 2019 doesn't fill the shelf.
- **A loose chapter joins a volume only when all of it is inside** the volume's chapters; one that only
  overlaps stays loose, so no chapter vanishes into a volume that doesn't hold it.

### The shelf layout (step 2)

- **A third button next to Grid and List**, kept per browser like them (`series-book-view` = `shelf`;
  per series on the server since Plugin API 45, below). Grid and List are unchanged.
- **The wood is painted once and repeated**: series_page.js paints, pixel by pixel (planks with seams
  and joints, knots the grain bends around, pores, spots, stains), a strip of three rows (back planks,
  the board under them) and the frame's strips, once per wood, row height and screen density, and CSS
  repeats them (`--bc-back-img`…). The owner asked for this after review: painting the whole bookcase
  at its size froze the page, kept canvases alive and needed a ResizeObserver per series. Nothing shows
  a seam because the noise, the knots and the joints wrap around at the tile's width (1040 px); three
  rows per strip so neighbouring rows differ. It's painted in 12 ms slices (0.3 s at 1×, about 1.3 s on
  a 2× phone, the page stays responsive), at the screen's density up to 2×, and cached for the visit
  as object URLs; plain boards show until it's ready. The owner turned down line-drawn grain as fake.
- **A spine is the middle of its volume's cover** (the first file's thumbnail), cropped to fit, never
  squashed; its colours (the number box) come from that cover. Thickness follows the pages (about 67 px
  for 200 pages, 38–115 px). Own spine pictures and the series-cover fallback are step 3.
- **Spines 2.5 times the first size** (490 px tall, 390 px on a phone): at 196 px the owner found real
  spine pictures almost unreadable. Widths, titles, the ribbon, the check marks, the slots and the pile
  grew with them; the boards and the frame less (36 and 32 px), so they stay boards, not beams. Bigger
  rows mean a bigger painted strip: the first paint of a wood takes longer (it's sliced, the page stays
  responsive). Since #346 this is the Large spine size, below.
- **Spine size is a setting** (#346, Plugin API 49): Settings → Display → Shelf spine size
  (`shelf_spine_size`, personal, on the server so it's the same on every device), Small / Medium / Large:
  196, 368 and 490 px tall (156, 293 and 390 on a phone). The owner chose Settings over the Shelf options
  menu, fixed steps over a slider, and **Medium as the default**: Large was a bit too big for every day.
  Small is the first size, Large the 2.5 times one; the boards and the frame go 24–32–36 and 24–28–32 px.
  Everything else (widths, titles, ribbon, marks, slots, pile, the board's shadow) is drawn in
  `--bc-px` = 1 px × the size / Large, with the ribbon, the check and the small labels kept no smaller
  than on the first shelf. Sizes are `SHELF_SIZES` in series_page.js; the wood is painted and cached
  per row height, so each size paints once. `MangaVibe.series.shelfSize` gives the size to a view.
- **Marks**: a ribbon on a volume partly read, a check on the board under a read one, dashed slots for
  missing volumes (Shelf options can hide them), a pile of booklets for loose chapters. Clicking a spine
  opens the volume: its files, Read / Continue at the first unfinished file, Mark read or unread.
- **Marking a volume marks its `also` files too** (the chapter files its volume file already holds), so
  the series' unread count and Continue agree with the shelf; all in one go with one reload
  (`MangaVibe.series.markBooks()`). The dialog finds its volume again after each reload, so it shows
  the new state. Overlapping loads can't land out of order any more (only the newest is used).
- **Options per browser** (`series-shelf-wood`, `series-shelf-missing`): oak, walnut, birch or painted
  white, and whether to show missing volumes. The owner said some options may still move.
- **Extras** stand after their volume, or at the end; files without numbers at the very end; a single
  unnumbered file of a one-volume series is volume 1 (as collection() counts it).

### The books view per series (Plugin API 45)

- **Each series keeps its own view**: one series on the shelf, another as a grid or a list. The owner
  asked for it kept on the server, so every device shows a series the same way: `series_state.book_view`
  (migration 22), each person's own like favorites, `null` when not picked.
- **A default in Settings → Display** (`series_book_view`, personal, Grid at first) for the series
  without a pick. Picking the default view on a series page clears that series' own, so it follows the
  setting again; changing the setting moves every series that has none.
- **The old per-browser choice (`series-book-view`) is no longer read**: a browser's single choice can't
  say which series it was for. The shelf's wood and missing-volume options stay per browser.

### All pages: the images on the series page (Plugin API 124, migration 36)

- **Picked for a whole library** (Settings → Libraries → Show books as, `shelf.book_view`, through the `book_view()` hook),
  for libraries of galleries and art books. It goes before a person's Settings → Display; a view picked on a series
  goes before both. It isn't a choice in Settings → Display: for every library at once it's rarely wanted.
- **A series with several books has a part for each**, and only the book reading goes on in starts open: fifty chapters
  stay a short page, and the server doesn't make thousands of pictures at once. A single book has no heading.
- **A click reads from that image, also one before the place saved.** The place then moves there, like a bookmark's.
- **Nothing new is stored**: the pictures are the reader's page grid's (`w=200`), in the page cache with its size limit.
- **Back from the reader the series page is where it was left** (every view), with the same parts open: the images would
  start from the top again. Opened from anywhere else it starts at the top, with the part reading goes on in.
- **The page being read doesn't wait behind the small pictures** (`SMALL_PICTURES` in `app/api/books.py`): behind an HTTPS
  proxy a browser asks for all of them at once. Letting the unfinished ones go in the browser when the reader opens was
  tried and did nothing: the server made them all the same.

### Spine pictures (Plugin API 46, migration 23, step 3)

- **What a spine shows**, from the first file of its volume: the book's own picture; else the cover the
  book chose; else the series' choice; else the volume's cover (its first page, the default). The
  series' poster is the fallback the owner asked for when the files start with credits pages or
  placeholders, for the whole series (`series.spine_from`, Shelf options) or one book
  (`book.spine_from`, the volume dialog). Picking the series' own choice for a book stores `null`, so
  the book follows later changes of the series.
- **Own pictures are per book, never one for a whole series** (the owner's call in the mockup). They
  go through the posters' checks (app/posters.py) and are re-encoded to WebP at most 900 px tall; the
  original isn't kept. One that isn't tall and narrow (width / height outside 0.05–0.35, what the shelf
  draws without cutting much off) is refused: a cover or a photo of a whole shelf would make a
  meaningless spine. The shelf keeps a picture's shape (`cover`), never squashes it.
- **A book's choice is saved before its picture is removed**: switching a book with its own picture to a
  cover deletes the picture only once the choice is stored, so a failed save can't lose it.
- **Stored as covers/spine-<book id>.webp**, next to the posters, so a backup carries them without a
  format change; `book.spine_picture` keeps the shape (`ratio`: the spine is as wide as the picture says)
  and a version for the browser's cache. They go when the book's other files do (deleting a series,
  purging missing books).
- **Library data, not personal**: one choice for everyone, set by admins, like the poster.

### Series that are only chapters (Plugin API 48, migration 24, step 4)

- **A volume list says which chapters make up each volume** (app/volume_lists.py), for chapter files
  without a volume number. Best source first: the owner's own split (`series.volume_split`), MangaDex's
  volume list (`series.volume_list`), a guess. The owner's always wins: it's what they decided.
- **MangaDex is asked in the background**, never while a page waits: the bookcase request starts it
  (only for a series with chapter files to place, a MangaDex id that is a real UUID, and no fresh list)
  and says `pending`; the page asks for the bookcase again a few times. Through the metadata HTTP helper
  (its rate limit, its generic user agent; background requests give way to the owner's). Kept 30 days;
  a failed ask waits 6 hours. Only the series' MangaDex id leaves the server.
- **The guess only with both counts** (a volume count and a chapter count, finished series usually have
  both): evenly by chapter number, or by the files' pages when every chapter is here. Without them
  there's no guess: a wrong grouping is worse than a pile of loose chapters. Guessed volumes show "≈"
  and a dotted line; the dialog says where each grouping came from.
- **Where a chapter file goes**: in a MangaDex volume only when its first and last chapter are among the
  numbers MangaDex lists for it (user-entered data has strays: "volume 1: 1-6 and 150" mustn't pull
  7-149 in); in a range (the owner's, the guess) from its first chapter up to the next volume's first,
  so a 6.5 between 1-6 and 7-12 lands in volume 1, but a gap the owner left stays a gap. A guess never
  puts chapter files inside a whole-volume file's `also` (if it's wrong they'd vanish from the shelf);
  they stay loose. A stored MangaDex list is used only for the MangaDex id the series has now. A listed
  volume number far past the count (more than 20 past it) is left out. MangaDex is asked only when
  chapter files are left over after the files' own numbers, and the page asks again with growing waits
  (about three minutes) while the answer is on its way. Chapters past the list (newer than the last
  volume) stay loose. A listed volume short of chapters is `partial` (striped),
  counted against the source's own chapter numbers (MangaDex) or the whole numbers in its range. The
  list's volumes that aren't here are empty slots; past them, loose chapters still stop the slots.
- **The owner's split is set from Shelf options ("Chapters in volumes…")**, not the Edit dialog as the
  plan said: it belongs with the shelf, and the dialog starts from the list in use, so the owner only
  fixes what's wrong. Ranges in volume order ("1-6, 7-12, 13-17"); checked on the server (in order, no
  overlap, at most 500).

## Several files at once on the Files tab (Plugin API 47, issue #340)

- **One request**: `PATCH /api/series/<id>/books` with `{ ids, volume | extra | hidden | reset }`, so
  the series is re-sorted once and the activity log gets one `books.changed` entry, not one per file.
  Every id must be a file of that series, or nothing changes (404).
- **The override rule is the server's**: a volume or extra that the file name already says is stored as
  "none" (it keeps following the file name), like the single-file form does in the page. `volume: null`
  and `extra: null` go back to the file names'. No bulk chapter edit: chapters are per file.
- **Ticking, not a mode**: a checkbox on every row (admins, two files or more). Shift+click ticks the
  range from the anchor (the file clicked last without Shift) and takes the anchor's state; another
  Shift+click from the same anchor grows or shrinks that range again, like a file manager. A phone has
  no Shift: the bar's **Range** button makes the next tick a range. A long-press was left out: it fights
  the browser's own menu on a checkbox.
- **The bar** sticks under the top bar while the list scrolls: Set volume in it (the main case), the rest
  (clear volume, extra or not, hide or show, file names again) in its ⋯ menu.

## The books' order by hand (Plugin API 90, issue #530)

- **Only the moved book is kept as placed**, so the pins show what was moved by hand and Reset position means
  something. The page sends the whole new order and says which book moved; without that the server takes the
  fewest books that explain the order.
- **A place is "right behind that book", not a number**: `sort_override` holds the id of the book before it (0:
  the start). With a number, a volume 2 found later would push a side story put after volume 3 to before it. If
  the book it's behind isn't there (missing, or replaced by a newer revision), the place is where that book would
  be, so it's right again when the file comes back; when it's deleted for good, the book before it now takes over.
- **A new file of a placed book takes over its place**: a newer revision, or the same numbers under another name
  once the old file is gone.
- **Moved and straight back is no move**: nothing is saved and no pin shows.
- **Resetting one leaves the others where they are**: a book placed behind the reset one is placed behind what
  that one was behind.
- **Older revisions can't be moved**: they're hidden from reading and listed last.
- **The shelf** arranges volumes by number, so an item only leaves its place there when all of its files were
  placed by hand: it then stands behind the item with the book before it.
- **A handle, with pointer events**, not HTML drag and drop, which does nothing on touch. A line shows where the
  row would go and the list changes once, on the drop. Arrow keys on the handle move it a step; a run of
  presses is one save (and one entry in the activity log). Escape puts a dragged row back.

## The Shelf view as 3D books, turned from covers to spines (issue #351)

The owner first wanted a separate Covers view (leaning books), then merged it into the Shelf view after a
few mockups: Grid, List and Shelf stay the three views, and one **Turn** angle stands the shelf's books
anywhere from covers out (0°) to spines out (90°, the Shelf view as it was).

### The 3D books (step 1, no API change)

- **A box drawn in the page**, no image files: the cover on the front, the spine on the right (as manga are
  bound), the paper on top with uneven sheet lines, the fore-edge on the left. Width = height × 0.7, the
  thickness the spine's width as before. `bookcase.css`: `.bc-book` is the slot (its own `perspective`,
  the eye above the row, so the paper on top shows), `.bc-box` the box, `.bc-face`s its sides.
- **Turned around its middle** (`rotateY(-turn)`: the spine side comes forward) and set back by half its
  depth, so its front-most corner is at the board's edge; closer, the perspective made it bigger and sank
  it below the board. The slot is `d·sin + w·cos·(1 − overlap)` wide, CSS `sin()` / `cos()` (fine in
  Firefox); each book sits over the one after it (a falling z-index).
- **Hover, focus or a first tap** pulls a book out and turns it partly towards you (`turn × 0.4`), so a
  spines-out shelf shows the cover too; the second tap opens it, a key opens it at once. Reduced motion:
  only a highlight.
- **Nothing between the bookcase and the books may clip** or set a filter or opacity: that flattens the 3D.
  A book pulled out at a row's end would scroll the page sideways, so `.bookcase-view` clips sideways,
  outside the 3D.

### The Bookshelf settings (Plugin API 50, step 2)

- **Set once, for every series**, each person's own on the server: `shelf_turn` (0–90°), `shelf_height`
  (160–520 px), `shelf_overlap` (0–55 %, only while covers show), `shelf_eye` (view from above, 0–420 px)
  and `shelf_wood`. Defaults are the Shelf view as it was (90°, 368 px, 30 %, 140 px), in walnut: the
  owner's pick for the default wood in the issue (the old per-browser default was oak).
- **`shelf_height` replaces `shelf_spine_size`** (#346): a saved Small / Medium / Large reads as 196 / 368
  / 490 until a height is saved (`_shelf_height()` in app/api/system.py; nothing is rewritten). The
  sizes of the room above, the board and the frame go through those three on straight lines.
- **One Bookshelf row in Settings → Display**, closed at first with a summary; open, a one-row bookcase
  of 16 made-up sample books (drawn on canvases, nothing from the library, an uploaded-spine and an
  uploaded-cover example and the marks) and the controls. Everything shows live; nothing is stored until
  Save; Undo changes and Defaults; closing keeps the changes. The owner disliked a preview that switched
  between two views; with one merged view, one preview.
- **The wood moved from the series page's Shelf options to the setting** (one wood for every series); the
  old per-browser `series-shelf-wood` is no longer read. Shelf options keeps the missing volumes and the
  spines' pictures, and links to the setting.
- **The bookcase's drawing is the core's** (`js/bookcase.js`, `MangaVibe.bookcase`): the sizes, the wood
  painter and its cache, the custom properties, the sample books. The Shelf view and the preview share
  it, so a wood painted in one is there for the other; `MangaVibe.series.bookshelf` is the person's look.
- **The kit's x-field** leaves fields inside `[data-own-fields]` alone, so the row's panel keeps its own
  labels.

### Cover pictures (Plugin API 51, migration 25, step 3)

- **The front has its own picture choice, apart from the spine's**: the series' `cover_from` (each
  volume's cover or the poster), a book's `cover_from` (`null`: as the series) and a book's own uploaded
  `cover_picture`; `spine_from` and the spine picture stay as they were. The owner wanted both: a spine
  cut from the poster can sit on a book whose front shows its own volume's cover.
- **The same machinery as the spines** (app/spines.py, now for both kinds): checked as the posters are,
  re-encoded to WebP at most 900 px tall, the original not kept, `covers/cover-<book>.webp` (so a backup
  carries it), a new version per upload. An upright picture only (width / height 0.4–1.1): it fills the
  front, cropped to fit, so a spine strip or a landscape photo is refused rather than cut to nothing.
- **Set where the spines are**: Shelf options gets "Covers show" next to "Spines show", the volume dialog
  a Cover picture row above the Spine picture one (and shows the front it chose).
- **Demo**: Starlight Courier's volume 3 has an uploaded "special edition" cover; the build records
  `/api/books/<id>/cover` for the books that have one.

### Where the ribbon shows (Plugin API 53)

- **One ribbon, not one per face**: the volume being read had a ribbon on the spine and one on the cover,
  each showing while its face did, so a turned book showed two; the owner found that looked bad.
- **The person picks** in Settings → Display → Bookshelf (`shelf_ribbon`): "Where it shows more" (the
  default: the spine from a 45° turn, else the cover), "On the spine" or "On the cover". Decided by the
  saved turn, not the hover's extra turn, so a ribbon doesn't jump faces when a book is pulled out.
- **Done in CSS**: both ribbons stay in the markup; `caseStyle()` sets `--bc-rib-spine` / `--bc-rib-front`
  to `block` or `none`, so plugins drawing the bookcase get it without changing their markup.

### Whole books inside the frame (Plugin API 95, issue #577)

Reported for phones; the owner wanted it at every width.

- **The Settings preview has only the books that fit**, not a row cut off at its edge, and always the one
  being read, so the ribbon's setting shows: with room for one cover, that's volume 4.
- **A row keeps room for its books' whole covers**, on the series page too: the last one reached over the frame
  by the part the next book would have hidden. `rowEnds()` works out where each row ends; CSS can't tell a
  row's last item, and room kept on every row would send missing volumes to a new board for nothing.
- **A width growing by no more than a scrollbar is ignored** (`watchWidth()`): the books' height follows the
  width, so the page's scrollbar could come and go without end.
- **The preview's label is above the bookcase**, as there's no room over the books. It says "tap" where the
  screen has no hover, whatever its width.
- **The spine's ribbon is shorter than the cover's**, so more of the title shows under it.
- **On a phone (up to 560 px) everything on a book follows the height it has there**, not the setting's: the
  spines' widths, titles and the ribbon were a computer's on shorter books. And one book always fits between
  the frame's sides: `sizes()` takes the bookcase's width and lowers the books for it (Large at 360 px: 320
  instead of 390 px).

## Windows installer (issue #365)

MangaVibe on Windows without Docker Desktop: `MangaVibe-<version>-setup.exe` (#366 #368 #369 #370 #371).
Docker stays the main way to run it on servers and NASes.

- **Not frozen.** No PyInstaller or Nuitka `.exe`: a single frozen file can't swap its own code, so
  auto-update and plugins with their own packages would stop working. The installer brings a
  standalone Python, 7-Zip, uv and the app as plain `.py` files, and the updater works as in the
  container: `code\<sha>`, `current`, `previous`, `failed`, going back, the database copies.
- **python-build-standalone**, the build uv installs: full and relocatable, pip and venv included.
  Not the official "embeddable" zip, which is cut down and needs `._pth` tweaks. Pinned by checksum in
  `windows/make-folder.py`, like the Dockerfile's 7-Zip.
- **Per user, no admin:** `%LOCALAPPDATA%\Programs\MangaVibe`, data in `%LOCALAPPDATA%\MangaVibe`
  (the `/data` volume). The updater, `uv pip install` into `code\<sha>\deps` and plugins can all write
  there, with no UAC prompt.
- **The install folder takes the image's place.** `windows/launcher.py` is the entrypoint: same rules
  for `code\current` and failed starts, and it tells the app `MANGAVIBE_INSTALL`, so `base\` is the
  image's copies and `app\` the built-in code. A version that changes `launcher.py`, `desktop.py` or
  `make-folder.py` "needs a new installer", as a changed Dockerfile needs a new image.
- **The app runs as the launcher's child**; `updater.restart()` exits with 75 there instead of
  `execv`, and the launcher starts the newly chosen code. Quit asks it to stop on stdin, so it shuts
  down as on Ctrl+C. A job object ends it with the launcher. The launcher itself is standard library
  only, so it works even when the packages are broken.
- **An app, not a browser tab** (owner's choice): pywebview on WebView2, the Chromium that comes with
  Windows, so no browser is shipped (Electron would add ~150 MB). Closing the window keeps the server
  in the tray for phones (owner's choice); Quit in the tray stops it. Without WebView2 the tray opens
  the browser.
- **Only this PC by default** (`host` 127.0.0.1): a laptop on a café's Wi-Fi doesn't show its library
  to the room. "Let phones and tablets on my network connect" in the setup sets 0.0.0.0.
- **Inno Setup, unsigned for now.** SmartScreen warns ("More info → Run anyway") until code signing
  seems worth paying for; the docs say so, and each release has the installer's `.sha256`.
- **Built and tried with every release** (`.github/workflows/windows.yml`): silent install, the app
  started through `launcher.py --headless`, silent uninstall. That try found that Inno runs the page
  checks in a silent install too, where a plain `MsgBox` waits forever: only `SuppressibleMsgBox` may
  be reachable then.
- **Not done:** Mac and Linux installers (Docker covers Linux), the Microsoft Store or winget (maybe
  after signing), running as a Windows service (it runs while you're signed in). Mac and Linux came
  later, see "Desktop apps for Mac and Linux".

## Desktop apps for Mac and Linux (issues #375, #376)

The Windows app's model for the Mac (`.dmg`) and Linux: a standalone Python, the code as plain
`.py`, updates in the data folder.

- **One launcher, one window module per platform** (#375 step 1). `windows/launcher.py` moved to
  `desktop/launcher.py`; the few things that differ (data and log folder, the "can't start" dialog,
  tying the app to the launcher) are behind `sys.platform` there. The window and tray are
  `desktop/windows.py`, `desktop/mac.py` and `desktop/linux.py`; the launcher loads the one for its
  platform, and without one opens the browser.
- **What the three window modules and builds have in common is written once** (#553): `desktop/shared.py`
  (the pages before MangaVibe answers, a second start, the window's place, the tray menu, quitting; a
  `DesktopBase` each platform's `Desktop` builds on) and `desktop/building.py`. The price is that a change
  there needs a new installer on all three; what only one toolkit needs stays in that platform's file.
- **Only the platform's own files ask for a new installer.** `INSTALLER_FILES` has a list per
  platform: what all three share, that platform's window module and its build script. A Mac-only fix
  doesn't stop Windows updating by itself. `"install"` in `GET /api/update` is `docker`, `windows`,
  `mac` or `linux`, so the "needs a new installer" texts link to the right download.
- **3.19.0 Windows installs need the new installer once** (owner's choice): the move changes the
  files they compare. Keeping frozen copies of the old `windows/` files in the repo forever would
  have avoided it, for ~1,250 lines of dead code. The installer removes the old `desktop.py`.
- **Folders:** Mac data in `~/Library/Application Support/MangaVibe`, the log in
  `~/Library/Logs/MangaVibe` (Console.app shows it); Linux data in `$XDG_DATA_HOME/mangavibe`
  (`~/.local/share/mangavibe`). `DATA_DIR` wins everywhere, and then the log stays with the data.
- **SIGTERM on Mac and Linux** (logging out, systemd) stops the app the clean way, like Ctrl+C; on
  Windows the job object still does that.

### The Mac app (#375: PRs #377, #378, #379, #380, #381)

- **Two .dmg files, not a universal app:** `-mac-arm64.dmg` and `-mac-intel.dmg` (about 70 MB each).
  A universal app would double the download for nothing. 7-Zip's `mac` build turned out to be arm64
  only; Intel gets its `mac-x64` build.
- **A real program in `Contents/MacOS`** (`mac/stub.c`), not a shell script. The first version
  exec'd `Resources/python/bin/python3` from a script. The window and the Dock worked, but on macOS 26
  that process isn't MangaVibe.app to the system and got no menu bar icon. The stub loads the app's
  `libpython` and runs the launcher in its own process, as py2app does. Building needs clang (Apple's
  command line tools). The launcher starts the app itself on the real `python3`.
- **Nothing writes into the app**, or its signature breaks and Gatekeeper refuses it: code updates
  go to `DATA_DIR/code` (as on Windows), bytecode to `~/Library/Caches/MangaVibe`
  (`PYTHONPYCACHEPREFIX`, set by the stub). CI checks the signature again after running the app.
- **Window and menu bar on one loop:** pywebview on WKWebView (part of macOS, nothing shipped) and
  an `NSStatusItem` from PyObjC. AppKit allows one main loop, so pystray's own can't be used. Closing
  the window hides it; the Dock icon or opening the app again shows it (LaunchServices sends the
  running one "reopen", no second process). **Every Quit** (the menu, ⌘Q, the Dock, logging out,
  SIGTERM) goes through `applicationShouldTerminate:`. It stops the app and waits for the
  launcher's restart loop, because there's no job object on a Mac to take the app along when the
  process ends.
- **Start at login is a LaunchAgent** that runs `open -g -b <bundle id> --args --tray`: by bundle
  id, because the app may have been ticked while it ran from the .dmg or a Gatekeeper copy
  (AppTranslocation), or be moved later. `SMAppService` would need a Developer ID.
- **A first-run page instead of a wizard:** a .dmg has no installer to ask for the folders, the port
  and "phones and tablets", so the window asks on the first start: no `launcher.json`, nothing from
  the environment, no database yet. The launcher waits for it and skips its port checks meanwhile.
  The page checks the port.
- **The .dmg is made with dmgbuild** (hash-pinned, installed for the build only), which lays out the
  Finder window (background, icon places) without scripting Finder, which a CI runner can't.
- **Ad-hoc signed, not notarized, for good** (owner's call, 2026-12-05): Apple Silicon needs a
  signature, and notarization needs the $99/year Developer ID, which the owner won't pay just to
  remove a warning. Gatekeeper therefore asks once per download (System Settings → Privacy &
  Security → Open Anyway); the .dmg's background and the docs say so, and the Mac install page calls
  it a known issue.
- **Tried on runners, not by hand** (no Mac at hand): `mac/try-app.py` installs from the .dmg and goes
  through the update rules, the window and the menu bar icon (as windows on the screen), a second open,
  Quit and the first-run page, on macOS 26 (Apple Silicon) and 15 (Intel), with screenshots. Since
  macOS 26 menu bar icons are Control Center's windows, not the app's.
- **Apple Silicon is built by hand only, for now** (owner's call, 2026-12-25, #579): GitHub often had no
  free arm64 Mac runner, so the job failed after 15 minutes, pull requests went red, and releases got no
  Mac file at all. Releases and pull requests build Intel only; a run by hand of the Mac app workflow
  builds both, and each `.dmg` is attached even if the other one failed.
- **Not done:** notarization and a Developer ID (decided against, above), Homebrew, the Mac App Store, a frozen app, running with
  no one logged in (a LaunchDaemon).

### The Linux app (#376)

- **One folder for every distribution** (x86_64 and aarch64): python-build-standalone and manylinux
  wheels only need glibc 2.17+, and 7-Zip is the static `7zzs` the image uses. Tried on Debian 11,
  AlmaLinux 8, Fedora 41, Arch and Ubuntu 24.04. musl (Alpine) and 32-bit systems can't run it:
  the start script says so and points to Docker.
- **A shell script starts it** (`linux/mangavibe.sh`), not a compiled program as on the Mac: Linux
  has no app bundle to be recognised as, and the window's class comes from GTK
  (`GLib.set_prgname`).
- **Bytecode is made at build time**, so nothing is written into the folder (the AppImage is
  read-only). A cache in `~/.cache` (`PYTHONPYCACHEPREFIX`) was the first try: it fills up with a
  copy per start, because each start mounts an AppImage at a new `/tmp/.mount_…` path.
- **The window and tray use the system's GTK** (#376 step 2): pywebview on WebKitGTK, pystray's
  AppIndicator backend. Shipping WebKitGTK would be huge and tied to one distribution's libraries.
  PyGObject (GTK for Python) has no ready-made Linux wheels, so the build compiles 3.50.0 (the
  last on girepository-1.0, what pywebview's `[gtk]` names) for the app's Python, against
  the build system's GLib, without pycairo. It loads the system's libraries at run time. The window
  packages are pinned in `make-app.py`, not `requirements.txt`, which the Docker image uses too.
- **How old a system the window reaches:** built on Ubuntu 24.04, PyGObject would only load on
  equally new systems. Two fixes: libffi is copied next to it (RUNPATH `$ORIGIN`, as manylinux
  wheels do: Debian 11 has `.so.7`, newer ones `.so.8`), and GLib's headers are held to the 2.64 API
  (`GLIB_VERSION_MIN_REQUIRED`), or they pick `g_assertion_message_cmpint` (2.78). What remains is
  GObject introspection 1.72, which PyGObject picks at build time. So the window needs Ubuntu
  22.04, Debian 12, Fedora 36 or newer (tried: 22.04, Debian 12, Fedora 41). Older systems (Debian
  11, RHEL 8) can't load it, say so in the log, and get the browser. Building on an older system
  would trade that for more build trouble, for distributions that are past or near their end.
- **…and how new:** the newest systems (Ubuntu 26.04) moved to GLib's own girepository-2.0 and no
  longer install `libgirepository-1.0.so.1` with GTK. The build keeps the build system's copy in
  `gi/fallback`. `desktop/linux.py` loads the system's copy if there is one (it matches the system's
  GLib), else that one, with `GI_TYPELIB_PATH` set to the system's typelib folders (`/usr/lib64` on
  Fedora). PyGObject 3.52+ (girepository-2.0) would fix the newest systems but lose Ubuntu 22.04 and
  Debian 12 (GLib < 2.80). CI builds on 24.04 and runs that same build on the newest Ubuntu too;
  by hand also on Fedora 41.
- **GLib 2.86+ moved `unix_signal_add` to `GLibUnix`:** both are tried, with Python's own handlers
  and a GLib tick as the last resort.
- **Whatever is missing is left out quietly:** no WebKitGTK → the browser (the tray has the rest);
  no tray (no AppIndicator library, or nothing on the desktop that shows tray icons: plain GNOME) →
  closing the window quits, as most Linux apps do; no desktop at all → the browser, or `--headless`.
  The tray counts only when a StatusNotifierWatcher is on the session bus; otherwise its icon
  would exist but be nowhere to be seen.
- **Quit stops the app first and waits for the restart loop**, as on the Mac (no job object on
  Linux). SIGTERM and Ctrl+C go through `GLib.unix_signal_add`: Python's own handlers don't run
  while GTK's loop waits.
- **Start at login is `~/.config/autostart/mangavibe.desktop`** (XDG autostart, which every desktop
  reads). From an AppImage it runs the AppImage file (`$APPIMAGE`), since the mount path changes.
- **Tried under Xvfb in CI**, with a stand-in StatusNotifierWatcher on D-Bus. That checks the tray
  icon registers and its menu works (Start at login, Quit) without a real desktop.
- **The AppImage and the tarball are one folder** (#376 step 3). The build's folder is also the
  AppImage's AppDir (`AppRun` is a link to `mangavibe`), so both run the same files. appimagetool
  and the runtime are pinned releases (1.9.1, type2-runtime 20251108). Left alone, appimagetool
  fetches the newest "continuous" runtime. That runtime is static, so the AppImage needs
  `fusermount3` (there on every desktop with FUSE), not the libfuse2 older AppImages needed.
- **The tarball installs for one person, without sudo:** `install.sh` copies the folder to
  `~/.local/opt/MangaVibe` (first next to it, then swapped, so a full disk leaves the old one), asks
  a running MangaVibe to quit first, and adds the menu entry, its icon and `~/.local/bin/mangavibe`.
  It asks through the window's listener (`--quit`); one without a window, a service, or a run over
  SSH can't be asked, so it then sends that install's launcher SIGTERM, which stops the app just as
  cleanly. It stops only when MangaVibe still runs 30 seconds later.
  It writes the entry through `desktop/linux.py`, so the app and the script write the same thing.
  It only ever removes a folder that has MangaVibe's `base/sha`, `launcher.py` and `mangavibe`.
- **The first-run page is the Mac app's**, with "this computer". From an AppImage it also offers the
  menu entry, since an AppImage has nothing that installs one. The entry and autostart run the
  AppImage file (`$APPIMAGE`). After the AppImage is moved, its next start rewrites them, but only
  entries MangaVibe wrote (`X-MangaVibe-Program=`) for an AppImage, or for an installed folder
  that is gone. Trying an AppImage once doesn't take the menu away from an install.
- **Built with every release** (#376 step 4), pre-releases too, like the Windows and Mac apps:
  four files (AppImage and tarball, x86_64 and aarch64) with their `.sha256`. They are attached only
  after both kinds were tried on their runner and the x86_64 ones on the newest Ubuntu too, so a
  release never offers a download that didn't start. The Development channel has none.
- **Docker stays first in the Linux guide** (#376 step 5): it's what most Linux people run, and the
  only way on a NAS. The app is for desktops and small boards without Docker. A box without a
  screen can still run the tarball as a `systemd --user` service (`--headless`, settings from the
  unit's `Environment=`, `KillMode=mixed` so the launcher stops the app the clean way,
  `loginctl enable-linger`); the guide shows the unit instead of shipping one.
- **Not done:** .deb/.rpm, Flatpak/Flathub, Snap, AUR (one AppImage and one tarball cover every
  distribution; a package can come if people ask), a system-wide service under its own user
  (Docker covers servers), 32-bit and musl builds, a frozen binary (it would stop updates and
  plugins, as on Windows).

## Needs attention: one Settings page with tabs (issue #435, Plugin API 65)

- **One entry instead of one per list.** The lists are usually empty, and plugins can add more (#219), so
  six or more rows of Settings were mostly zeros. Library's card now has one "Needs attention" row with the
  total, dimmed at 0 and red when a list that is an alert (Errors) has rows. The page has a tab per list
  (the kit's `x-tabs`), each with its own count in the same styles; on a narrow screen they scroll sideways.
- **Addresses:** `#/settings/attention`, `#/settings/attention/<list>` or `?tab=<list>`. Without a list it
  opens the first one with rows, alerts first (all empty: the first), and puts it in the address, so that
  tab stays open while its last rows are fixed instead of jumping to the next list. Switching tabs replaces
  the address (Back leaves the page). The old `#/settings/att-<list>` and `#/attention?tab=` redirect.
- `attention` is one of Settings' own page keys now, like `overview` and `att-…` (still reserved, for
  the redirect).
- **Delete series on every list** (Plugin API 109): a series listed there is often one the owner doesn't
  want, and deleting it took a trip to its page. The button says "series" because some lists' rows are files.
  It asks first with the same facts as the series page (folder, files, size), and when the series can't be
  deleted it says why instead of asking.
- **One page of the open list at a time** (issue #647, Plugin API 111): only its rows are loaded, with the counts of
  all the lists in the same answer, so a fixed row and its count change together. The rest of Settings loads counts.
- **A plugin gives all its rows in short, the core cuts them**: ignoring, sorting, "Show ignored" and keeping a series
  together need the whole list, and stay the same for every plugin that way. Only the page's rows are made in full. A
  plugin without the two hooks still works; its whole list is made and cut.
- **A page is about 50 rows, not exactly**: it ends early when the next series doesn't fit, and is longer when one
  series alone has more.
- **Page buttons are a step back, tabs aren't**, as on the library page. A page past the end shows the last one.
- **`GET /api/attention` without the new parameters answers as before**, for other clients.
- **A row for the libraries above the lists** (issue #634, Plugin API 114): All, then each library with its count. It
  doesn't follow the library picked on the home screen, nor change it: it was easy to miss that something was hidden.
  All is what opens; a picked one is in the address (`?part=3`), so a reload and Back keep it.
- **A library's number is its red one**: only the lists that are problems, without ignored rows. The red number on
  Settings is All's, so it no longer depends on a pick made elsewhere.
- **One request counts every library.** The rows are found once and shared out by their series, not asked for per
  library. That also keeps a "same match" group with series in two libraries whole, and under both: filtered by library
  first, neither would have it. So All can be less than the libraries together.
- **The split is a plugin's** (`attention_part()`, the `attention-tabs` slot), as libraries are. The row is a frame of
  buttons, not a second row of underlined tabs, so the two are easy to tell apart.
- **A locked library shows a lock, not a number**, and asks for its password when picked. An address with a library that's
  locked or gone shows All.

## Plugin pages of their own, outside Settings (issue #434, Plugin API 66)

- **Settings is for settings.** New books, Releases, Reading stats, Collections and Want to read were Settings
  pages only because a plugin had nowhere else to put a page; New books' Sidebar entry and Home's "See all"
  opened Settings. A plugin now declares `pages = [Page(key, label, icon, category)]` with its markup in
  `html["page:<key>"]`, and the page is at `#/p/<key>`, with the app's normal layout and no Settings around it.
- **`#/p/<key>`, not `#/<key>`** (owner's choice): a prefix only plugins use, so a plugin's page can never
  clash with a page the core adds later.
- **The look:** a plugin page's section is a card like a Settings page, so the markup (and the UI kit's rows
  in it) moved over unchanged.
- **Phones** (owner's choice): the bottom bar stays Home / Library / Continue / Settings. A page with a
  `category` keeps a row on Settings' overview that opens its own address, and Home's rows link to theirs.
  Those rows aren't in the breadcrumbs' list of neighbours: they're not steps inside Settings.
- **Old addresses:** `#/settings/<key>` redirects to `#/p/<key>` while a running plugin has that page and no
  Settings page has that key, so bookmarks keep working. The moved pages kept their keys for that.
- **Plugin off or gone:** `#/p/<key>` says the page isn't available, with a link Home, never a blank page.
- **Stayed in Settings:** Downloads (offline reading) and Import reading: they're closer to settings.
- Two plugins with the same page key: the first loaded keeps it. A plugin can't put markup straight into
  the `pages` slot: the core wraps each page, so `page` and its visibility are always the same.

## Offline reading when only the server is out of reach (issue #536)

- **Offline means the server doesn't answer**, not `navigator.onLine`: that's true away from home and while the
  server is down, and can be false on the computer MangaVibe itself runs on. The app asks `/api/health`: at the
  start, when the service worker couldn't reach the server, and then every 20 seconds until it's back. Then the
  reading done offline is sent, with no reload.
- **A proxy's 502, 503 and 504 count as no answer.** Its 404 (Traefik's for a stopped container) is shown as it
  is, but removes nothing: saved books and reading waiting to be sent only go on a 403 or 404 while `/api/health`
  answers as MangaVibe.
- **Only `/api/health` decides that the server is down.** A request that fails, or has no answer after 3 seconds
  (a home address asked from elsewhere can take minutes to fail), makes the service worker ask it. When it answers,
  only that request is affected: a NAS waking its disks mustn't cut off the whole app. When it doesn't, for 30
  seconds or until it does, copies are used at once and the API's other requests fail at once, so the app starts.
- **Changes are never given a time limit.** While the server is down they ask `/api/health` first, then take as
  long as they take: one that's cut off is still carried out, and would be done twice.
- **Mark unread fails when the server is away**, rather than being kept for later: what's kept is only sent forward.
- **Android: a Read offline button**, not straight to the saved books: "can't reach" also offers the other
  servers, and the app can't tell whether anything is saved. It opens `/?offline`, which uses the copy without
  trying the server again. Hidden where nothing can be saved: a plain http address opened without the relay (below).

## Android: offline reading without HTTPS (issue #538)

- **A relay inside the app** (`Relay.kt`). A WebView keeps nothing for a page over plain HTTP, but trusts one
  from the phone itself. So for an `http://` server it opens an address on the phone, and the app passes the
  requests on. Not `shouldInterceptRequest`, which doesn't give the body of a POST. HTTPS servers are opened directly.
- **Each server has its own address**, `127.x.y.z:28090` made from a hash of the server's: what a page keeps
  belongs to its address, and cookies ignore the port, so two servers on 127.0.0.1 would share logins. It must
  never change, or everyone's saved books are gone (`RelayTest` has a fixed example).
- **Only the app's WebView is answered:** it gets a random cookie, new each time the app starts. Other apps on
  the phone can reach the address, but get a 403. The Host is checked too, against a website whose name points there.
- **When the address is taken** by another app, the server is opened directly, as before, without offline reading:
  whoever has the address would get the login otherwise.
- **The server sees its own address** (Host, Origin, Referer), so its cross-site check and the links it makes stay right.
- **A server that's off is a 502**, which the web app already takes for "out of reach" (#536).
- **Nothing is carried over** from before: people on plain HTTP log in once more, and what was kept only on the
  phone (per-series reading options) starts fresh.

## Guards in front of the routes, and what accounts may do (app/guards.py, Plugin API 91)

- **One guard for a series, book or link** (`ItemGuard`), which LockGuard and ContentGuard fill in. It reads the id
  with the same parser as the route, so what the guard checks and what the route opens are always the same item.
  In the SDK, so other plugins needn't match addresses themselves.
- **Without a login, only the server's own names** (`HostGuard`): an IP address, one word, the home network's
  endings, Tailscale's names, and the ones in `ALLOWED_HOSTS`. An environment variable and not a setting: whoever
  could change the setting would have to be let in first.
- **With a login any name works.** The browser sends the login only to the name it was made on, so people with
  accounts and a domain of their own have nothing to set up. The first account can only be made on an own name,
  since that needs no login.
- **Import reading asks only allowed servers for everyone but admins.** The server is asked from inside the home
  network, so an admin lists the ones other accounts may name (the plugin's *Servers everyone may use*, empty at
  first). Private addresses aren't blocked, since a home Komga has one. A redirect to another address is refused for
  admins too: it would be sent the person's key.
- **One change to the accounts at a time, from the database** (`accounts.core.changing`), and the cache is cleared
  after the commit. What a request read before a change never fills the cache after it.
- **Logging out ends that login on the server**, not only in the browser: its signature is kept in the accounts
  setting until it would have run out. Each login's token is its own, so the account's other devices stay in.
- **Over HTTPS the login and unlock cookies are `Secure`, under another name** (`__Host-…`, `app/login_cookies.py`).
  With one name, logging in over HTTPS would stop plain HTTP logins at the same address, which many use at home.
  The page's `Origin` says whether it's HTTPS, since not every reverse proxy does.
- **New passwords have at least 8 characters**; shorter ones from before keep working. Library passwords have no
  minimum: they're shared at home, like a PIN. Changing a password counts wrong tries together with the login.
- **Wrong tries are kept for 5000 names at most.** The ones with the fewest go first, so making up names doesn't
  clear the count of an account someone is guessing at.
- **Where the files are is for admins**: folder paths are `null` for everyone else, Needs attention is refused, and
  a damaged file's message has its name instead of its path.
- **`/api/health` answers on any name**, so the Android app and offline reading don't take a refused name for a
  server that's down; the page itself then says what to do.

## Faster pages, after the review (#544–#549)

- **Posters are kept for a year** under their version (`?v=`, the poster file's time in milliseconds). Only when
  the version asked for is the poster's now: an older address, or a series without a poster of its own (its first
  book's thumbnail, the empty picture), is asked for again after a day, as those change under the same address.
- **The book list keeps all its fields.** 1,500 books are 736 KB, but 27 KB gzipped and about a millisecond to
  parse on a PC, and plugins may read any of them. What was slow was finding who does the `book:label` job for each
  book: `job_asker()` looks once for a whole list.
- **Many series are marked read together** (`_apply_read`): their books in one query, the changes in batches. Plugins
  hear the same events in the same order.
- **Needs attention needed nothing**: the 173 ms were from a made-up library whose series had no stored numbering,
  so all of it was worked out for each request. With it, as after any scan, the page takes 18 ms.
- **Scripts aren't minified**: gzip does most of it, and it would need a build step.

## Hardening, after the review (#550–#552)

- **Dashboards at home keep working** (`app/security_headers.py`): people do show MangaVibe in a frame. The page may
  be framed by anything on the same server (any port) and by the home network's names; other addresses go in
  `FRAME_SITES`. An environment variable, like `ALLOWED_HOSTS`. Tailscale's and FRITZ!Box's names aren't in it: those
  can be public websites. `X-Frame-Options` can't say any of this, so only `frame-ancestors` is sent.
- **The rest of the Content-Security-Policy is only reported**, in the browser's console. With inline scripts, Alpine
  and `new Function` it can't forbid either of those, so all it would stop is code and requests to other sites,
  which a plugin may need. To enforce it, the plugins have to be looked at first.
- **Links and pictures on other sites don't learn the address** (`Referrer-Policy: same-origin`). Not `no-referrer`:
  the browser then sends `Origin: null` with some changes, which CrossSiteGuard refuses.
- **Downloads stop at a size** (`read_up_to`, `app/metadata/http.py`): 32 MB for a file (`ctx.http.get_bytes`; a
  plugin can ask for more, Plugin API 92), 200 MB for the app's own update. The update is about 4 MB; its limit is
  that far off because a version above it could never be installed by the ones before it.
- **One table says what each setting can be** (`app/api/setting_rules.py`). A value from before it is left as it was
  saved. The choices are the ones Settings offers and a test compares the two, so neither can fall behind.

## Notifications: an inbox the app and plugins send to (issue #513)

- **Per person** (owner's choice): a notification for everyone or the admins is a row for each account, so each
  reads and deletes their own. Sending to "all" or "admins" asks the plugin that keeps the accounts; without
  accounts, the owner.
- **In the core, not a plugin:** the app's own senders (updates, scans, problems) need it whatever plugins are
  on, and the bell must always have something to poll. Table `notification`, `app/notifications.py`,
  `/api/notifications`.
- **Texts in the reader's language:** stored as the English msgid plus values, translated when listed (like the
  activity log's kinds). Plural titles need a plural .po entry, so there is `Nn_(singular, plural)`, which the
  extractor reads as one.
- **Replace by key**, per sender and person: "1.9 is out" replaces "1.8 is out" instead of piling up, and comes
  back unread at the top. A person who deleted it gets a new one.
- **Categories:** the app's four (updates, plugins, library, problems) plus the plugins' own,
  `notification_categories`, named `<plugin id>.<key>` so they can't clash. A gone plugin's notifications stay,
  listed under that name.
- **Links:** only an address in the app or an http(s) page; never `javascript:` or `//host`, since a plugin's
  link is opened by a click.
- **Upkeep:** read ones older than 90 days go once a day; unread ones stay until they're read or deleted. An
  account's go with it (`users.forget`).
- **Step 1 of 5** (Plugin API 85): the core and API. The bell and panel, updates instead of the big box, the
  library and problem senders, and muting with MCP tools follow, one PR each.

### The bell and panel (step 2, Plugin API 86)

- **In the top bar, next to Settings**, in both built-in navs (the sidebar's top bar too): a bell is where people
  look for it, and the sidebar's column is for places, not things that pop up.
- **A new nav part, `notifications_bell()`, that's optional:** a nav plugin written before it still draws (only a
  warning in Settings → Plugins). Making it required like `settings_link()` would have swapped every third-party nav
  for the built-in one on the update.
- **The panel is the kit's menu as a popover** (`x-menu` with `popover`), not a page: it opens over what you're
  reading and Escape, a click outside or Tab out closes it. On phones it spans the top bar's width. No CSS anchor
  positioning: Firefox doesn't have it, and the kit's menu already keeps the pop-up on the screen.
- **Tabs only for the categories that have notifications**, with All first, so a fresh install shows no row of
  empty tabs. Mark all as read and Clear all act on the open tab; Clear asks first.
- **The count polls every minute** (`?limit=0`, counts only), like the Needs attention count; a tab in the
  background asks nothing. The full list is loaded only when the panel opens.
- **Links:** an address in the app opens in place (the panel closes), a web page in a new tab (`noopener`).
- **A page as well** (owner's request): `#/notifications`, reached by the panel's **View all**. The panel keeps the
  newest 30 so it opens fast; the page loads up to 500. A core page (not a plugin's `#/p/…`), since the bell is the
  core's. Both draw one markup (`notif_inbox` in ui/macros.html) and one component (`notifList` in app.js), so they
  can't drift apart; `$store.app.notifDirty` keeps them in step. The bell is highlighted while the page is open.

### Updates instead of the big box (step 3, Plugin API 87)

- **The box is gone** (owner's decision): a new MangaVibe version is an Updates notification to the admins, "MangaVibe
  X is out", with **Update now**, **Skip this version** and **Later** under it in the panel and on the page. Settings
  → Updates keeps its own buttons. Only the box's progress part stays, while an update or going back runs (it ends
  with the page reloading, which no notification could show).
- **Later = read.** The old box hid for a day per browser; a notification read stays in the list, and the bell stops
  counting it. A new version makes it unread again.
- **One per version, kept in step** (`app/update_notices.py`): sent the first time a version is offered, not again
  when the daily check finds the same one (`update_notified` remembers it), replaced by a newer one, taken back when
  nothing is offered (skipped, installed: seen at the next start, another channel, a failed install). Called after
  every check, the channel, Skip and Unskip, the daily-check setting, and at the start.
- **Only while update checks are on**, as the box was: with "Check for updates every day" off, or AUTO_UPDATE=0,
  nothing is announced and what was is taken back.
- **Per admin, not just per version:** what was sent is remembered with whom it reached, so an account made admin
  later gets it at the next sync, and one who deleted it doesn't get it back.
- **Plugin updates** are one notification too, "N plugin updates" with their names, linking to Settings → Plugins.
  A new update (another plugin, or a newer version) makes it unread again; one fewer (updated, skipped, uninstalled)
  only changes its text, so updating plugins one by one doesn't keep bringing it back.
- **The buttons go by GET /api/update's answer**, not by the notification: a stale notification can't install
  something no longer offered, and while an update runs or after a failed one they're hidden.
- **The kit's popover menus** (`x-menu` with `popover`) no longer give their buttons the menu items' look
  (`data-kit-popover`): the panel's Update now had become a plain line of text. No other popover had buttons, in the
  app or the official plugins; still a visible change to a kit piece plugins use, so Plugin API 87 and a note in
  UI-KIT.md.

### The library and problems (step 4, Plugin API 88)

- **New series and books go to everyone, counted per person** (`app/library_notices.py`): each account's "3 new
  series" and "12 new books" count only the series they may see (`visible_series_for`: libraries, content limits),
  so the inbox never tells someone about a library they can't open. Two notifications, not one sentence, so each
  has a proper plural. While unread, the next scan's add to them; once read, a new count starts. They link to the
  New books page when that plugin is on, else the library sorted by date added.
- **Problems come from Needs attention, not the scanner's error count:** a full scan recounts every broken file each
  time, so "errors: 3" would be told again and again. Instead the rows of the lists that ask for it (`notify` in an
  attention list's spec, a plural title; Plugin API 88) are compared with what each admin was last told. Built in:
  Errors and Duplicates (not Missing metadata: every new series would be news). Ignored rows don't count. The first
  look only remembers what's there, so an upgrade doesn't announce every old problem. Only after full scans; a
  Rescan is done by someone already looking.
- **A failed scan and a library folder that isn't there:** told once (a NAS that's unmounted at night isn't news
  every rescan) and taken back when the next scan works or the folder is there.
- **A plugin that didn't load or start:** told once per error, with the error's first line; taken back when it
  starts or loads. A file that didn't load is kept apart from a plugin that failed in on_start (`file:<name>`).
  Switched off or uninstalled, its failure goes too (`plugins_running`).
- **What's remembered stays small and right:** per admin of now (one made admin again starts with a silent first
  look), at most 5000 keys per list (the sorted first ones; rows past that are never told, rather than "new" after
  every scan), ignored rows included (un-ignoring one isn't news). Two scans ending together take turns (a lock).
  A failed scan doesn't update it (it read part of the library), and only a scan of every library clears "a scan
  failed" or a removed library's missing-folder notice.

### Muting and the MCP tools (step 5, Plugin API 89)

- **Muted means not sent:** a person's muted categories are skipped when sending, so nothing piles up unseen and
  the bell can't count it; what they had before stays. Turning a category on again brings new ones, not old ones.
  But a notification with a `key` they have already is kept up to date (its read state kept), so "1.8 is out"
  can't stay unread forever after 1.9. `ctx.notify` counts only who it reached: 0 when every admin muted it, so
  Plugin API 89.
- **What's "already told" is only who was reached:** the update, missing-folder and plugin-failure notices record
  the people they reached, so an admin who unmutes is told at the next sync about what's still going on.
- **Each person's own, really:** kept under their personal key (`notifications_muted`) through its own API
  (`/api/notifications/muted`), not as one of Settings' personal settings, which fall back to the owner's value:
  the owner muting Library mustn't mute it for everyone who never chose.
- **On the Notifications page**, under the list: "What you're told about", a switch per category (the kit's setting
  rows), plugins' categories too. Not in Settings: it's about the inbox, and the page is one click from the bell.
- **The MCP server** (manga-vibe-mcp) gets tools to list notifications and to mark read, delete and mute them,
  through this API as the person asking.

## A simpler reader, for one hand

- **A tap in the middle shows only the bars.** It opened the options too, so a menu of 17 rows covered most of a
  phone's screen each time someone looked at the page number or wanted to leave. Replaces "A tap in the middle
  opens the menu" above: what that saved a tap for (back, chapters) is in the bar now.
- **Each thing is in one place.** The pages, the chapters and Back were in the bar and in the options; the options
  now only hold options. What's set once (top bar, hide controls after, all the settings) is under More options.
- **On touch screens everything is at the bottom:** the slider across the card and five equal buttons
  under it (icons only, as with a mouse), from the thumb's side: options, bookmark, back, chapters (Reading hand mirrors it, but previous
  stays left of next). No floating buttons over the page. The chapter buttons are always there, greyed out at the
  series' ends, so the others never move under the thumb.
- **The options and their panels are sheets from the bottom** there, not a side drawer with panels from the top,
  the hardest place to reach. The page stays in view above, so a change of fit or brightness is seen at once.
  Pulling the head down, × or a tap on the page puts them away. With a mouse they're a side drawer as before.
- **Pages | Vertical shows both choices**, instead of a button with only the one in use.

## Settings that are each account's own (#580)

- **A person icon after the name, not "Just for you" in the hint.** Its tooltip says "Account specific: each
  account can have its own", not "keep their own": an account that never picked one follows the owner's. Without
  accounts there's nobody to tell apart, so no icon.
- **Every such row on Display has one, the indented ones too** ("Series page full width as well"): a row without
  it would look shared. On Reader all of them are, so one icon by the page's title instead of one a row.
- **It's a button that only shows its text** (`x-tooltip.tap`, Plugin API 96), so a tap, the keyboard and a screen
  reader reach it, and it's beside the name rather than in it, so the setting's own name stays short.

## The library's bar: one row (#582)

- **One row that always fits**: what you're reading, Filter with its count, the sort in use, and a ⋯ menu. Replaces the
  toolbar of #48 and #303 above, whose rows scrolled sideways on phones and hid what didn't fit. Whether the quick
  filters fit as buttons is measured (`watchBar()`), not a width in the CSS: a long sort name or another language
  needs more room, and Favorites would be cut off.
- **The quick filters are one button with a menu when they don't fit.** That's one tap more on a phone, but all of them
  can be found; in a row that scrolls, the last ones couldn't.
- **The sort button says the sort**, so there's no chip for it, and Clear all leaves it alone: it isn't a filter.
- **Letter is a filter** ("Starts with"), so it's a group in Filter instead of a third sheet.
- **The Filter dialog itself stayed as it was** (#48): every group listed, each folds. "More filters" for the rare
  groups was tried and the owner turned it down: one more click for nothing.
- **Plugins' buttons are in the ⋯ menu**, with grid / list and Per page: however many plugins there are, the row stays
  the same. The ⋯ button is marked when one of them is on.
- **Filter is a dialog at every width** (a sheet from the bottom on phones). A panel beside the cards on wide screens
  was tried and turned down too: opening it moved the whole grid.
- **The sort and letter sheets stay in the page** for plugins' library pages that open them with `openSheet()`.

## The server's own name, logo and favicon (#603)

- **Apart from `/api/settings`** (`/api/branding`, `app/branding.py`): the login page and the manifest need them before
  anyone is logged in, so they're in the page itself and the pictures under `/branding/` are public.
- **An empty name is saved as empty**, and "MangaVibe" as nothing saved. Where a name is a must (the tab, the
  installed app, screen readers) it's then "MangaVibe".
- **One picture is kept per upload, and the icon's sizes are made from it when asked for**, so a backup has two files at
  most. Their names have a hash of the picture: an address never shows an old one, and browsers keep it for good.
- **An own favicon stays uploaded while another is picked**, so trying MangaVibe's icon doesn't lose it.
- **Pictures only, no SVG**: an SVG can hold scripts, and the uploads are always encoded again.

## The login page's background and message (#609)

- **In Settings → Accounts, kept with the name and logo** (`app/branding.py`): the login page is that plugin's, so the
  settings show only while it's on, but the picture and the message need what the logo has: readable before logging
  in, in backups, checked and encoded again.
- **The message is inside the card**, over the form, not on the picture: it can be read on any picture in both themes.
  Dimming is black in both, and only makes the card stand out.
- **One picture for every screen**, at most 1920 pixels on its longer side: a second one for phones would save little.
- **The page that makes the first admin has neither**, also when they were set before (e.g. an imported backup).

## Rows of your own on Home (#605)

- **Only the library's query is kept** (`home_rows`, `app/api/home_rows.py`), and the same function lists the library
  and fills the row (`library_query()`), so a row and its "See all" can't disagree.
- **Apart from `home_layout`**, and with accounts nobody starts with the owner's rows, unlike other personal settings: a
  row's name or library could tell what that person may not see.
- **The library picked is part of the row**, and "See all" says it in the address, also "all of them" (`shelf=`): an
  address that says none opens the one picked last, so a row for every library would else show only that one. With
  a single library it isn't kept: one added later belongs in the row too.
- **Random is a sort of the library**, not a setting of the row: shuffled by a seed in the address, so pages and Back
  keep the order, and "See all" opens the shuffle the row showed. SQLite's `random()` would repeat series over pages.
- **A row that can't be filled is left out, never filled with more** than it was made for (e.g. every library while the
  Libraries plugin is off). Settings says why.
- **At most 20 per person**, and the cards of all of them are made together: a further row costs its own lookup.
- **Picking the filters is the library itself with a bar above it**, not a second filter form in Settings.
- **Saved searches stays a plugin apart**: it can add a row with `MangaVibe.home.addRow()`.

## A library's own picture, colour and icon (#608)

- **In the library's row, the picture's file in a folder of the app's** (`app/library_pictures.py`), not the plugin's:
  backups take it along like the logo, and it stays while the plugin is off.
- **A picked series that left isn't cleared, it's looked up each time**: gone, missing or in another library means a
  random cover, and it's back when the series is (e.g. a drive that was off). Only a deleted series is forgotten, because
  a later one can get its id.
- **The own picture is cut on the server**, to 16:9 and mostly from the upper part, as covers are: a small file, and the
  preview is the card itself. It's kept while another is picked, like the own favicon.
- **Its address asks who's there each time** (`no-cache`, a 304 when nothing changed), unlike posters, which browsers keep
  for a year: a library that's locked again doesn't show its picture from the browser's cache.
- **A locked library's colour and icon still show**, like its name; only its picture doesn't.
- **The icon is drawn in the library's colour**, mixed a little with the text's, so a very dark or pale one can be seen.
- **The name on a wide card has a shade of its own under it**: darkening the picture alone wasn't enough on a white one.
- **What the person may see counts for the cover too**: an account with a content limit got a broken picture when the
  random cover was one above it.

## A menu of your own (#606)

- **An entry is a box in the `nav-items` slot, known by its plugin's id**, so the plugins there are need no change and a
  group like the libraries moves as one. The nav asks for all of them with `nav_items()` (Plugin API 103).
- **The server draws them in the person's order**, so nothing jumps while the page starts; the page then moves the same
  boxes (not copies), in the DOM and not with CSS `order`: Tab and screen readers follow what's seen.
- **Phones, the bar at the bottom: five in it, the rest behind More.** Settings is never put there, whatever its place in the order: it has
  the Needs attention count, and it's the way back. Plugins' entries, hidden on phones before, are now in the
  bar or under More. The libraries stay out of both: the library page has their tabs there.
- **Phones with the bar at the top: the first three, the rest behind a burger** (#635), Settings too unless the person
  put it among the first three. Its Needs attention count is then on the burger. Three of their own order, not always
  Home, Library and Continue, so arranging the menu still decides. The row never scrolls sideways: what doesn't fit
  is the longest name, cut. The bar at the bottom keeps its five, as each has its name under the icon there.
- **A new entry is at the end, but over Settings** while Settings is the last, as it is until somebody moves it.
- **Apart from `/api/settings`** (`/api/menu`), and nobody starts with the owner's, unlike other personal settings: a name or
  a link could tell what that person may not see. For the same reason it's empty before the login, everyone's
  links too: the page itself is public.
- **"Use the default" keeps the links and the first page**, and can be undone: only order, names and hidden go back.
- **Links are checked by the server** (http and https only, also when read back from a backup), not only in the dialog.

## Keyboard shortcuts in the reader (#610)

- **One list of actions** (`app/web/static/js/keys.js`): the host turns a key into an action and gives the image reader
  the action, so no reader names keys. A plugin's reader of its own keeps its own keys, and can ask for the action.
- **Only the changed actions are saved** (`reader_keys`), so a new default reaches everyone who didn't pick otherwise. A
  default key that someone gave to another action stays with that one.
- **Two actions clash only when both can happen**: one key can be Next page in Pages mode and something else in Vertical
  mode. While auto-scroll runs, its own keys go first, which is how ↑ and ↓ change the speed only then.
- **Letters go by what the key writes, not by where it is**, so AZERTY and Dvorak keep their letters. Only a letter of
  another alphabet is taken as the Latin one of that key.
- **Esc, Tab, F5, F11, F12 and anything with Ctrl, Alt or Cmd can't be picked**: they close, move the focus or are the
  browser's.

## A look of your own: colours, corners and font (#604)

- **Four ordinary personal settings** (`look`, `accent_color`, `corners`, `ui_font`), so they're inherited like the
  theme: who hasn't picked one gets the shared one, the owner's. That's the server's look, and the login page's.
- **Attributes on `<html>`, and rules for them in the tokens layer** (`css/tokens.css`), not a stylesheet per person and
  not inline tokens: an inline `--accent` would win over theme plugins and `custom.css`, which must keep winning.
- **One script does it, in the page's `<head>`** (`templates/shell/look.js`) with the settings the server put there: the
  first paint has them, and the same code runs when they change. The theme comes the same way now, not from what
  this device used last, which at the login could be someone else's.
- **Every look has colours for both themes**, so the theme stays a setting of its own and the sun/moon button keeps
  working. Picking Pure black or Warm paper switches to the theme it's made for (not while the theme follows the
  device), else picking "Warm paper" in the dark theme would show a brown page.
- **An accent is mixed with white or black until it's readable** (4.5:1, 7:1 in High contrast) on the look's
  `--surface2`, the hardest of its grounds. MangaVibe's own orange is left as it was. The light theme's gradient barely
  gets lighter for these accents, so the white text on them is readable to its end.
- **The reader is dark in both themes, so it takes the dark theme's accent** (a picked one's or the look's own), only
  when that's what shows, not a theme plugin's or `custom.css`'s.
- **Look changes show at once and are saved one after the other.** When the last is through, the page shows what the
  server has, so one that fails takes back only itself.
- **Corners are one number, `--round`**, that every radius is multiplied by. Books on the shelf, circles and corners of 4 px
  or less keep theirs.
- **Atkinson Hyperlegible Next** is the easier to read font: made for low vision, open (OFL), 50 KB, and variable like the
  app's others. It has no Cyrillic or Japanese; those fall back to the device's fonts.
- **A file has the four values and nothing else, never CSS**; each goes through its setting's rule on the server.
- **Safe mode leaves the look out, not the theme.**

## What the series cards show (#607)

- **The card view reads the settings itself** (`MangaVibe.ui.card`), instead of CSS that hides parts: a plugin's card can
  follow them with its own markup, and one that doesn't keeps showing what it did.
- **`ui.cardSub(s)` gives the line that was picked**, so a card of a plugin that already used it follows that setting
  without a change.
- **A title that's off is still in the markup**, hidden from sight only: it names the card's link for screen readers. On
  hover the cover's own tooltip says it.
- **In the list view every switch counts but the title's**: a row without a title says nothing. The latest book and
  "Updated…" are the list's own and always there. Its small covers have no marks, so Completed and Dropped are an icon
  by the star when the line under the title says something else.
- **Without the Completed and Dropped marks the covers aren't paler either**: paler and no mark would look broken.
- **An empty line keeps its height** in the grid and Home's rows, so cards without an author or a score line up.
- **Author, year and score are always sent**: they're in the rows the cards are made from anyway, so there's no further
  query, and changing the line needs no reload.
- **The pages have a line of their own**, not a choice of "Line under the title": they tell a whole series from a copy
  with only its first chapter, which is wanted beside the reading status. They're added up in one query per list of cards.
- **The sample cards are the card view itself**, two of them: a series can't be both being read and completed.

## Search again for the series without a match (#626)

- **A job kind of its own**, `search-again`, instead of setting the series back to unmatched: they stay in Needs attention
  until they're searched, also when the app restarts midway. With sources picked the kind names them, so different
  searches can wait side by side.
- **One source that's down is put off by itself** and tried again 30 minutes later. The pause of all metadata work is only
  for when no source answers.
- **The candidates to pick from are the best of every source**, for new series too. A source that wasn't searched or didn't
  answer keeps the ones it found before.
- **What the owner does by hand wins**: just before it writes, automatic matching checks that the series still has no match,
  in the same UPDATE that takes the database's write lock.
- **Matched series can be searched too**, "Missing <source>" or all of them, e.g. to add MangaBaka to what AniList matched.
  They keep their match: the sources only add to it, as a refresh does. "Missing" includes the series without a match.
- **A source the owner took away from a series isn't missing there**, and one that can't add to a match by itself
  (`Plugin.combines`) isn't either. One that was searched and has no entry still is: it may have one the next time.
- **When nothing is queued, the reason stays under the button**, with how many series were left out because the source can
  only be added by hand. The filter "Missing metadata from" lists those too, and a toast that was gone after 5 seconds
  looked like a search without a progress bar.
- **With sources picked, only those and the series' main source are asked**, also for what's added to a new match; what the
  others gave before is kept, unless the series is matched to another entry than it had. When the main one or a single picked one is down, nothing is written and the series waits
  its half hour.
- **The main source isn't asked again when no other one added anything yet** (`_main_is_kept()`): what the series has is
  what it gave. One whose plugin waits between requests more than doubled the time of a search of thousands of series.
  With other sources' data in it, it's fetched, as what each one added isn't kept apart.
- **None ticked means all of them**, so there's no "All" box to keep in step with the others.
- **With several or all sources, one that's down is asked later**; what the others have is added at once. For a series that
  has no match yet, the ones that were down are searched in one job, in the owner's order, and all the sources asked for
  add to what it finds.
- **An id another site names may be of an entry that's gone**: the source is then searched by title. An entry the series
  already has there isn't replaced like that, as the owner may have picked it.
- **What's left of the work is saved** (the `metadata_queue` setting) when Search again is pressed and every 30 seconds
  while it goes on, so an update in the middle of thousands of series doesn't lose it. The next start goes on with it, and
  the progress bar too. At most the last 30 seconds are done twice. An import drops it, and so does Stop.
- **Automatic matching isn't saved**, only how far its progress bar was: every start queues the unmatched series by itself,
  and doesn't when the owner turned it off meanwhile.

## Filter: Missing metadata from

- **It lists every series the source gave nothing for** (`service.missing_from()`), matched or not, but not ignored ones,
  where the owner took the source away, or whose library doesn't use it.
- **More than Search again takes for "Missing <source>"**: that one leaves out the series whose main source isn't for
  combining (`Plugin.combines`) and names no author, as nothing is added to them by itself. At first the filter did too, and was empty in a
  library matched with such a source, where nearly every series missed the one picked. They can be added in Fix match.
- **A group of its own beside Metadata**, which says whether a series has a match at all. Several sources ticked means
  missing from any of them, as in Search again.
- **In SQL, not with `can_look_up()` for each series**: the list asks for every page. A library's own sources are read from
  its row; another plugin's `metadata_sources()` isn't asked.
- **The chip says the group's name** (`titled`): "MangaBaka" alone would look like the series that have it.
- **With every picked source off or gone, it says so** instead of listing nothing: the library page and the row's problem in
  Settings show the reason, and the chip stays so it can be taken away. With others still on, only those count.

## Replacements in names before searching

- **One list for every source** (`search_replace`, Settings → Metadata), not one per source plugin: they all get the same
  search text, and the matcher compares their results with it.
- **Before the matcher's cleaning** (`app/metadata/names.py`), so a replacement can make a year or a bracket that it then
  understands, and a plugin that does the matcher's job gets the replaced name too.
- **Plain text unless "Regular expression" is ticked**, so `.` or `(` need no thinking. Nothing is renamed.
- **A pattern that could be tried in too many ways is refused**, like `(a+)+` or `.*.*.*.*.*x`: one name could take hours,
  and as Python can't stop it, the app would hang, also after a restart. The ways are counted from the pattern
  (`_ways()`), too high rather than too low, and a regular expression gets only the first 200 characters of a name.
- **Fix match starts with the same text** as automatic matching, not the raw folder name. What's typed there goes as it is.

## Files in the main folder as series (#628)

- **The series' `folder_path` is the file's own path**, no new column on the series. Whether a series is a file is read from
  its book (same path, not a folder of pages), so it's known when the file is gone too.
- **Turning the option on or off always scans**: when another scan runs, this one waits for it instead of being refused.
- **Turned off, the series are hidden like ones whose files are gone**: turning it on again within 30 days brings them back
  with their progress; after that they're forgotten.
- **Every file is a series of its own**, also `Title v01.cbz` and `Title v02.cbz`: books that belong together need a folder.
  Its name counts as the title, so numbers in it don't give the book a volume or chapter.
- **Renaming the file, or moving it into a folder, makes a new series**, as renaming a folder does.
- **Optimize changes the series' path with the book's** when a .cbr becomes a .cbz. When another series had that path (its
  file is gone, but it's still kept), the file is left as it is.

## Metadata sources per library

- **The library (shelf) has the choice, not the folder**: a series moved to Comics by hand is looked up like a comic.
- **What's kept is the sources that are used, or nothing for "all"**. With all of them ticked a source installed later is
  used too; once one is unticked, a new source is only used where it's ticked, so a comics source doesn't search the manga.
- **The order is the one in Settings → Metadata until the library's own is changed** (#650); from then on the general one
  doesn't matter to it, until "Use the order of Settings → Metadata". Its main source is the first of the ones it uses.
- **The order is kept apart from the picked sources** (`shelf.metadata_order`): a library can use all of them and still
  have its own order, and what was picked before #650 was saved in the order it was ticked, which means nothing.
- **It lists every source, used or not**: moving one only changes places among the used ones, so one that's unticked,
  switched off or uninstalled comes back where it was. One installed later goes last. The server works this out (the
  page sends only the used ones), as it knows the uninstalled ones.
- **A new order searches nothing by itself**: what's matched stays, and it counts from the next search.
- **No source at all is a choice**: its series aren't searched, and those a search had found nothing for leave Needs
  attention (they're unmatched again, and searched as soon as the library gets a source). A library with only sources
  that are switched off counts as one without. A search that was under way when its source was taken away writes nothing.
- **It also limits which sources add to a match** (below): one that isn't used for the library adds nothing.
- **What's matched already stays**, and is refreshed from its own source: it may be the owner's pick. Fix match offers the
  library's sources, but takes a link of any.

## Metadata put together from several sources (Plugin API 120)

- **One main source, the others add to it** (`app/metadata/combine.py`). Genres, tags, links and other titles are put
  together, each once; a field with one value stays the main source's, and only an empty one is filled in, by the first
  of the others in the library's order.
- **Authors are put together too**: the sites sometimes name different people and nothing says who's right, so each is
  listed. A name in another order or spelling ("Hisamu Oto", "OTO Hisamu"; "Satō", "Satou") is one person, written
  as the main source does. Only whole words are moved round: "Eri" and "Rie" are two people. Only writers and artists
  are added, not another site's translators and other staff, also when the main source has no authors. Someone it only
  has as the writer gets the artist's role too when another source says so, or the artist search would miss the series.
- **The same tag is found whatever its spelling** ("Sci-Fi", "sci fi"), and an added one is written the way most
  of the other series have it, so the filters don't list it twice. Tags no series uses any more don't count. It's a spoiler when any source says so.
- **Totals are only filled in for a finished series**: for a running one, another site's number is how many are out.
- **A wrong entry would bring wrong tags**, so another source's entry is known by an id one of them names; without one
  it's searched by title, a confident match only, and one that names another id is refused.
- **`Plugin.combines`**: only providers that say so are searched by themselves. A plugin for one kind of work (e.g. adult
  one-shots) would find ordinary series under the same title.
- **For a series matched with one that doesn't say so, the author has to be the same too**, and the title then only has to
  fit 80%. In a trial on a real library the title alone didn't tell them apart: other people's works scored up to 100%,
  the right ones sometimes 86%. The folder's name is searched, as in Fix match. Without a known author nothing is added.
- **What each source gave is kept** (`series_source`), so a refresh while it's down loses nothing. A table of its own:
  a column on `series` would be read with every list.
- **Fix match adds and removes sources by hand.** One taken away is remembered, also through refreshes, until the owner
  matches the series anew.
- **The content rating counts every source's tags**, the strictest wins, as before: MangaUpdates' Mature or Adult can
  make a series mature that AniList alone left lower.
- **Series matched before get this with their next refresh** (running ones weekly by themselves; the others with Refresh
  metadata, also for a selection in the library). Not all at once after the update: that would be hours of requests and
  would change every series' tags unasked.

## Genres, tags and authors in lower case (Plugin API 123)

- **Kept in lower case, not only shown so**: sites write "Isekai", "isekai" and "ISEKAI", and each was a filter of its
  own. The models do it (`Tag.name`, `Series.authors`), so a match, the Edit dialog and a plugin all get the same.
- **Authors too**, the owner's choice: one rule for every name in the filters. Roles and titles stay as given.
- **Migration 35 puts the existing ones together**: the oldest tag of a name keeps its row and gets the others' series.
  One that was both the owner's own (custom) and a site's becomes the site's, or no refresh could take it off again.
- **A filter says that its names are in lower case** (`lower_case` in the library-query schema), so a plugin doing that
  job with names of its own keeps its capitals.
- **Older links and saved searches still work**: the filters' names are read in lower case, on the page and the server.
- **Only the case**: "Hisamu Oto" and "OTO Hisamu" on two series stay two names, as nothing says which part is
  the family name (within one series they are one, see "Metadata put together from several sources").

## Plugins per library

- **What's kept is the plugins that are off** (`shelf.plugins_off`, #649), so a new plugin and a new library start with
  everything on. One that's uninstalled stays off, for when it's back.
- **The Libraries plugin answers, the core asks** (`plugins_off()`, Plugin API 113): an SQL condition for each plugin, so
  one query tells it for a whole page of cards, and the SDK's `plugin_series()` puts the same one in a plugin's own
  queries. Several plugins may answer; #636 (libraries kept away from plugins) can use it too. With Libraries off,
  every plugin is on everywhere.
- **The core keeps a plugin away from a series** where it calls it (`enabled_for()`): buttons, dropdowns, fields, badges,
  overlays, events, Home cards, and its markup on the series page and the cards, which isn't made at all there (not
  just hidden: its components would still load things).
- **Only `on_series_deleted` always comes**, so nothing is left behind of a series that's gone.
- **A plugin says whether it can be limited** (`per_library`), else it's worked out: one that does a part of the app, or
  has nothing about a series, isn't in the list. One that doesn't say, but has pages or work of its own, is listed with a
  note that those may still include the library: the core can't change its queries.
- **Metadata sources aren't in it**: they have their own list, and nothing is set in two places.
- **A light novel reader still opens its books** where it's off: a book nobody can open would look broken.
- **A plugin that's off somewhere keeps what it saved there**, unseen, until it's on again.
- **Switching Optimize off for a library stops it there at once**, also in the middle of a book: replaced files can't be
  brought back. The notification says why the rest stayed as it was.
- **The page is told about switched-off plugins too** (`plugins_off`): one switched on later gets its markup without a
  reload, on cards and series that are loaded already.

## Stop looking up metadata

- **Stop empties the queue**, also of searches put off because their source is down, and ends the wait when no source
  answered. The one series being worked on is finished, so its cover and data are never half written.
- **Nothing is undone**: what's matched stays matched, and the others keep their status.
- **It isn't a switch.** A scan, or a change of a library's sources, queues the unmatched series again: after putting the
  settings right that's what's wanted. The message after stopping says so, and offers to turn off "Find metadata
  automatically".

## Picks in Needs attention have a queue of their own (#666)

- **Use puts the series in a queue on the server** (`app/metadata/picks.py`), so the next one can be pressed at once and
  closing the page loses nothing. A restart forgets it: those series are still in the list.
- **Not the worker's queue**: a pick would wait behind hundreds of series, or for the half hour's pause when no source
  answers, and Stop would drop it. The two run side by side, and the pick's requests go first as other ones by hand do.
- **A pick wins over an automatic match** made while it waited. **Fix match and Don't match win over a pick**: they're
  newer. A series deleted or ignored meanwhile is skipped.
- **A failed one stays in its row with the reason**, not in a message that's gone by the time the owner looks.
- **The server says what became of a pick** (`matched`, `since`, and a `revision` to tell an old answer from a new one).
  The page could only guess from a pick being gone, and took cancelled or forgotten ones for matched.
- **A pick is for one series, not for its id** (`added_at`): SQLite gives a deleted series' id to the next new one.
- **Whatever writes metadata reads the series again first**, once it's done on the network. A match made meanwhile is then
  cleared completely, and a poster uploaded meanwhile stays.
- **`POST /api/series/<id>/match` still answers when it's done**, for Fix match and the Remote control plugin.
- **A matched, refused or deleted series' row goes at once** (`dropAttentionRows()`), with the numbers. The lists' answer, which
  takes seconds on a big library, then only brings the rows that take its place.

## A source that refuses a search

- **Refusing isn't being down** (`http.SearchRefused`): the source isn't left alone for a while, and the search isn't
  tried again every half hour, as nothing changes until the owner changes a setting.
- **The series keeps its status**: it wasn't searched, so "no match found" would be wrong. Other sources that answer
  count as usual.
- **The reason is shown only after Search again**, which the owner asked for, also when other sources answered. After a
  scan it's only in the log.

## New progress as soon as the reader closes (#643)

- **The reader hands over the places it got to**, and the series page, Home and Continue reading show them before the
  save is done (`js/places.js`). They still load again after it, and what the server says then stays.
- **The server says beforehand where Continue goes** when a book is finished (`after` of `GET /api/books/<id>`), so the
  page doesn't have its own idea of the next unread book.
- **A failed save is taken back** before the reload, as that may fail too. Reading kept offline counts as saved.
- **Nothing is shown early when it isn't sure**: staying on an older page than another device's, a refused page, or a
  series that isn't in Continue reading yet. Those wait for the reload.

## The picked library is in the address (#645)

- **The library and Continue both have it** (`#/library?shelf=3`, `#/continue?shelf=3`): the same tabs are on both, so
  Back works the same on both. All is `shelf=`. With a single library there's nothing to say, so it's left out.
- **Picking one is a history entry; filters still aren't.** They stay when another library is picked.
- **An address that says none gets the last pick put in, in place.** Left bare, Back to it would show whichever library
  was picked since.
- **A locked one is only in the address once it's open.** Until then the page and its address stay on what's shown, so
  Cancel leaves nothing half open. Locking the one shown goes to All, without asking for its password right away.
- **A library that's gone, or not shared, is All**. Falling back to it doesn't count as a pick.

## One shared page loader (#646)

- **`pageLoader()` (`js/loader.js`) has the rules every page had its own copy of**: only the newest load counts, what's
  shown stays until a new answer is here, and a load that fails or takes too long says why. The pages move onto it one
  by one; Continue reading is the first, as it had no error at all (grey cards for good).
- **A failed load over cards that are already there says nothing**, as on Home: they're still right, or nearly.
  Another library's aren't, so those go as soon as it's picked (or locked), as on the library page.
- **The error stays while it's tried again**, with a spinner on its button: hidden, the button would lose the focus.
- **Who changes something says what, not who should reload** (`dataChanged()`, `js/changes.js`: series, progress, lists,
  settings). Before, each place had to know which page's flag to set, and the series page was forgotten: matched in
  Needs attention, it still showed the old match when opened again.
- **The library has the changes in its load key**, so an answer from before one is dropped, and a setting that doesn't
  change the list doesn't reload it.
- **An open series page doesn't reload for "series"**: that's nearly always its own doing (e.g. the favorite button,
  which shows at once), and it loads again itself where that's needed.
- **`$store.app.libraryDirty` and `progressDirty` still work**: the Remote control plugin counts them up. Notifications
  keep their own counter (`notifDirty`), as nothing but their panel and page shows them.
- **A series page that can't be loaded again stays, with a message.** Before, one lost request (e.g. back from standby)
  put an error in its place. It goes when the series is gone or refused now (404, 403), or another tab of it was asked
  for. Unlike Home it says so, as the load mostly follows something the person just did.
- **The library has one loader for its page, the next cards and the reload after reading**, so the newest of them counts
  and none can add cards to another's. A reload that fails is tried again the next time the library shows.
- **The plugin sources (Settings → Plugins → Get more) load without its time limit**: the server asks GitHub for them,
  which may take longer than the loader waits.
- **`app.js` is split by page, as plain scripts** (no modules, no build step): the markup calls the components by name,
  which needs them global, and plugins count on `window.MangaVibe` being there before their own scripts run. Where older
  notes here say app.js, the header of `app.js` says which script has it now.

## Where an unlocked library stays hidden (#636)

- **Everything is hidden once a password is first set** (`shelf.hidden_from`). A library that had one before the update
  has nothing picked, so nothing changes for it until the owner says so.
- **Lists say where they show** (`visible_series(db, request, place)`, `place_filter()`, Plugin API 116). It's a hook of
  its own and not a part of `series_filter()`: what a request may see also decides about single series, bulk changes and
  moving folders, which an unlocked library must still allow.
- **Continue leaves it out also with that library picked**, and its page then says why it's empty. In All and in a
  search it's left out unless the library itself is open. The filters' names and the bookmarks follow the library page.
- **Home's Libraries row still shows its card.** That's how it's opened.
- **"Keep away from plugins" is the installed ones**, through `plugins_off()` (#649), so buttons, events and
  `plugin_series()` follow it at once. Single plugins are picked under Plugins, not in a second list. A plugin has the
  database, so this asks and can't force; the option's text says so.
- **A plugin that shows reading stats isn't kept away** (`places = ["stats"]`): it would stop saving what's read, and
  switching "Hide from reading stats" off couldn't bring the numbers back. A version that doesn't say so yet is.
- **Background work follows the options**: they don't depend on a browser having unlocked the library.
- **Removing the password only stops their effect**; what was picked is there for the next one.
- **Another length counts from now and locks the other browsers** (`lock_version`), so nobody keeps the longer one.
- **"Until Lock now" outlives the browser's session**: an expiry of 0 in the token, and a cookie of its own with an age
  (`mv_unlocked_kept`), so libraries with a time limit still lock when the browser closes.
- **The page watches the time itself**: it loads the list again when the first library should lock, so what's on the
  screen goes, and the page that was open asks for the password. A list that's refused asks too. The last series shown
  is kept in memory for Back; one of a library that's locked now is dropped.

## Authors of the results when matching

- **Fix match and Missing metadata show who made each result**: works with the same title are told apart by that.
- **MangaUpdates' search doesn't say it**, only an entry's own page does. Fix match asks for those one after another once the
  results are shown, at most 10. Automatic matching doesn't: it would take several requests more for each series without a
  match, so in Missing metadata its results have no author.
- **The line is there from the start** ("Looking up the author…"), so Use moves only when long names take a second one.
- **A role is only shown for who did one of the two**, the story or the art: it keeps the line short on a phone.
- **Your copy's row shows the authors of the metadata it has now**, and says so: they're of a match that may be wrong.

## Deleting a single chapter or volume (#694)

- **A deleted copy's reading progress goes to the copy that stays**, when it was read further: the chapter was read,
  whichever file it was read in. An older revision that shows again gets it too. Bookmarks go with their file, as their
  page numbers are that file's.
- **An older revision that shows again takes the deleted one's place in the order by hand**, with the books placed
  behind it. A duplicate that stays doesn't: it has a place of its own, where the owner sees it.
- **Never the last files of a series.** The dialog offers Delete series instead, so no empty series is left.
- **A folder of pages loses its pictures**, and then the folder itself only when nothing else is in it (hidden and
  system files don't count). Loose pages in the series' folder are a book too, and that folder stays.
- **A file that's gone already is no error**: what the app keeps about it goes, which is what was asked for. Not when the
  series' whole folder is missing, as then the share may not be there.
- **The files first, then the database**, as for a series. One that can't be removed stays in the library with the
  others deleted all the same, and the page says why.
- **`on_book_deleted` comes after the file is gone**, unlike `on_series_deleted`: a file that can't be removed keeps its
  plugins' data.
- **Duplicates has no Delete series any more.** Nobody who compares two files of a chapter wants to lose all the others.
- **On a touch screen the covers have no trash button**: it would always show, right where one taps to read. Nor has a
  phone's List view, which has no room for it. The Files tab has it everywhere.
