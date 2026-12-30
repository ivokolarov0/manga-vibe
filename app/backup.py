"""Export everything MangaVibe knows into one file, and import it again (Settings → Backup, issue #262).

The file is a .zip:
- manifest.json: {"app": "MangaVibe", "format": 1, "schema": <migrations the database has had>,
  "version": <the app's version>, "created": <ISO date>, "tokens": <tokens included>, counts}
- mangavibe.db: a copy of the database (SQLite's own backup, consistent while the app writes). It holds
  the library's metadata and edits, every user's progress, reading status and bookmarks, the accounts, the
  libraries, and the app's and the plugins' settings.
- covers/: the posters (downloaded, uploaded or picked from a page). An uploaded one exists nowhere else.
- custom.css: the owner's own styles.
- translations/: the owner's own translations, <lang>.po (app/i18n.py, #508).
- branding/: the owner's own logo, favicon and login background (app/branding.py, #603, #609); the name and the
  login page's message are in the database.
- library-pictures/: the libraries' own pictures (app/library_pictures.py, #608).
The manga files are not in it, nor the caches (thumbnails, resized pages: made again) or the plugins
installed into /data/plugins (their settings are in the database; install them again).

The plugins' private tables (Plugin.private, Plugin API 74, #481: the activity log's, who did what with
addresses) are left out unless the admin includes them: the copy has the tables, empty. That's also the
tables of a plugin that's gone, as the app remembered them. Tokens (the GitHub token, plugin settings
marked secret) are left out unless asked for; so are all the settings of a plugin that isn't loaded
(which of them are secret isn't known). Password hashes (accounts, locked libraries) and the keys that
sign logins always go along: without them nobody could log in after an import.

Import replaces everything. The file's database is checked and brought up to date on a copy first
(migrations), a file from a newer MangaVibe is refused; then the current database is copied to
/data/backups/before-import-<date>.db and the file's is copied over it, while the app keeps running.
Books are matched by path: the next scan reads every file again (new thumbnails, this server's dates);
progress of books that aren't there is kept like any missing file's (hidden, removed after 30 days; a
library folder that isn't there at all is left alone, so mount it and scan).
"""

import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, UTC
from pathlib import Path

from sqlalchemy import create_engine, text

from app import branding, config, library_pictures
from app.i18n import N_
from app.sqlite_copy import copy_db

type StrPath = str | Path

log = logging.getLogger("mangavibe")

FORMAT = 1  # the file's layout; a newer one is refused
MANIFEST = "manifest.json"
DB_NAME = "mangavibe.db"
COVERS = "covers/"
CSS_NAME = "custom.css"
TRANSLATIONS = "translations/"
# the owner's own pictures: their folder's name (in the file, in DATA_DIR and while importing), and what knows them
PICTURES = {"branding": branding, "library-pictures": library_pictures}
KEEP_SAFETY_COPIES = 3
ACTIVITY_LOG = "activity-log"  # the plugin `include_activity` (the old activity_log=true) includes
# held by an export and by an import: an automatic backup made during an import would mix the two servers' files
_one_at_a_time = threading.Lock()
_SAFE_NAME = re.compile(r"^(?!\.\.?$)[\w.-]+$")  # a plain file name: not "." or ".."


class _Message(Exception):
    """An error for the owner: an English text marked with N_() (in messages.pot) and its {values}, so
    app/api/backup.py says it in the language of the person asking."""

    def __init__(self, text: str, **values: object) -> None:
        super().__init__(text.format(**values) if values else text)
        self.text, self.values = text, values


class ImportRefused(_Message):
    """The file can't be imported; the message says why, for the owner."""


class Busy(_Message):
    """A scan, or a plugin's work, is running: try again when it has finished."""


def backups_dir() -> Path:
    return config.DATA_DIR / "backups"


@contextmanager
def _work_dir() -> Iterator[Path]:
    """A folder on the data volume (an export can be big; /tmp may be small) that is removed after."""
    root = config.DATA_DIR / ".backup-work"
    root.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(dir=root))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def clear_work() -> None:
    """At the start, before any export or import: what one left that the server was stopped in the middle of (each
    a whole copy of the database). Not an import's folder with this server's own posters in it (_swap_files moves
    them to `old`): an uploaded poster exists nowhere else."""
    root = config.DATA_DIR / ".backup-work"
    for p in root.iterdir() if root.is_dir() else ():
        if (p / "old").exists():
            log.warning("An import was interrupted: the posters from before it are in %s", p / "old")
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            with suppress(OSError):
                p.unlink(missing_ok=True)


def _schema_now() -> int:
    from app.db import MIGRATIONS

    return len(MIGRATIONS)


def _version() -> str | None:
    from app import updater

    cur = updater.current()
    return cur.get("version") or (cur.get("sha") or "")[:7] or None


# ---------------------------------------------------------------- export


def _secret_keys() -> dict[str, list[str]]:
    """{settings key: [keys inside it]} of the plugin settings marked secret, for the loaded plugins."""
    from app.plugins import manager as plugins

    out = {}
    for p in plugins.plugins.values():
        keys = [f.key for f in p.setting_defs() if f.secret]
        if keys:
            out[f"plugin:{p.id}"] = keys
    return out


def _strip_tokens(path: StrPath) -> None:
    """Take the tokens out of an exported copy (and VACUUM, so they aren't left in free pages). The
    settings of a plugin that isn't loaded (it failed to load, or was removed) go entirely: which of
    them are secret is only known from the plugin itself."""
    from app.plugin_updates import TOKEN_KEY
    from app.plugins import manager as plugins

    loaded = {f"plugin:{pid}" for pid in plugins.plugins}
    conn = sqlite3.connect(path)
    try:
        conn.execute("DELETE FROM setting WHERE key = ?", (TOKEN_KEY,))
        # each person's own values of a plugin (ctx.user_settings, Plugin API 83): their tokens, often
        conn.execute("DELETE FROM setting WHERE key LIKE 'plugin-personal:%' OR key LIKE 'user:%:plugin-personal:%'")
        for (key,) in conn.execute("SELECT key FROM setting WHERE key LIKE 'plugin:%'").fetchall():
            if key not in loaded:
                conn.execute("DELETE FROM setting WHERE key = ?", (key,))
        for key, secret in _secret_keys().items():
            row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
            try:
                values = json.loads(row[0]) if row and row[0] else None
            except ValueError:
                continue
            if isinstance(values, dict) and any(k in values for k in secret):
                values = {k: v for k, v in values.items() if k not in secret}
                conn.execute("UPDATE setting SET value = ? WHERE key = ?", (json.dumps(values), key))
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def _counts(path: StrPath) -> dict:
    conn = sqlite3.connect(path)
    try:
        return {
            name: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for name, table in (("series", "series"), ("books", "book"), ("progress", "progress"))
        }
    finally:
        conn.close()


def _strip_private(path: StrPath, private: dict[str, list[str]], included: set[str]) -> bool:
    """Empty the private tables ({plugin id: [tables]}, plugins.private_tables) of the plugins not in
    `included` in an exported copy, except a table an included plugin declares too. True when there was one
    to empty. The names were checked (private_name_ok: a plain name, none of the app's own), and are quoted
    too. SQLite's table names are case-insensitive, and so is this."""
    from app.plugins import private_name_ok

    kept = {t.lower() for pid in included for t in private.get(pid, [])}
    conn = sqlite3.connect(path)
    emptied = False
    try:
        for pid, tables in private.items():
            if pid in included:
                continue
            for table in tables:
                if table.lower() in kept or not private_name_ok(table):
                    continue
                found = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? COLLATE NOCASE"
                if conn.execute(found, (table,)).fetchone():
                    conn.execute(f'DELETE FROM "{table}"')  # a checked plain name (private_tables_of)
                    emptied = True
        conn.commit()
        return emptied
    finally:
        conn.close()


def _vacuum(path: StrPath) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()


def export_to(
    dest: Path,
    include_tokens: bool = False,
    include_activity: bool = False,
    include_private: Iterable[str] = (),
    check_database: bool = False,
) -> dict:
    """Write the export to `dest` (a .zip). Returns its manifest. The plugins' private tables (the activity
    log: who did what, with addresses) stay out, empty, except those of the plugins in `include_private`
    (`include_activity`: the Activity log's, as before Plugin API 74). `check_database`: ImportRefused when the
    copy is damaged, so it couldn't be imported (an automatic backup, which replaces older ones, #594)."""
    from app import db as database
    from app.plugins import manager as plugins

    included = set(include_private) | ({ACTIVITY_LOG} if include_activity else set())
    with _one_at_a_time, _work_dir() as work:
        with database.SessionLocal() as session:  # not before the lock: an import may have changed the database
            private = plugins.private_tables(session)
        included &= set(private)
        copy = work / DB_NAME
        with branding.lock:  # (the libraries' too) the pictures the copied database names, not ones changed since
            copy_db(database.db_file(), copy)
            pictures = [(f"{d}/{f.name}", f.read_bytes()) for d, own in PICTURES.items() for f in own.files()]
        if check_database:
            _check_db(copy, {})
        emptied = _strip_private(copy, private, included)
        if not include_tokens:
            _strip_tokens(copy)  # VACUUMs too
        elif emptied:
            _vacuum(copy)  # what was removed isn't left in free pages
        conn = sqlite3.connect(copy)
        try:
            schema = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        finally:
            conn.close()
        manifest = {
            "app": "MangaVibe",
            "format": FORMAT,
            "schema": schema,
            "version": _version(),
            "created": datetime.now(UTC).isoformat(timespec="seconds"),
            "tokens": bool(include_tokens),
            "activity_log": ACTIVITY_LOG in included,
            "private": sorted(included),  # the plugins whose private tables went along (Plugin API 74)
            **_counts(copy),
        }
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(MANIFEST, json.dumps(manifest, indent=2))
            z.write(copy, DB_NAME)
            if config.COVERS_DIR.is_dir():
                for f in sorted(config.COVERS_DIR.iterdir()):
                    if f.is_file() and _SAFE_NAME.match(f.name):
                        # JPEG and WebP are compressed already
                        z.write(f, COVERS + f.name, compress_type=zipfile.ZIP_STORED)
            if config.CUSTOM_CSS.is_file():
                z.write(config.CUSTOM_CSS, CSS_NAME)
            for f in _translation_files(config.TRANSLATIONS_DIR):
                z.write(f, TRANSLATIONS + f.name)
            for name, data in pictures:
                z.writestr(name, data, compress_type=zipfile.ZIP_STORED)
    return manifest


def _translation_files(folder: Path) -> list[Path]:
    """The owner's .po files in a translations folder (plain names only)."""
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".po" and _SAFE_NAME.match(f.name))


# ---------------------------------------------------------------- import


def _manifest(z: zipfile.ZipFile) -> dict:
    try:
        m = json.loads(z.read(MANIFEST))
    except (KeyError, ValueError):
        m = None
    if not isinstance(m, dict) or m.get("app") != "MangaVibe" or DB_NAME not in z.namelist():
        raise ImportRefused(N_("This isn't a MangaVibe export: pick a file made by Settings → Backup → Export."))
    if not isinstance(m.get("format"), int) or m["format"] > FORMAT:
        raise _newer(m)
    if not isinstance(m.get("schema"), int) or m["schema"] > _schema_now():
        raise _newer(m)
    return m


def is_backup(path: Path) -> bool:
    """Whether this version could import the file, by a quick look (not at every byte in it)."""
    try:
        with zipfile.ZipFile(path) as z:
            _manifest(z)
    except Exception:  # noqa: BLE001 - zipfile raises many kinds for a damaged file (RuntimeError, zlib.error...)
        return False
    return True


def _newer(manifest: dict) -> ImportRefused:
    version = manifest.get("version")
    if not version:
        return ImportRefused(
            N_("This file comes from a newer MangaVibe than this one. Update MangaVibe first, then import it.")
        )
    return ImportRefused(
        N_("This file comes from a newer MangaVibe ({version}) than this one. Update MangaVibe first, then import it."),
        version=str(version),
    )


def _check_db(path: Path, manifest: dict) -> None:
    """The file's database opens, isn't damaged and isn't newer than this app."""
    try:
        conn = sqlite3.connect(path)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ImportRefused(N_("The database in this file is damaged."))
            row = conn.execute("SELECT version FROM schema_version").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise ImportRefused(N_("The database in this file can't be read ({error})."), error=str(e)) from e
    if row is None or not isinstance(row[0], int):
        raise ImportRefused(N_("The database in this file has no version."))
    if row[0] > _schema_now():
        raise _newer(manifest)


def _migrate_copy(path: Path) -> None:
    """Bring the file's database up to this version's tables, on its own (not the running one)."""
    from app.db import migrate

    eng = create_engine(f"sqlite:///{path}")
    try:
        migrate(eng)
    finally:
        eng.dispose()


def safety_copy(prefix: str = "before-import") -> Path:
    """Copy the running database to /data/backups/<prefix>-<date>.db; the newest few of each prefix are
    kept (a plugin's copies, e.g. before-reading-import, never push out Backup import's)."""
    from app import db as database

    if not re.fullmatch(r"[a-z0-9-]{1,40}", prefix):
        raise ValueError("prefix: lowercase letters, digits and dashes")
    d = backups_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{prefix}-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.db"
    tmp = dest.with_name(dest.name + ".tmp")
    copy_db(database.db_file(), tmp)
    tmp.replace(dest)
    stamp = re.compile(re.escape(prefix) + r"-\d{4}-\d{2}-\d{2}-\d{6}\.db")
    copies = sorted((p for p in d.glob(f"{prefix}-*.db") if stamp.fullmatch(p.name)), reverse=True)
    for old in copies[KEEP_SAFETY_COPIES:]:
        old.unlink(missing_ok=True)
    return dest


def _unpack_files(z: zipfile.ZipFile, work: Path) -> Path:
    """The file's posters, custom.css, translations and own pictures, unpacked into work/new before anything on the
    server changes (a bad entry or a full disk stops the import here, with nothing replaced)."""
    new = work / "new"
    wanted = {"covers": _SAFE_NAME, "translations": re.compile(r"^[\w.-]+\.po$", re.I)}
    wanted |= {folder: own.FILE_RE for folder, own in PICTURES.items()}
    for folder in wanted:
        (new / folder).mkdir(parents=True)
    for n in z.namelist():
        folder, _, name = n.partition("/")
        if folder in wanted and wanted[folder].match(name):
            with z.open(n) as src, open(new / folder / name, "wb") as dst:
                shutil.copyfileobj(src, dst)
    if CSS_NAME in z.namelist():
        (new / CSS_NAME).write_bytes(z.read(CSS_NAME))
    return new


def _swap_files(new: Path, old: Path) -> None:
    """Put the posters, custom.css, translations and own pictures from `new` in place; this server's go to `old`,
    for _put_back(). The old posters go: series ids now mean the file's series. No custom.css (or translations,
    or logo) in the file: none after. Other files in the translations folder (not .po) stay."""
    (old / "covers").mkdir(parents=True)
    (old / "translations").mkdir()
    for folder in PICTURES:
        (old / folder).mkdir()
    config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
    for f in list(config.COVERS_DIR.iterdir()):
        if f.is_file():
            shutil.move(f, old / "covers" / f.name)
    if config.CUSTOM_CSS.is_file():
        shutil.move(config.CUSTOM_CSS, old / CSS_NAME)
    for f in _translation_files(config.TRANSLATIONS_DIR):
        shutil.move(f, old / "translations" / f.name)
    for folder, own in PICTURES.items():
        for f in own.files():
            shutil.move(f, old / folder / f.name)
    for f in (new / "covers").iterdir():
        shutil.move(f, config.COVERS_DIR / f.name)
    if (new / CSS_NAME).is_file():
        shutil.move(new / CSS_NAME, config.CUSTOM_CSS)
    _move_translations(new / "translations")
    for folder, own in PICTURES.items():
        _move_pictures(new / folder, own.folder())


def _move_pictures(src: Path, dest: Path) -> None:
    for f in src.iterdir():
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(f, dest / f.name)


def _move_translations(src: Path) -> None:
    files = _translation_files(src)
    if files:
        config.TRANSLATIONS_DIR.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.move(f, config.TRANSLATIONS_DIR / f.name)


def _put_back(old: Path) -> None:
    """Undo _swap_files() (as far as it got): this server's posters, custom.css and translations again."""
    if not (old / "covers").is_dir():
        return
    for f in list(config.COVERS_DIR.iterdir()):
        if f.is_file():
            f.unlink(missing_ok=True)
    for f in (old / "covers").iterdir():
        shutil.move(f, config.COVERS_DIR / f.name)
    config.CUSTOM_CSS.unlink(missing_ok=True)
    if (old / CSS_NAME).is_file():
        shutil.move(old / CSS_NAME, config.CUSTOM_CSS)
    if (old / "translations").is_dir():
        for f in _translation_files(config.TRANSLATIONS_DIR):
            f.unlink(missing_ok=True)
        _move_translations(old / "translations")
    for folder, own in PICTURES.items():
        if (old / folder).is_dir():
            for f in own.files():
                f.unlink(missing_ok=True)
            _move_pictures(old / folder, own.folder())


def _clear_caches() -> None:
    """Thumbnails and resized pages are kept by book id, which now means other books."""
    for d in (config.THUMBS_DIR, config.PAGES_DIR):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)


def import_from(src: Path) -> dict:
    """Replace the database, posters, custom.css and translations with the export in `src`. Raises ImportRefused
    (a file that can't be imported: nothing changed) or Busy (a scan is running)."""
    from app import auto_backup, db as database
    from app.metadata import picks, worker
    from app.plugins import manager as plugins
    from app.scanner import walker

    try:
        z = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError):
        raise ImportRefused(N_("This isn't a MangaVibe export (not a .zip file).")) from None
    with z, _one_at_a_time, _work_dir() as work:
        manifest = _manifest(z)
        copy = work / DB_NAME
        with z.open(DB_NAME) as f, open(copy, "wb") as out:
            shutil.copyfileobj(f, out)
        _check_db(copy, manifest)
        _migrate_copy(copy)
        new = _unpack_files(z, work)

        if not walker._lock.acquire(timeout=5):  # no scan writes the old ids into the new database
            raise Busy(N_("A library scan is running. Try again when it has finished."))
        try:
            # nor a metadata match, a plugin's queued event or job, or a plugin's own thread
            with worker.busy, picks.busy, plugins.busy:
                try:
                    if not plugins.stop_all_threads(timeout=60):
                        raise Busy(N_("A plugin is still busy. Try again in a minute."))
                    live = database.db_file()
                    with branding.lock:  # no new name, logo or library picture while it and its files are swapped
                        saved = safety_copy()
                        with database.SessionLocal() as db:
                            backups_before = auto_backup.settings(db)
                        try:
                            database.dispose()
                            copy_db(copy, live)
                            database.dispose()  # no connection keeps what it read of the old one
                            worker.clear()
                            picks.clear()
                            plugins.drop_queued()
                            _swap_files(new, work / "old")
                            with database.SessionLocal() as db:
                                # read every file again: thumbnails, and this server's file dates
                                db.execute(text("UPDATE book SET mtime = -1"))
                                auto_backup.after_import(db, backups_before)
                                database.set_setting(db, worker.QUEUE_KEY, None)  # what the other server was doing
                                db.commit()
                                walker.ensure_libraries(db, config.LIBRARY_PATHS)  # this server's folders
                            counts = _counts(live)
                        except BaseException:
                            # half done: this server's database, posters and custom.css again
                            log.exception("The import failed; putting back the database from before it (%s)", saved)
                            database.dispose()
                            copy_db(saved, live)
                            database.dispose()
                            worker.clear()
                            picks.clear()
                            _put_back(work / "old")
                            raise
                    _clear_caches()  # thumbnails and pages are made again; nothing to put back
                finally:
                    # the plugins start again on whichever database is in place now (their threads were stopped)
                    with database.SessionLocal() as db:
                        plugins.load()
                        plugins.load_switches(db)
                        plugins.start(db)
        finally:
            walker._lock.release()
    log.info(
        "Imported an export from %s (MangaVibe %s); the database before it is in %s",
        manifest.get("created"),
        manifest.get("version"),
        saved,
    )
    walker.start_scan_in_background()
    return {
        "ok": True,
        "safety_copy": str(saved),
        "from": {k: manifest.get(k) for k in ("version", "created")},
        **counts,
    }
