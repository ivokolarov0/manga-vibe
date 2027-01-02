# For developers

[← Back to the README](../README.md)

[SPEC.md](../SPEC.md) is the full plan and [DECISIONS.md](../DECISIONS.md) explains the choices made.
Plugins: [PLUGINS.md](PLUGINS.md).

**The rule behind the code:** MangaVibe is a hub. The core stays small (scanning, the database, the
reader host, the plugin manager), and the parts people may want done differently are built-in
plugins doing a *job* (`app/contracts/`) that another plugin can take over. Built-in plugins import
only the public SDK (`app/plugins/sdk.py`, checked by `tests/contracts/test_sdk.py`), so they can't do
anything a plugin of the owner's can't. When adding a feature, ask first whether it belongs in a
plugin, and when it's a part someone could want to replace, make it a job with a contract in
docs/PLUGINS.md.

## Run on your PC

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python dev.py
```

Then open http://localhost:8090. `dev.py` creates a small fake library in `dev-library/`.
To use real manga: set `LIBRARY_PATHS=D:\Manga` before running it.

Working in a git worktree? Run `python preview.py` from it instead: it borrows the main checkout's
`.venv` and `dev-library`, gives each worktree its own port and database, opens the browser and
prints a LAN address for testing on a phone. Several worktrees can run at once.

## Tests

```bash
.venv/Scripts/python -m pytest
```

## Python rules

The house rules for Python are in [`ruff.toml`](../ruff.toml), checked by [ruff](https://docs.astral.sh/ruff/)
(installed with `requirements-dev.txt`). `tests/test_lint.py` runs it with the tests, and the Lint workflow
on every pull request.

```bash
.venv/Scripts/python -m ruff format .        # lay the code out: run it before committing
.venv/Scripts/python -m ruff check .         # what's wrong
.venv/Scripts/python -m ruff check --fix .   # fix what it can by itself
```

The layout of the Python (line breaks, indentation, spacing, quotes) is made by `ruff format`, with the
settings in `ruff.toml`'s `[format]`, and isn't argued over in reviews. `ruff format --check .` (in the tests
and the Lint workflow) fails on a file it would change; `ruff format .` fixes it. Only `.py` files are
formatted, never the docs' examples, templates, CSS or JavaScript. The commit that first formatted
everything is in [`.git-blame-ignore-revs`](../.git-blame-ignore-revs), so `git blame` skips it (GitHub does
by itself; locally, `git config blame.ignoreRevsFile .git-blame-ignore-revs` once).

`ruff.toml` turns off only the rules that don't fit how MangaVibe is written, each with its reason; the
others hold everywhere. A `# noqa: CODE` on a line needs a reason after it, and ruff says when one isn't
needed any more (RUF100). Around plugin code, a broad `except Exception` logs with `log.exception(...)`,
which keeps the traceback.

The plugin contract is typed: `Plugin`'s hooks and `Context` in `app/plugins/__init__.py` say what each
argument is, so a plugin's untyped hook gets those types in an editor. [pyright](https://microsoft.github.io/pyright/)
checks all the Python: `app/` (the plugin contract and the built-in plugins too), `examples/plugins`, the
desktop apps, the demo, the build scripts and the tests ([`pyrightconfig.json`](../pyrightconfig.json)), in the
Lint workflow. It checks as if on Linux, where the app mostly runs, so Linux-only calls such as
`os.statvfs` pass on Windows too; `desktop/mac.py` is checked as on a Mac. The Windows app and its tests get
a run of their own, as on Windows ([`pyrightconfig.windows.json`](../pyrightconfig.windows.json) says why). The desktop
apps' window and tray packages are installed only on their own system, so their imports aren't errors. It
runs with the venv active, so it sees the app's packages (the first run downloads Node):

```bash
source .venv/Scripts/activate && python -m pyright && python -m pyright -p pyrightconfig.windows.json
```

Hook arguments are positional-only (the `/` in `Plugin`'s hooks): the app always passes them in order, so
a plugin may name them as it likes. `tests/contracts/test_plugin_hooks.py` checks that every built-in
plugin's and example's hooks take what the app passes.

In the tests, a row that must be there comes from `db.get_one(Model, id)` (it fails the test when it's
missing), and an answer that may be `None` gets an `assert x is not None` before it's used.
[`tests/conftest.py`](../tests/conftest.py) has typed helpers for what tests do often: `found()` for a
pattern that must be in a page, `pixel()` for a picture's pixel, `load_file()` for a script that isn't a
module, `connections_in_use()` for the database pool.

Functions carry type annotations, their arguments and what they return (ruff's `ANN` rules), everywhere but
in tests: the app, the plugins (the example plugins' hooks are typed and positional-only like `Plugin`'s),
the desktop apps and their build scripts, `demo/` and the scripts at the top. A built-in plugin's router
says `route_class=Route` too (from `app.plugins.sdk`), so a route's return annotation isn't taken as a
response model. `Any` is fine where a value really is anything (a plugin's settings and saved data), and
for pywebview's, pystray's and AppKit's objects in `desktop/` (they aren't in the dev venv). A job's hooks (`parse_name()`, `query_schema()`, `attention_rows()`...) aren't on `Plugin`:
`app/contracts` has a `Protocol` for each, and `isinstance(p, FileNameParser)` tells the type checker the
plugin has them.

A route's return annotation (`-> dict`, `-> FileResponse`) is only a type. FastAPI would otherwise take it
as the route's response model and check and convert every answer against it, so the routers say
`APIRouter(..., route_class=Route)` (`app/api/common.py`). `tests/test_routes.py` fails when a route gets a
response model that way.

## Docker image

- `python build.py` builds `mangavibe:latest` locally, `--run` starts it with `docker-compose.yml`,
  `--save` writes `mangavibe.tar` (import it elsewhere with `docker load -i mangavibe.tar`).
- Releases: publish a GitHub release from `main`, e.g. `gh release create v1.4.0 --generate-notes`.
  GitHub Actions publishes the image to Docker Hub (`.github/workflows/image.yml`) and
  builds the Android app (`.github/workflows/android.yml`) and the Windows installer
  (`.github/workflows/windows.yml`), and running apps pick up the new code through auto-update. A
  pre-release (`--prerelease`) gets an image and an installer but is not offered to running apps. The
  old `releases` branch is no longer used.

## Windows app

On Windows, with any Python 3.12+ (why it's built this way: DECISIONS.md, "Windows installer"):

- `python windows\make-folder.py` builds the install folder in `windows\build\MangaVibe` (about a
  minute): a standalone Python, 7-Zip and uv (checksums pinned in the script), the packages from
  `requirements.txt`, and this checkout's code. Start it with
  `windows\build\MangaVibe\python\pythonw.exe windows\build\MangaVibe\launcher.py` (`python.exe` shows
  the log; `--browser` uses the browser, `--headless` only runs the server). Set `DATA_DIR` to keep its
  data apart from an installed MangaVibe's.
- `--installer` then makes `windows\build\MangaVibe-<version>-setup.exe` with
  [Inno Setup 6](https://jrsoftware.org/isdl.php) (`windows\mangavibe.iss`).
- The parts: `desktop/launcher.py` (picks the code, starts and restarts the app, as
  `docker/entrypoint.sh` does; the same file in the Windows, Mac and Linux apps), `desktop/windows.py`
  (the window and tray; Mac and Linux get `desktop/mac.py` and `desktop/linux.py`), `desktop/shared.py`
  (what those three have in common: the loading and first-run pages, a second start, the window's place,
  the tray menu, quitting), `desktop/building.py` (what the three builds have in common),
  `windows/stop-mangavibe.ps1` (the installer stops a running MangaVibe with it). A change to
  `desktop/windows.py` or `windows/make-folder.py` means Windows users need the new installer, and one to
  `desktop/launcher.py`, `desktop/shared.py` or `desktop/building.py` means everyone with a desktop app
  does (`app/updater.py` `INSTALLER_FILES`, one list per platform: a change to only `desktop/mac.py`
  leaves Windows updating by itself).
- In the installer's `[Code]`, a question to the person must come after `NextButtonClick`'s
  `if WizardSilent() then Exit;`: a silent install runs those checks too and would wait forever.

## Mac app

On a Mac, with any Python 3.12+ and Apple's command line tools (`xcode-select --install`, for clang;
issue #375; why: DECISIONS.md, "Desktop apps for Mac and Linux"):

- `python3 mac/make-app.py` builds `mac/build/MangaVibe.app` for this Mac's processor (`--arch arm64`
  or `x86_64` for the other one): a standalone Python, 7-Zip (`7zz`) and uv (checksums pinned in the
  script), the packages from `requirements.txt`, this checkout's code, `Info.plist`, the icon and the
  app's program, then ad-hoc signs it. `open mac/build/MangaVibe.app`, or run
  `mac/build/MangaVibe.app/Contents/MacOS/MangaVibe` to see the log (`--headless` only runs the
  server, `--browser` uses the browser instead of the window). Set `DATA_DIR` to keep its data apart.
- `--dmg` also makes `mac/build/MangaVibe-<version>-mac-<arm64|intel>.dmg` (and its `.sha256`) with
  dmgbuild (installed for the build only): the app, an Applications shortcut and the background from
  `mac/dmg-background.png` (drawn by `mac/dmg-background.py`; its icon places are `DMG_ICONS`).
- The first start (no `launcher.json`, no `PORT`/`LIBRARY_PATHS` in the environment) shows a
  first-run page in the window, as there is no installer wizard on a Mac: folders, port, "Let phones
  and tablets on my network connect". Saving it writes `launcher.json` and starts the app.
- `python3 mac/try-app.py` starts the built app with a data folder of its own and goes through an
  update, going back, a broken version given up after 3 starts and quitting; then it opens the app as
  Finder does and checks its window, menu bar icon, a second open and the first-run page
  (screenshots in `mac/build/screens`). `python3 mac/try-app.py --dmg mac/build/MangaVibe-*.dmg`
  installs from the `.dmg` first and tries that copy. The **Mac app** workflow (`.github/workflows/mac.yml`) does both on an
  Intel (macOS 15) runner for pull requests that touch the Mac app, with the app installed from its
  `.dmg`, and keeps the `.dmg` (with its `.sha256`) and the screenshots. Run by hand, it does Apple
  Silicon (macOS 26) too; that one isn't automatic because GitHub often has no free runner (#579).
- The parts: `desktop/launcher.py`, `shared.py` and `building.py` (for all three apps),
  `desktop/mac.py` (the window and menu bar icon), `mac/make-app.py`, `mac/stub.c` (the app's program). A
  change to one of them means Mac users need the new app (`INSTALLER_FILES["mac"]`). `desktop/trying.py`
  is what `try-app.py` shares with the Linux one.
- `Contents/MacOS/MangaVibe` is a small C program (`mac/stub.c`) that loads the app's `libpython` and
  runs the launcher in its own process, as py2app does. A shell script that ran `python3` would work
  for the window, but macOS wouldn't see MangaVibe.app in that process, and on macOS 26 it gets no
  menu bar icon. The launcher starts the app itself on `Resources/python/bin/python3`.
- Nothing may write into the app: it would break the signature (the workflow checks it after running
  the app). Code updates go to `DATA_DIR/code`, bytecode to `~/Library/Caches/MangaVibe`
  (`PYTHONPYCACHEPREFIX`, set by the program). Running the app's `python3` by hand: add `-B`.
- The window is pywebview on WKWebView; the menu bar icon is an `NSStatusItem` on the same AppKit
  loop. Every Quit (the icon's menu, Cmd+Q, the Dock, logging out, SIGTERM) goes through
  `applicationShouldTerminate:`, which stops the app the clean way before the process ends.

## Linux app

On Linux (WSL works too), with any Python 3.12+ and, for the window, a C compiler and GObject
introspection's development files (`sudo apt install gcc pkg-config libgirepository1.0-dev`; issue
#376; why: DECISIONS.md, "Desktop apps for Mac and Linux"):

- `python3 linux/make-app.py` builds `linux/build/MangaVibe` for this computer's processor (x86_64 or
  aarch64): a standalone Python, 7-Zip (the static `7zzs`, as in the Docker image) and uv (checksums
  pinned in the script), the packages from `requirements.txt`, the window's packages and this
  checkout's code. Run `linux/build/MangaVibe/mangavibe` (the log shows in the terminal;
  `--headless` only runs the server, `--browser` uses the browser instead of the window). Set
  `DATA_DIR` to keep its data apart; otherwise it is `~/.local/share/mangavibe`. `--no-window`
  builds without the window and tray (no compiler needed; MangaVibe then opens in the browser).
- The window and tray (`desktop/linux.py`) use the system's GTK: pywebview on WebKitGTK
  (`gir1.2-webkit2-4.1`) and pystray's AppIndicator backend (`gir1.2-ayatanaappindicator3-0.1`, plus
  a desktop that shows tray icons). PyGObject is built for the app's Python from its pinned source;
  pywebview and pystray are hash-pinned in `make-app.py` (`WINDOW_PACKAGES`), not in
  `requirements.txt`, which the Docker image uses too. Without WebKitGTK MangaVibe opens in the
  browser; without a tray, closing the window quits it. libffi is copied next to PyGObject and
  GLib's API is held to 2.64 (`GLIB_TARGET`), so a build on Ubuntu 24.04 loads on Ubuntu 22.04,
  Debian 12, Fedora 36 and newer; older systems get the browser.
- `--appimage --tarball` then make `linux/build/MangaVibe-<version>-<arch>.AppImage` and
  `MangaVibe-<version>-linux-<arch>.tar.gz` (each with a `.sha256`). The AppImage is the folder
  packed by appimagetool with the static AppImage runtime (both pinned; it needs `fusermount3`, not
  libfuse2). The folder is its AppDir too (`AppRun` → `mangavibe`, `.DirIcon`, `mangavibe.desktop`).
  The tarball is the folder as `MangaVibe/` with `install.sh` (`linux/install.sh`), which copies
  it to `~/.local/opt/MangaVibe`, adds the menu entry, its icon and `~/.local/bin/mangavibe`, and
  `--uninstall` removes them (the data stays). Building them needs nothing more.
- The first start (no `launcher.json`, no `PORT`/`LIBRARY_PATHS`) shows the Mac app's first-run page
  in the window. From an AppImage it also offers "Add MangaVibe to the applications menu"; a moved
  AppImage fixes its menu and autostart entries on its next start.
- `mangavibe` is `linux/mangavibe.sh`: it runs `launcher.py` on the folder's `python3` with a clean
  environment. On a system that can't run that Python (32-bit, or musl like Alpine) it says so and
  points to Docker.
- The build compiles all bytecode into the folder, so running it writes nothing there (an AppImage is
  read-only). A cache elsewhere (`PYTHONPYCACHEPREFIX`) would fill up: an AppImage is mounted at a
  new `/tmp/.mount_…` path on every start. Downloaded versions keep their bytecode in `DATA_DIR/code`.
- It only needs glibc 2.17 or newer from the system: python-build-standalone and the manylinux wheels
  are built for that. Tried on Debian 11, AlmaLinux 8, Fedora 41, Arch and Ubuntu 24.04.
- `dbus-run-session -- xvfb-run -a python3 linux/try-app.py` starts the built folder with a data
  folder of its own and goes through an update, going back, a broken version given up after 3
  starts and SIGTERM, then checks that nothing was written into the folder. Then, on the Xvfb
  display with a stand-in tray (a small StatusNotifierWatcher on D-Bus), the window, the tray icon
  and its menu (Start at login, Quit), a second start, closing the window with and without a tray,
  and SIGTERM, then the first-run page (screenshots in `linux/build/screens`; `--no-window` leaves
  these out). `--appimage <file>` runs it all from the AppImage; `--tarball <file>` installs the
  tarball with its `install.sh` into a home folder of its own first and uninstalls it at the end. In
  WSL, set nothing else: the script forces X11, or GTK would open the windows on WSLg's desktop. The
  **Linux app** workflow (`.github/workflows/linux.yml`) builds both on Ubuntu 24.04 (x86_64 and
  aarch64), tries both, tries the x86_64 ones again on the newest Ubuntu, and keeps them and the
  screenshots. For every published release (pre-releases too) it then attaches all four files with
  their `.sha256`; `gh workflow run linux.yml --ref main -f tag=vX.Y.Z` redoes that for a release.
- The parts: `desktop/launcher.py`, `shared.py` and `building.py` (for all three apps),
  `desktop/linux.py`, `linux/make-app.py`, `linux/mangavibe.sh`. A change to one of them means Linux users need the new app
  (`INSTALLER_FILES["linux"]`).

## Layout

```
app/main.py             startup, routes
app/config.py           environment variables
app/models.py, db.py    SQLite tables, first start, migrations
app/times.py            now, and stored times (UTC without a time zone) to and from it
app/backup.py           export and import; auto_backup.py makes exports at set times and cleans up old ones
app/schedule.py         when something is due: a time on some days, or a cron expression
app/sqlite_copy.py      a copy of the database while the app writes (backups, before an update)
app/users.py            who is asking (the owner without accounts), admins-only routes (`manage`)
app/passwords.py        password hashes and slowing down wrong guesses (libraries, accounts)
app/guards.py           ItemGuard (what LockGuard and ContentGuard are made of), HostGuard (the server's names)
app/security_headers.py what every answer tells the browser: nosniff, who may frame the page, the reported CSP
app/direction.py        how a series reads, paged or vertical (its own, a plugin's e.g. its library's, default)
app/scanner/            parser.py (file names), archives.py (reading), walker.py (scanning)
app/api/                series.py, books.py, system.py, filters.py (what a list shows, with the plugins' say),
                        cards.py (a series' card, in the library and on Home), setting_rules.py (what each
                        setting can be), home.py and home_rows.py (Home's rows, and the ones people make),
                        menu.py (each person's menu, links and first page)
app/plugins/            plugin system; web.py: plugins' own API, UI (page slots, scripts) and middleware
app/plugins/builtin/    plugins that come with the app, each doing a job another plugin can take over:
                        the views (cards, library_page, continue_page, series_page, nav, dialogs,
                        settings_pages), library_query, attention_lists, filename_parser,
                        title_matcher, book_labels, image_reader; plus AniList, MangaUpdates, optimize/, zip_folders/,
                        libraries/ (Manga, Comics...; "shelves" in the code, passwords, LockGuard, their look),
                        accounts/ (logins, AccountsGuard; off until switched on)
app/plugins/sdk.py      the public SDK: all a plugin (built in or not) may import from the app
app/contracts/          the jobs a plugin can do, and replace
app/updater.py          auto-update from the newest GitHub release
app/images.py           thumbnails, resized page cache
app/library_pictures.py the libraries' own pictures for their cards on Home
app/web/templates/      the page, as Jinja templates of Alpine markup (see "The page" below): page.html
                        includes shell/ (icons, banners, toasts), views/settings.html (the frame),
                        settings/ (Plugins, a plugin's page, Needs attention), sheets/, dialogs/ (the
                        folder picker); ui/macros.html holds the pieces used in several places.
                        The views are the built-in plugins' templates/views/ (cards, library_page,
                        continue_page, series_page, dialogs, nav, settings_pages), drawn with view()
app/web/static/css/     styles: main.css imports one file per feature (CSS layers); css/kit/ is the
                        UI kit, the pieces the app and plugins share (docs/UI-KIT.md). The server
                        sends them as one file (app/styles.py), so a page asks for main.css only
app/web/kit/            the UI kit page at /kit: every piece in its variants
app/web/static/js/      app.js (the store, the router and what the pages share; its header says what is in the
                        rest), one script per page (library.js, series.js, settings.js...), plugins.js
                        (window.MangaVibe), reader.js (plain-JS reader), common.js, kit.js (MangaVibe.kit),
                        loader.js (pageLoader(): how a page loads its data, with late answers and errors),
                        changes.js (dataChanged(): what changed, so the pages that show it load again),
                        vendor/alpine.min.js, vendor/embla-carousel.umd.js (Home's carousels)
app/web/static/icons/   app icons; manifest.json next to them
android/                the Android app: MangaVibe in a fullscreen WebView (android/README.md)
examples/plugins/       example plugins
docker/entrypoint.sh    container start script
```

## The page

The app is one page, put together on the server from Jinja templates in `app/web/templates/` each time
it loads (`render_index()` in `app/plugins/web.py`), and run in the browser by Alpine.js (`app.js` and
the scripts after it).
Jinja only joins the files; everything that moves is Alpine. The two don't clash: Alpine never uses
`{{ }}`, so in a template `{{ … }}` and `{% … %}` are always Jinja.

- **`page.html`** is the page. It includes the rest: `shell/` (icons, top bar, banners, toasts),
  `views/` (one file per view), `settings/` (one per Settings section), `sheets/` and `dialogs/`. Its
  views are drawn with `view()` from the templates of the plugin doing that view's job, so another plugin
  can replace any of them (docs/PLUGINS.md, "Replacing a view").
- **Markup used in more than one place is a macro** in `ui/macros.html` (`setting_rows(rows)`,
  `meta_progress()`): `{% from "ui/macros.html" import setting_rows %}`, then `{{ setting_rows("rows.reader") }}`.
- **Plugins' slots are `{{ slot("series-panels") }}`.** The name must be in `SLOTS`
  (`app/plugins/web.py`), or the page fails to render (and its test with it).
- **Autoescape is on** and a misspelt name is an error (`StrictUndefined`), so a template mistake shows up
  in the tests, not as an empty place in the page. Templates are compiled once and reloaded when a file
  changes, so an edit shows on the next page load.
- A new template has to be included somewhere: a test fails on a file nobody uses.

## Languages

Every text the page shows goes through `t()` (issue #263, `app/i18n.py`), so the app can be shown in other
languages. English is the code itself, and the only language in this repo: `app/web/i18n/messages.pot` is the
template with every text, made from the code. The translations (gettext files, one `<lang>.po` per language)
are in a plugin, [manga-vibe-ext-languages](https://github.com/ivokolarov0/manga-vibe-ext-languages) (`bg`, `de`,
`ja` so far; `Plugin.languages`, Plugin API 94). **A change here never needs a translation.**

- **Templates**: `{{ t("Saved") }}`, `{{ t("See {url}", url=link) }}`, `{{ tn("{n} book", "{n} books", count) }}`.
  The page is drawn in the person's language on the server. Markup inside a sentence goes in a placeholder,
  marked safe: `{{ t("Path of {path}", path='<code x-text="l.path"></code>'|safe) }}` (the text itself is
  escaped). Plugins' own markup (`html`) isn't Jinja: there it's `x-text="t('…')"`, and `x-html="th('…', {…})"`
  for a sentence with markup.
- **Alpine expressions and scripts**: `t('Saved')`, `t('Now: {title}', { title })`, `tn(…)` (`common.js`);
  dates and numbers with `fmtDate`, `fmtDateTime`, `fmtTime`, `fmtNum`. Don't call a variable `t`
  (`x-for="t in tags"`): it would hide `t()` inside it; a test checks the templates.
- **Python** (e.g. a Settings page's label): `N_("Display")` marks it, `t()` translates it where it's shown:
  on the server while the page is drawn, or in the browser with `t(label)` when it comes from the API (job
  labels, plugin categories). `t()` of a text nobody marked is that text, so that's safe for any value.
- **Built-in plugins' scripts** call `MV.t(…)` (their name for `window.MangaVibe`); the extractor finds those too.
- Give `t()` the English text itself as one plain string ("…" or '…'): `python -m app.i18n` finds the texts
  by reading the code, so a variable, a `template ${string}` or `"a" + "b"` isn't found. Put changing parts
  in `{name}` placeholders instead of joining sentences, so a translator can move them.
- **After adding or changing texts, run `python -m app.i18n`**: it writes `messages.pot`. `tests/test_i18n.py`
  fails until you do. That's all: the texts are translated in the languages plugin, now and then.
- **Text written straight in fails a test**: `tests/test_no_hardcoded_text.py` looks at the templates and the
  built-in plugins' markup (text between tags; title, aria-label, placeholder and alt; quoted words in
  x-text, x-html and bound :title / :aria-label / :placeholder / :alt) and at toast(), confirm() and
  prompt() in the scripts. A word that must stay as it is everywhere (a name, a symbol) goes in its
  `ALLOWED`.
- **Translating** (in the languages plugin's repo, next to this one):
  `python -m app.i18n ../manga-vibe-ext-languages/languages/i18n` adds the new texts, empty, to each `.po` there and
  drops the ones the code no longer has. Fill in the `msgstr` lines by hand or with a gettext editor such as
  Poedit; an empty one is shown in English. **A new language**: `python -m app.i18n new fr <that folder>`, set
  its `Plural-Forms` header (Poedit and the gettext manual list them), translate, and add `fr` to the plugin's
  `languages`.
- **Tests** that need another language use the `languages` fixture (`tests/conftest.py`): a few texts in
  `tests/i18n/`, only what the tests look at.
- **On your own server**, without a checkout: `translations/<lang>.po` in the data folder adds a language or
  lays your words over the ones there are (#508; `config.TRANSLATIONS_DIR`, `own_po()` and `template()` in
  `app/i18n.py`). The order is the owner's file, the language plugin's, then other plugins' (which only fill
  gaps and add no language). See [Translating MangaVibe](translating.md).

## New features and remote control

Everything a person can do should stay possible through
[Remote control](https://github.com/ivokolarov0/manga-vibe-mcp) (MCP, a plugin in its own repo), so
voice control doesn't fall behind. `screen_describe` / `screen_press` reach any control on the page by
itself; what needs care when adding a feature:

- **Give controls a name** a screen reader would read: text, `aria-label` or a `<label>`. An icon-only
  button without one shows up as a nameless "button" to an assistant (and to TalkBack).
- **Open things as dialogs or sheets** (`.modal`, `.sheet` with `x-dialog`): `screen_describe` then
  lists only what's in them, and Escape closes them.
- **New library filters, sorts or settings**: add them to `FILTERS`, `SORTS` or `SETTINGS` in
  manga-vibe-mcp's `mcp/tools.py` too. Here, `tests/test_plugin_api13.py` keeps a copy of those lists
  and fails when the page's change, to remind you; update both. (manga-vibe-mcp's own
  `tests/test_mcp.py` checks its lists against the page's too.)
- **Something faster to say than to click** (a whole flow, or a page that isn't on screen): a tool in
  manga-vibe-mcp's `tools.py`, or in a plugin `mcp_tools` / `MangaVibe.screenCommand()` (docs/PLUGINS.md,
  Plugin API 13).
- **The reader**: new buttons go into `MangaVibe.reader` (reader.js `state()` and friends) as well.

## The online demo

[The demo](https://ivokolarov0.github.io/manga-vibe/) is static files on GitHub Pages, with no
server behind it, made by the app itself so it never has to be kept in step by hand:

```mermaid
flowchart LR
    lib["demo/library.py<br/>draws a made-up library"] --> app["the real app<br/>(TestClient, no network)"]
    app --> rec["demo/build.py records the page,<br/>static files and GET answers"]
    rec --> site[("site/rec/")]
    site --> sw["demo/sw.js in the visitor's browser<br/>answers the app from the recording"]
```

| File | What it does |
|---|---|
| `demo/library.py` | The series, covers, pages and volume spines (for the Shelf view), drawn with Pillow (nobody's manga), and their details. Also what the newer plugins show: collections and a reading list, bookmarks, Want to read entries (their covers drawn too), and the release rhythm of the series still coming out. |
| `demo/build.py` | Runs the app on that library, sets it up through its own API (details, posters, spine pictures, a volume split, progress, collections, bookmarks, Want to read), puts what plugins gather over time straight into their tables (months of Reading stats sessions, Release calendar releases, New books news), and records every GET the page makes into `site/rec/` (`manifest.json`). The library's filters and sorts are recorded as ids per filter value (`list.json`); each plugin is switched once and back (`switches.json`). It stops if the builder's home folder or login name ends up in the output. |
| `demo/sw.js` | The service worker: answers from the recording; keeps plugin switches, settings, progress, bookmarks, New books' "seen" and entries taken off Want to read in memory for the visit; answers in UTC whatever the visitor's time zone (`tz` is ignored); refuses deleting, editing, installing and uploading with a message. The Home page's rows (`/api/home`, `/api/home/sections`) are the recorded ones in the order, and without the rows, the visitor picked in Settings → Display (and without a switched-off plugin's row). The build gives a few long series a new book after they were added, so Recently updated isn't empty. |
| `demo/index.html` | Installs the worker, then loads the app. |
| `demo/demo.js`, `demo.css` | The *Demo* badge on the app's page. |
| `demo/pages.py`, `demo/website.py` | The [website](https://ivokolarov0.github.io/manga-vibe/docs/) next to the demo. `pages.py` says what's on it: the homepage (`home.html`, at `docs/`) with the install guides, the phone page, reading away from home and troubleshooting drawn into it from their Markdown (`ON_HOME`); the developer pages (`DEV_PAGES`: this file, the [plugin reference](https://ivokolarov0.github.io/manga-vibe/plugins/) and the full guide), each shown by `docs.html` with a menu of its sections; the docs that are only on GitHub; and redirects from the addresses the site used to have. `md.js` draws the Markdown (alerts, code with Copy, Mermaid), `site.css`/`site.js` are the shared look and the light/dark switch, `manga.css` is the homepage's comic look and its scroll animations, `tome.css` its install bookshelf, `mascot.svg` the orange book, `puzzle.svg` its jigsaw of plugins, and `fonts/` the lettering (Latin only, OFL). The repo's files stay the only source. `python demo/website.py` writes only the website (no demo), to look at it quickly. A new doc goes in `pages.py`; `tests/test_docs_site.py` checks the lists, the links between docs and the old addresses. `tests/test_plugin_reference.py` runs every Python sample of the reference, so keep them working when the plugin API changes. |

Build and try it locally: `python demo/build.py` writes `demo/site/` (git-ignored). Serve its parent
under a path like Pages does (the worker reads its base from its scope), e.g. copy `demo/site` to
`srv/demo/`, run `python -m http.server -d srv` and open `http://localhost:8000/demo/`.

`.github/workflows/demo.yml` builds and publishes it (GitHub Pages, source: GitHub Actions) whenever a
release is published, so the demo shows the newest release; run it by hand to publish a branch or tag.
If a change makes the build fail (an API the build uses changed), fix `demo/build.py` with it.
