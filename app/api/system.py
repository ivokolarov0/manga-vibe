"""Health, libraries, scanning, settings and plugins."""

import html
import logging
import math
import os
import string
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from sqlalchemy import func
from sqlalchemy.orm import Session

from app import (
    activity,
    config,
    i18n,
    library_notices,
    plugin_screenshots,
    plugin_sources,
    plugin_updates,
    update_notices,
    users,
)
from app.i18n import t
from app.api.common import Route, error_text, get_or_404
from app.users import manage
from app.api.filters import visible_series
from app.db import get_db, get_setting, prefetch_settings, set_setting
from app.models import Book, Library, Series
from app.plugins import (
    CATEGORIES,
    Context,
    OpenUrl,
    Plugin,
    Private,
    SwitchRefused,
    action_result,
    implements,
    job_problem,
    manager as plugins,
    plugin_jobs,
    private_tables_of,
)
from app.plugins.web import PAGE_JOBS, contested_pages, log_failure, ui_of, view_warnings, with_ui
from app.scanner import walker
from app.scanner.deleting import remove_cached_files
from app.scanner.parser import natural_key

router = APIRouter(prefix="/api", route_class=Route)
log = logging.getLogger("mangavibe.plugins")

DEFAULT_SETTINGS = {
    "language": "auto",  # the app's language: auto (the browser's) | en | bg | de | ja ... (app/i18n.py)
    "title_language": "english",  # english | romaji | native
    "theme": "dark",  # dark | light | auto (follows the device)
    "card_size": "medium",  # small | medium | large
    "grid_columns": "auto",  # auto (from the screen width and card size) | 4 | 5 | 6 | 8 | 10 | 12
    "page_width": "contained",  # contained (at most 1400px) | full: the Library and Continue grids fill the screen
    "page_width_series": False,  # with page_width full: the series page fills the screen too
    # auto (from card_size) | a card's minimum width in px, with grid_columns auto (wide screens)
    "card_width": "auto",
    "nav_position": "bottom",  # bottom | top: where the Library / Continue bar sits
    "library_listing": "lazy",  # lazy (infinite scroll) | paged (numbered pages)
    "library_page_size": 80,  # series per page in paged mode: 40 | 80 | 120 (see PAGE_SIZES)
    "library_view": "grid",  # grid (poster cards) | list (one series per row)
    "series_book_view": "grid",  # grid | list | shelf: a series page's books, unless picked for that series
    # the Shelf view's books (Settings -> Display -> Bookshelf, #351; SHELF_LIMITS): spines out, 368 px
    # tall (shelf_spine_size Medium before), walnut (the owner's pick; the old per-browser default was oak)
    "shelf_turn": 90,
    "shelf_height": 368,
    "shelf_overlap": 30,
    "shelf_eye": 140,
    "shelf_wood": "walnut",
    "shelf_ribbon": "auto",  # the reading ribbon: auto (the face that shows more) | spine | cover
    "home_layout": {},  # Home's rows: {"order": [row ids], "hidden": [row ids]} (app/api/home.py)
    "reader_mode": "paged",  # paged | vertical
    "reader_fit": "screen",  # width | height | screen | original
    "reader_spread": "off",  # off | auto (two pages side by side on wide screens) | on (always two)
    "auto_fullscreen": True,
    "preload": 4,
    "reader_autohide": 5,  # seconds until the reader controls hide; 0 = never
    "reader_top_bar": "hide",  # hide (with the controls) | always | room (while the page leaves room above it)
    "reader_drawer_side": "right",  # right | left: which side the reader options slide in from
    "reader_tap_layout": "default",  # default | one-handed | off: what tapping the page does
    "reader_progress": "bottom",  # bottom | top | left | right | hidden: the thin progress line (#363)
    "reader_volume_keys": True,  # Android app: the volume keys turn pages in the reader
    "overlay_opacity": 100,  # plugin overlay boxes: background opacity in %, 0 = see-through
    "overlay_outline": "off",  # off | thin | thick: a white outline around overlay text
    "reader_brightness": 100,  # page brightness in %: 100, 85, 70, 55, 40 (CSS filter on the page images)
    "reader_contrast": 100,  # page contrast in %: 75, 100, 125, 150
    "reader_colors": "normal",  # normal | dark (inverted) | warm (sepia) | dark-warm
    "reader_crop": "off",  # off | on: cut plain white/black borders off the pages (#397)
    "reader_wide": "whole",  # whole | split | turn: a double page in one-page mode (#398)
    "reader_split_order": "right",  # right | left | auto (the book's page order): a split page's first half (#418)
    "reader_scroll_speed": 5,  # vertical mode's auto-scroll (#399): step 1 (slow) ... 10 (fast)
    "reader_scroll_touch": "resume",  # resume | pause: auto-scroll after a touch or a scroll by hand
    "auto_match": True,  # match new series automatically
    "match_threshold": 90,  # auto-accept score (0-100)
    # the metadata sources' order (plugin ids, Settings → Metadata, #502): the first is the main source;
    # empty = AniList, MangaUpdates, then the others (app/metadata/service.py's ordered_providers)
    "metadata_order": [],
    "include_adult": False,  # include adult results from AniList
    "auto_update": True,  # check GitHub for a new version once a day
}


@router.get("/health")
def health() -> dict:
    return {"ok": True}


@router.get("/libraries")
def libraries(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    """The library folders. series: how many of the folder's series the request may see (e.g. a
    locked library's aren't counted). Where they are (root_path, host_path) is None but for admins."""
    paths = users.current().can_manage
    counts = dict(
        db.query(Series.library_id, func.count(Series.id))
        .filter(Series.missing_since.is_(None), *visible_series(db, request))
        .group_by(Series.library_id)
        .all()
    )
    return [
        {
            "id": lib.id,
            "name": lib.name,
            "root_path": lib.root_path if paths else None,
            "series": counts.get(lib.id, 0),
            "available": Path(lib.root_path).is_dir(),
            "host_path": lib.host_path if paths else None,
        }
        for lib in db.query(Library)
    ]


class LibraryPatch(BaseModel):
    host_path: str | None = None  # the folder outside Docker; "" clears it


@router.patch("/libraries/{lib_id}", dependencies=[manage])
def patch_library(lib_id: int, body: LibraryPatch, db: Session = Depends(get_db)) -> dict:
    """The folder's path outside Docker (shown and copied on the series page)."""
    lib = get_or_404(db, Library, lib_id)
    was = lib.host_path
    if body.host_path is not None:
        lib.host_path = body.host_path.strip() or None
    db.commit()
    if lib.host_path != was:
        activity.log(
            "folder.changed",
            lib.root_path,
            target=("folder", lib.id),
            details={"host_path": {"old": was, "new": lib.host_path}},
        )
    return {"ok": True}


class LibraryBody(BaseModel):
    root_path: str
    name: str | None = None


@router.post("/libraries", dependencies=[manage])
def add_library(body: LibraryBody, db: Session = Depends(get_db)) -> dict:
    """Add a folder and scan it. Plugins hear about it (on_folders_changed), e.g. the libraries plugin
    gives it the library named like it."""
    root = Path(body.root_path)
    if not root.is_absolute() or not root.is_dir():
        raise HTTPException(
            400,
            t("Folder {path} does not exist inside the container. Mount it as a volume first.", path=body.root_path),
        )
    resolved = root.resolve()
    data = config.DATA_DIR.resolve()
    if resolved == data or data in resolved.parents:
        raise HTTPException(400, "That is MangaVibe's own data folder, not a manga folder")
    if db.query(Library).filter_by(root_path=str(root)).one_or_none():
        raise HTTPException(400, "Library already exists")
    lib = Library(name=body.name or root.name, root_path=str(root))
    db.add(lib)
    removed = set(get_setting(db, "removed_libraries", []) or [])
    removed.discard(str(root))
    set_setting(db, "removed_libraries", sorted(removed))
    db.commit()
    plugins.run_hook(db, "on_folders_changed")
    db.commit()
    activity.log("folder.added", lib.root_path, target=("folder", lib.id))
    walker.start_scan_in_background(lib.id)  # only the new folder; the others are up to date
    return {"id": lib.id}


@router.delete("/libraries/{lib_id}", dependencies=[manage])
def delete_library(lib_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """Removes the library folder from the app's database only (its series and their progress go
    with it). Files are never touched. Remembered, so a folder from LIBRARY_PATHS isn't added back on
    the next start. Refused while some of its series are hidden from the request (e.g. in a locked
    library): that would remove them without the password."""
    lib = get_or_404(db, Library, lib_id)
    conds = visible_series(db, request)
    if conds:
        mine = db.query(Series.id).filter(Series.library_id == lib.id)
        if mine.filter(*conds).count() < mine.count():
            raise HTTPException(403, "Unlock the folder's library first")
    removed = set(get_setting(db, "removed_libraries", []) or [])
    removed.add(lib.root_path)
    set_setting(db, "removed_libraries", sorted(removed))
    # the files the app made for its series (posters, thumbnails, spine pictures) go with the rows
    files = {
        sid: [b for (b,) in db.query(Book.id).filter(Book.series_id == sid)]
        for (sid,) in db.query(Series.id).filter(Series.library_id == lib.id)
    }
    series = len(files)
    db.delete(lib)
    db.flush()
    plugins.run_hook(db, "on_folder_removed", lib)  # e.g. the library made for it goes when empty
    db.commit()
    for sid, book_ids in files.items():
        remove_cached_files(sid, book_ids)
    activity.log("folder.removed", lib.root_path, target=("folder", lib_id), details={"series": series})
    return {"ok": True}


# folders that are part of the container system, never a manga library
SYSTEM_DIRS = {
    "bin",
    "boot",
    "dev",
    "etc",
    "lib",
    "lib32",
    "lib64",
    "libx32",
    "proc",
    "run",
    "sbin",
    "sys",
    "usr",
    "var",
    "tmp",
    "app",
    "root",
    "srv",
    "opt",
    "home",
    "snap",
    "lost+found",
}


@router.get("/folders", dependencies=[manage])
def folders(path: str = "", db: Session = Depends(get_db)) -> dict:
    """Folders inside the container, for the 'Add folder' picker. Only names of folders, nothing else."""
    libs = {lib.root_path for lib in db.query(Library)}
    data = config.DATA_DIR.resolve()
    if not path:
        if os.name == "nt":  # local development on Windows: list drives
            roots = [Path(f"{d}:/") for d in string.ascii_uppercase if Path(f"{d}:/").exists()]
            return {
                "path": "",
                "parent": None,
                "dirs": [{"name": str(r), "path": str(r), "library": False} for r in roots],
            }
        path = "/"
    base = Path(path)
    if not base.is_absolute() or not base.is_dir():
        raise HTTPException(400, "Folder not found")
    out: list[dict] = []
    try:
        entries = sorted(os.scandir(base), key=lambda e: natural_key(e.name))
    except OSError as e:
        raise HTTPException(403, t("Can't open this folder: {error}", error=e.strerror)) from None
    for e in entries:
        try:
            if not e.is_dir() or e.name.startswith((".", "@", "#")):
                continue
        except OSError:
            continue
        if str(base) == "/" and e.name in SYSTEM_DIRS:
            continue
        p = Path(e.path)
        if p.resolve() == data:
            continue
        out.append({"name": e.name, "path": str(p), "library": str(p) in libs})
    parent = None if base.parent == base else str(base.parent)
    return {"path": str(base), "parent": parent, "dirs": out}


@router.post("/scan", dependencies=[manage])
def scan() -> dict:
    return {"started": walker.start_scan_in_background(), **walker.status}


@router.post("/libraries/{lib_id}/scan", dependencies=[manage])
def scan_one_library(lib_id: int, db: Session = Depends(get_db)) -> dict:
    """Scan only this library folder. Only one scan runs at a time: started is False if one is running."""
    get_or_404(db, Library, lib_id)
    return {"started": walker.start_scan_in_background(lib_id), **walker.status}


@router.get("/scan/status")
def scan_status() -> dict:
    return walker.status


# Settings → Reader, and the theme: each user's own (app/users.py), starting from the shared ones (the
# owner's). The rest is the app's, changed by admins only.
PERSONAL_SETTINGS = {
    "theme",
    "language",
    "reader_mode",
    "reader_fit",
    "reader_spread",
    "auto_fullscreen",
    "preload",
    "reader_autohide",
    "reader_top_bar",
    "reader_drawer_side",
    "reader_tap_layout",
    "reader_volume_keys",
    "overlay_opacity",
    "reader_progress",
    "overlay_outline",
    "reader_brightness",
    "reader_contrast",
    "reader_colors",
    "reader_crop",
    "reader_wide",
    "reader_split_order",
    "reader_scroll_speed",
    "reader_scroll_touch",
    # the library page's own "per page" picker and grid/list switch, there for everyone
    "library_page_size",
    "library_view",
    # how a series page shows its books when not picked for that series (SeriesState.book_view)
    "series_book_view",
    "shelf_turn",
    "shelf_height",
    "shelf_overlap",
    "shelf_eye",
    "shelf_wood",
    "shelf_ribbon",
    # what suits depends on the person's screen
    "grid_columns",
    "card_width",
    "page_width",
    "page_width_series",
    # the Home page's rows (#291)
    "home_layout",
}

# The "per page" choices: they divide evenly by 2, 4, 5, 8 and 10 columns (120 also by 3, 6 and 12), so
# the last row of a page is full at most widths. Sizes saved before (30, 60) map to the next one up.
PAGE_SIZES = (40, 80, 120)


def _page_size(v: Any) -> int:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return DEFAULT_SETTINGS["library_page_size"]
    return v if v in PAGE_SIZES else next((n for n in PAGE_SIZES if n >= v), PAGE_SIZES[-1])


# "Hide controls after" (reader_autohide): 0 is never, else at least half a second (shorter would hide the
# bars before they can be used) and at most an hour
AUTOHIDE_MIN, AUTOHIDE_MAX = 0.5, 3600


def _autohide_number(v: Any) -> float | None:
    """reader_autohide as a number (int when whole), or None when it isn't one."""
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):  # nan, inf, -inf
        return None
    return int(n) if n.is_integer() else n


def _autohide(v: Any) -> float:
    """A saved reader_autohide as the reader uses it: anything not a positive number is never (0), and
    a time too short or too long is brought into range."""
    n = _autohide_number(v)
    if n is None or n <= 0:
        return 0
    return min(max(n, AUTOHIDE_MIN), AUTOHIDE_MAX)


SCROLL_SPEEDS = {str(n) for n in range(1, 11)}  # auto-scroll's speed steps (#399), image_reader.js SPEEDS
BOOK_VIEWS = ("grid", "list", "shelf")  # a series page's books: covers, rows, books on a bookcase (#337)
# where the reader's thin progress line goes (#363): along that edge of the screen, or nowhere
READER_PROGRESS = ("bottom", "top", "left", "right", "hidden")
# Settings -> Display -> Bookshelf (#351): how the Shelf view stands its books, whole numbers within these
# (js/bookcase.js has the same): the turn in degrees (0 covers out ... 90 spines out), a book's height in
# px, how much of a cover the book before it hides in %, how high the eye is above the row in px; and
# the wood
SHELF_LIMITS = {"shelf_turn": (0, 90), "shelf_height": (160, 520), "shelf_overlap": (0, 55), "shelf_eye": (0, 420)}
SHELF_WOODS = ("oak", "walnut", "birch", "white")
# where the ribbon of the volume being read shows: on the face that shows more at the turn, or always the
# spine, or always the cover (both at once looked bad on a turned book)
SHELF_RIBBONS = ("auto", "spine", "cover")
# the spine sizes before (shelf_spine_size, #346) and the heights they were
OLD_SPINE_SIZES = {"small": 196, "medium": 368, "large": 490}


def _shelf_height(db: Session) -> Any:
    """The person's book height: theirs, else the spine size they picked before, else the same from the
    shared settings (the owner's), else the default."""
    for prefix in dict.fromkeys((users.personal_key(""), "")):  # theirs, then the shared ones (once for the owner)
        v = get_setting(db, prefix + "shelf_height")
        if v is not None:
            return v
        old = get_setting(db, prefix + "shelf_spine_size")
        if old in OLD_SPINE_SIZES:
            return OLD_SPINE_SIZES[old]
    return DEFAULT_SETTINGS["shelf_height"]


def _check_shelf(known: dict) -> None:
    for k, (lo, hi) in SHELF_LIMITS.items():
        if k in known:
            v = known[k]
            # a float only when whole: NaN and Infinity (which JSON bodies may carry) are not
            whole = isinstance(v, int) or (isinstance(v, float) and v.is_integer())
            if isinstance(v, bool) or not whole or not lo <= v <= hi:
                raise HTTPException(400, f"{k}: a whole number from {lo} to {hi}")
            known[k] = int(v)
    if "shelf_wood" in known and known["shelf_wood"] not in SHELF_WOODS:
        raise HTTPException(400, "Unknown wood")
    if "shelf_ribbon" in known and known["shelf_ribbon"] not in SHELF_RIBBONS:
        raise HTTPException(400, "Unknown ribbon place")


def personal_setting(db: Session, key: str) -> Any:
    """A Settings → Reader value for the current user: their own, else the shared one, else the default."""
    shared = get_setting(db, key, DEFAULT_SETTINGS[key])
    v = get_setting(db, users.personal_key(key), shared)
    if key == "reader_autohide":
        return _autohide(v)
    if key == "shelf_height":
        return _shelf_height(db)
    return _page_size(v) if key == "library_page_size" else v


@router.get("/translations/template", dependencies=[manage])
def translation_template(lang: str | None = None) -> Response:
    """A file to start a translation of your own from (Settings → Display, #508): no lang, the blank template
    (messages.pot); a language, its .po with every text the app has, the app's translations and the owner's
    own filled in. It goes in the data folder's translations/ (app/i18n.py)."""
    try:
        text = i18n.template(lang)
    except ValueError:
        raise HTTPException(400, "That isn't a language code (e.g. fr or pt-BR)") from None
    name = f"{lang}.po" if lang else "messages.pot"
    return Response(
        text.encode("utf-8"),
        media_type="text/x-gettext-translation; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/settings")
def get_settings(db: Session = Depends(get_db)) -> dict:
    """The settings as the current user sees them, and who that is ("me": with accounts, a person;
    without, the owner who may do everything)."""
    # every key this reads, in one query (#533): the shared ones, the person's own, the old spine size
    personal = [*PERSONAL_SETTINGS, "shelf_spine_size"]
    prefetch_settings(db, [*DEFAULT_SETTINGS, "shelf_spine_size", *(users.personal_key(k) for k in personal)])
    out = {
        k: personal_setting(db, k) if k in PERSONAL_SETTINGS else get_setting(db, k, v)
        for k, v in DEFAULT_SETTINGS.items()
    }
    me = users.current()
    return {**out, "me": {"id": me.id, "name": me.name, "can_manage": me.can_manage}}


@router.put("/settings")
def put_settings(body: dict, db: Session = Depends(get_db)) -> dict:
    """Settings → Reader and the theme are saved for the current user; the others only by an admin."""
    known = {k: v for k, v in body.items() if k in DEFAULT_SETTINGS}
    if any(k not in PERSONAL_SETTINGS for k in known) and not users.current().can_manage:
        raise HTTPException(403, "Only an admin can change these settings")
    if "reader_autohide" in known:
        n = _autohide_number(known["reader_autohide"])
        if n is None or not (n == 0 or AUTOHIDE_MIN <= n <= AUTOHIDE_MAX):
            raise HTTPException(
                400, t("Hide controls after: 0 (never) or {min} to {max} seconds", min=AUTOHIDE_MIN, max=AUTOHIDE_MAX)
            )
        known["reader_autohide"] = n
    if "series_book_view" in known and known["series_book_view"] not in BOOK_VIEWS:
        raise HTTPException(400, "Unknown books view")
    if "reader_progress" in known and known["reader_progress"] not in READER_PROGRESS:
        raise HTTPException(400, "Unknown progress line place")
    if "reader_crop" in known and known["reader_crop"] not in ("off", "on"):
        raise HTTPException(400, "Crop borders: off or on")
    if "reader_wide" in known and known["reader_wide"] not in ("whole", "split", "turn"):
        raise HTTPException(400, "Wide pages: whole, split or turn")
    if "reader_split_order" in known and known["reader_split_order"] not in ("right", "left", "auto"):
        raise HTTPException(400, "Split order: right, left or auto")
    if "reader_scroll_speed" in known:
        v = known["reader_scroll_speed"]
        if isinstance(v, bool) or not isinstance(v, (int, float, str)) or str(v).strip() not in SCROLL_SPEEDS:
            raise HTTPException(400, "Auto-scroll speed: 1 to 10")
        known["reader_scroll_speed"] = int(str(v).strip())
    if "reader_scroll_touch" in known and known["reader_scroll_touch"] not in ("resume", "pause"):
        raise HTTPException(400, "Auto-scroll after a touch: resume or pause")
    _check_shelf(known)
    if "home_layout" in known:
        from app.api.home import clean_layout

        known["home_layout"] = clean_layout(known["home_layout"])
    if "metadata_order" in known:
        v = known["metadata_order"]
        if not isinstance(v, list) or len(v) > 100 or any(not isinstance(x, str) or not 0 < len(x) <= 64 for x in v):
            raise HTTPException(400, "Metadata sources' order: a list of plugin ids")
        known["metadata_order"] = list(dict.fromkeys(v))  # each once
    # the app's settings in the activity log, with the old and new value; each person's own (the theme,
    # the reader) are theirs, not the admin's business
    changed = {
        k: (get_setting(db, k, DEFAULT_SETTINGS[k]), v)
        for k, v in known.items()
        if k not in PERSONAL_SETTINGS and get_setting(db, k, DEFAULT_SETTINGS[k]) != v
    }
    for k, v in known.items():
        set_setting(db, users.personal_key(k) if k in PERSONAL_SETTINGS else k, v)
    db.commit()
    for k, (old, new) in changed.items():
        activity.log("setting.changed", k, details={"setting": k, "old": old, "new": new})
    if "auto_update" in changed:  # update checks off: their notifications go; on: what's offered is told again
        update_notices.sync_app(db)
        update_notices.sync_plugins(db)
    return get_settings(db)


def _plugin_status(p: Plugin, db: Session) -> str:
    if plugins.get(p.id) is None or not implements(p, "status"):
        return ""
    try:
        return str(p.status(Context(p, db)) or "")
    except Exception as e:  # noqa: BLE001 - a broken status line must not break the Settings page
        log_failure(p, "status()", e)
        return f"Error: {error_text(e)}"


def _plugin_folder(p: Plugin) -> Path | None:
    """A folder plugin's folder (where its screenshots are); None for a single-file plugin."""
    path = plugins.paths.get(p.id)
    return path.parent if path is not None and path.name == "__init__.py" else None


def _own_screenshots(p: Plugin) -> list[dict]:
    """The screenshots a folder plugin gives in its class (a single-file one's are in its plugins.json entry)."""
    return plugin_screenshots.clean(p.screenshots) if _plugin_folder(p) is not None else []


def _plugin_dict(p: Plugin, db: Session) -> dict:
    ctx = Context(p, db)
    saved = ctx.settings
    categories = plugins.categories_of(p)
    # what it says, in the language of the person asking (#263): the built-in plugins' words are in the app's
    # .po files, another plugin's in its own i18n/<lang>.po; a text nobody translated stays as it is
    return {
        "id": p.id,
        "name": t(p.name),
        "version": p.version,
        "description": t(p.description),
        # pictures of what it adds, in its folder (#510); GET /api/plugins/<id>/screenshots/<n> serves them
        "screenshots": [
            {"caption": t(s["caption"]) if s["caption"] else "", "highlight": s["highlight"]}
            for s in _own_screenshots(p)
        ],
        "enabled": p.id not in plugins.disabled,
        # where Settings -> Plugins lists it: the main category first, the others are tags
        "category": categories[0],
        "categories": categories,
        "builtin": plugins.is_builtin(p.id),  # comes with the app (app/plugins/builtin/)
        # its own file or folder in plugins/: Uninstall deletes it
        "removable": plugin_sources.removable_path(p) is not None,
        "provider": p.is_provider,
        "fields": [t(f.label) for f in p.fields],
        "ui": with_ui(p),  # adds to the page: switching it on or off adds or removes that (app.js)
        "actions": [t(a.label) for a in p.actions],
        "settings": [
            {
                "key": f.key,
                "label": t(f.label),
                "help": t(f.help) if f.help else f.help,
                "secret": f.secret,
                "options": [[str(v), t(str(label))] for v, label in f.options],
                "value": "" if f.secret else str(ctx.setting(f.key) or ""),
                "saved": bool(saved.get(f.key)),
            }
            for f in p.setting_defs()
        ],
        "global_actions": [
            {"key": a.key, "label": t(a.label), "confirm": t(a.confirm) if a.confirm else a.confirm}
            for a in p.global_actions
        ],
        "permissions": [t(x) for x in plugin_updates.permissions_of(p)],
        "status": _plugin_status(p, db),
        "update": plugin_updates.info(db, p),
        # jobs (Plugin API 15): what it does and needs, and why it doesn't run although it's on
        "provides": plugin_jobs(p, "provides"),
        "requires": plugin_jobs(p, "requires"),
        "blocked": plugins.blocked.get(p.id, "") if p.id not in plugins.disabled else job_problem(p),
        # the jobs MangaVibe needs that only this plugin does now: it can't be switched off (Required)
        "required_for": plugins.required_by(p),
        # its views (Plugin API 17): a template that's missing or fails, or a slot it leaves out
        "warnings": view_warnings(p),
        # tables a backup leaves out unless included (Plugin API 74): the Backup page's row for them
        "private": (
            {"label": t(p.private.label), "hint": t(p.private.hint) if p.private.hint else ""}
            if isinstance(p.private, Private) and private_tables_of(p)
            else None
        ),
    }


@router.get("/plugins", dependencies=[manage])
def list_plugins(db: Session = Depends(get_db)) -> dict:
    # each plugin's saved settings and the update states, in one query, not two per plugin (#533)
    prefetch_settings(db, ["plugin_updates", *(f"plugin:{pid}" for pid in plugins.plugins)])
    return {
        "plugins": [_plugin_dict(p, db) for p in plugins.plugins.values()],
        "errors": plugins.errors,
        "categories": CATEGORIES,
        "jobs": plugins.jobs_info(),  # the parts of the app plugins do, and which do them now
        # the jobs drawn when the page is put together: switching a plugin for one reloads the page
        "page_jobs": sorted(PAGE_JOBS),
        # built-in plugins someone used that are now installed from their own repo
        "moved": [{"id": pid, **m} for pid, m in plugins.moved.items()],
        # where the token for private plugin repos comes from: "settings", "env" or "" (never the token)
        "github_token": plugin_updates.token_source(db),
    }


@router.get("/plugins/status", dependencies=[manage])
def plugins_status(db: Session = Depends(get_db)) -> dict:
    """Only the plugins' status lines (e.g. "Queue: 12 pages"), plugin id -> its line, of the running plugins that
    have one: what Settings → Plugins asks every few seconds to keep them live (#533), not the whole list."""
    return {"status": {p.id: _plugin_status(p, db) for p in plugins.plugins.values() if implements(p, "status")}}


class GitHubToken(BaseModel):
    token: str = ""


@router.put("/plugins/github-token", dependencies=[manage])
def save_github_token(body: GitHubToken, db: Session = Depends(get_db)) -> dict:
    """The GitHub token updates use for private plugin repos. "" removes it (GITHUB_TOKEN, if set,
    is used then). It is never sent back."""
    plugin_updates.set_token(db, body.token)
    # never the token itself: only that it was saved or removed
    activity.log(
        "setting.changed",
        "github_token",
        details={"setting": "github_token", "secret": True, "cleared": not body.token},
    )
    return {"github_token": plugin_updates.token_source(db)}


def _enabled_plugin(plugin_id: str) -> Plugin:
    p = plugins.get(plugin_id)
    if p is None:
        raise HTTPException(404, "Plugin not found or switched off")
    return p


@router.put("/plugins/{plugin_id}/settings", dependencies=[manage])
def save_plugin_settings(plugin_id: str, body: dict, db: Session = Depends(get_db)) -> dict:
    """Save the plugin's Settings boxes. Only the keys it declared; "" clears a value."""
    p = _enabled_plugin(plugin_id)
    ctx = Context(p, db)
    values = ctx.settings
    before = dict(values)
    defs = p.setting_defs()
    for f in defs:
        if f.key in body:
            v = str(body[f.key] or "").strip()
            if v and f.options and v not in {str(o) for o, _ in f.options}:
                raise HTTPException(400, t("{label}: not one of the options", label=t(f.label)))
            if v:
                values[f.key] = v
            else:
                values.pop(f.key, None)
    ctx.save_settings(values)
    db.commit()
    for f in defs:
        old, new = before.get(f.key), values.get(f.key)
        if old != new:  # a secret one: only that it changed, never its value
            values_part = {"secret": True, "cleared": not new} if f.secret else {"old": old, "new": new}
            activity.log(
                "setting.changed",
                f"{p.id}.{f.key}",
                target=("plugin", p.id),
                details={"plugin": p.id, "setting": f.key, **values_part},
            )
    return _plugin_dict(p, db)


@router.post("/plugins/{plugin_id}/actions/{action_key}", dependencies=[manage])
def run_global_action(plugin_id: str, action_key: str, db: Session = Depends(get_db)) -> dict:
    p = _enabled_plugin(plugin_id)
    if action_key not in {a.key for a in p.global_actions}:
        raise HTTPException(404, "Action not found")
    try:
        result = p.run_global_action(Context(p, db), action_key)
        db.commit()
    except Exception as e:
        db.rollback()
        log.exception("Plugin %s failed in run_global_action(%r)", p.id, action_key)
        raise HTTPException(500, t("Plugin error: {error}", error=error_text(e))) from None
    return action_result(result)


@router.get("/plugins/{plugin_id}/ui", dependencies=[manage])
def plugin_ui(plugin_id: str, safe: bool = False) -> dict:
    """What a switched-on plugin adds to the page (markup per slot, script, style), so the page can add
    it without reloading (app.js, app/plugins/web.py). safe: for a page in safe mode (/?safe=1)."""
    return ui_of(_enabled_plugin(plugin_id), safe=safe)


@router.get("/plugins/{plugin_id}/web/{path:path}", dependencies=[manage])
def plugin_web(plugin_id: str, path: str, request: Request, db: Session = Depends(get_db)) -> Response:
    """A page a plugin answers itself, e.g. where a website sends you back after logging in."""
    p = _enabled_plugin(plugin_id)
    if not implements(p, "handle_web"):
        raise HTTPException(404, "This plugin has no web pages")
    try:
        result = p.handle_web(Context(p, db), path, dict(request.query_params))
        db.commit()
    except Exception as e:
        db.rollback()
        log.exception("Plugin %s failed in handle_web(%r)", p.id, path)
        result = f"{p.name} failed: {error_text(e)}"
    if isinstance(result, OpenUrl):
        return RedirectResponse(result.url, status_code=303)
    if result is None:
        raise HTTPException(404, "Not found")
    return HTMLResponse(_message_page(p.name, str(result)))


def _picture(data: bytes, media: str) -> Response:
    # kept a while by the browser: Get more's pictures are asked from GitHub, an installed plugin's change
    # only when it's updated
    return Response(data, media_type=media, headers={"Cache-Control": "private, max-age=600"})


@router.get("/plugins/{plugin_id}/screenshots/{n}", dependencies=[manage])
def plugin_screenshot(plugin_id: str, n: int) -> Response:
    """Screenshot `n` (from 0) of an installed folder plugin, from its folder (#510)."""
    p = plugins.plugins.get(plugin_id)
    folder = _plugin_folder(p) if p is not None else None
    shots = _own_screenshots(p) if p is not None else []
    if folder is None or not 0 <= n < len(shots):
        raise HTTPException(404, "No such screenshot")
    try:
        return _picture(*plugin_screenshots.read_file(folder, shots[n]["image"]))
    except plugin_screenshots.ShotError as e:
        raise HTTPException(404, str(e)) from None


def _message_page(title: str, message: str) -> str:
    t, m = html.escape(title), html.escape(message)
    return (
        f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>{t}</title><body style='font:16px system-ui;max-width:32rem;margin:3rem auto;"
        f"padding:0 1rem'><h1 style='font-size:1.3rem'>{t}</h1><p>{m}</p>"
        f"<p><a href='/#/settings/plugins'>Back to MangaVibe</a></p></body>"
    )


class PluginToggle(BaseModel):
    enabled: bool


@router.put("/plugins/{plugin_id}", dependencies=[manage])
def toggle_plugin(plugin_id: str, body: PluginToggle, db: Session = Depends(get_db)) -> dict:
    """Switch a plugin on or off. Off is refused while the plugin says it can't be (e.g. libraries
    while one has a password: its series would show to everyone)."""
    if plugin_id not in plugins.plugins:
        raise HTTPException(404, "Plugin not found")
    was_on = plugin_id not in plugins.disabled
    try:
        done = plugins.switch(db, plugin_id, body.enabled)
    except SwitchRefused as e:
        raise HTTPException(409, str(e)) from None
    if was_on != body.enabled:
        p = plugins.plugins[plugin_id]
        # the others it switched on or off with it (a plugin it replaced in a job, one it needs)
        others = {
            k: [plugins.plugins[i].name for i in done[k] if i != plugin_id and i in plugins.plugins]
            for k in ("started", "stopped")
        }
        activity.log(
            "plugin.enabled" if body.enabled else "plugin.disabled",
            p.name,
            target=("plugin", p.id),
            details={"version": p.version, **{k: v for k, v in others.items() if v}},
        )
    # what the page adds or takes out without reloading: this plugin, the one it replaced, and the
    # ones whose need is met now or no longer (app.js)
    ui = lambda ids: [i for i in ids if with_ui(plugins.plugins[i])]
    return {
        "ok": True,
        "started": done["started"],
        "stopped": done["stopped"],
        "ui_started": ui(done["started"]),
        "ui_stopped": ui(done["stopped"]),
        # a page of its own another running plugin has too (Plugin API 66): who has it is worked out
        # when the page loads, so it loads again
        "reload": contested_pages(done["started"] + done["stopped"]),
    }


def _installed_plugin(plugin_id: str) -> Plugin:
    p = plugins.plugins.get(plugin_id)  # switched-off plugins can be updated too
    if p is None:
        raise HTTPException(404, "Plugin not found")
    if not plugin_updates.path_of(p):
        raise HTTPException(
            400,
            "MangaVibe can't update this plugin: it doesn't name a GitHub repo, "
            "or it isn't a file or folder of its own in the plugins folder",
        )
    return p


@router.post("/plugins/{plugin_id}/updates/skip", dependencies=[manage])
def skip_plugin_update(plugin_id: str, db: Session = Depends(get_db)) -> dict:
    p = _installed_plugin(plugin_id)
    plugin_updates.skip(db, p.id)
    update_notices.sync_plugins(db)  # the admins' "N plugin updates" notification
    return _plugin_dict(p, db)


@router.delete("/plugins/{plugin_id}/updates/skip", dependencies=[manage])
def unskip_plugin_update(plugin_id: str, db: Session = Depends(get_db)) -> dict:
    p = _installed_plugin(plugin_id)
    plugin_updates.unskip(db, p.id)
    update_notices.sync_plugins(db)
    return _plugin_dict(p, db)


@router.post("/plugins/{plugin_id}/updates/check", dependencies=[manage])
def check_plugin_update(plugin_id: str, db: Session = Depends(get_db)) -> dict:
    p = _installed_plugin(plugin_id)
    plugin_updates.check(db, p)
    update_notices.sync_plugins(db)
    return _plugin_dict(p, db)


def _accepted(body: dict | None) -> list[str]:
    accepted = (body or {}).get("accept_permissions") or []
    if not isinstance(accepted, list):
        raise HTTPException(400, "accept_permissions must be a list")
    return [str(x) for x in accepted]


def _version(body: dict | None) -> str | None:
    v = (body or {}).get("version")
    if v is not None and not isinstance(v, str):
        raise HTTPException(400, "version must be a text")
    return v


def _put_in_version(
    db: Session, run: Callable[[], object], kind: str, plugin_id: str, details: dict | None = None
) -> dict:
    """Run an install, update or restore; then log `kind` for `plugin_id`, with the versions."""
    was = plugins.plugins.get(plugin_id)
    old = was.version if was else None
    try:
        message = run()
    except plugin_updates.NeedsApproval as e:
        # 409: the browser shows the list and sends it back once the owner agrees
        raise HTTPException(409, {"message": str(e), "permissions": e.permissions}) from None
    except plugin_updates.UpdateError as e:
        raise HTTPException(400, str(e)) from None
    update_notices.sync_plugins(db)  # the update that went in isn't news any more
    if kind:
        p = plugins.plugins.get(plugin_id)
        activity.log(
            kind,
            p.name if p else plugin_id,
            target=("plugin", plugin_id),
            details={**({"from": old} if old else {}), "to": p.version if p else None, **(details or {})},
        )
    return {"message": message, **list_plugins(db)}


@router.post("/plugins/{plugin_id}/updates/install", dependencies=[manage])
def install_plugin_update(plugin_id: str, body: dict | None = None, db: Session = Depends(get_db)) -> dict:
    """The newest release, or the release tagged `version` (older ones too)."""
    _installed_plugin(plugin_id)
    accepted, version = _accepted(body), _version(body)
    return _put_in_version(
        db,
        lambda: plugin_updates.install(db, plugin_id, accepted, version),
        "plugin.updated",
        plugin_id,
        {"permissions": accepted} if accepted else None,
    )


@router.post("/plugins/{plugin_id}/updates/restore", dependencies=[manage])
def restore_plugin_version(plugin_id: str, body: dict | None = None, db: Session = Depends(get_db)) -> dict:
    """Put back the version `version` kept in plugins/.backup/."""
    _installed_plugin(plugin_id)
    accepted, version = _accepted(body), _version(body)
    if not version:
        raise HTTPException(400, "Which version? Send it as version")
    return _put_in_version(
        db,
        lambda: plugin_updates.restore(db, plugin_id, version, accepted),
        "plugin.restored",
        plugin_id,
        {"permissions": accepted} if accepted else None,
    )


@router.get("/plugins/{plugin_id}/updates/releases", dependencies=[manage])
def plugin_releases(plugin_id: str, db: Session = Depends(get_db)) -> dict:
    p = _installed_plugin(plugin_id)
    try:
        return {"releases": plugin_updates.releases(db, p)}
    except plugin_updates.UpdateError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/plugins/available", dependencies=[manage])
def available_plugins(refresh: bool = False, db: Session = Depends(get_db)) -> dict:
    """The plugin sources and the plugins they list (Settings → Plugins → Get plugins)."""
    if refresh:
        plugin_screenshots.forget()  # the newest releases' tags and their pictures, asked again too
    return plugin_sources.available(db, refresh)


@router.get("/plugins/available/screenshot", dependencies=[manage])
def available_screenshot(source: str, plugin: str, n: int, db: Session = Depends(get_db)) -> Response:
    """Screenshot `n` (from 0) of a plugin a source lists: from its repo at the newest release's tag (#510)."""
    try:
        e = plugin_sources.find(db, source, plugin)
    except plugin_updates.UpdateError as ex:
        raise HTTPException(404, str(ex)) from None
    if not 0 <= n < len(e["screenshots"]):
        raise HTTPException(404, "No such screenshot")
    try:
        return _picture(*plugin_screenshots.fetch(db, e["repo"], e["screenshots"][n]["image"]))
    except plugin_screenshots.ShotError as ex:
        raise HTTPException(404, str(ex)) from None


class PluginSource(BaseModel):
    url: str


@router.post("/plugins/sources", dependencies=[manage])
def add_plugin_source(body: PluginSource, db: Session = Depends(get_db)) -> dict:
    """Add a source: a GitHub repo (owner/name, its plugins.json) or a .json file's address."""
    try:
        plugin_sources.add(db, body.url)
    except plugin_sources.SourceError as e:
        raise HTTPException(400, str(e)) from None
    activity.log("plugin_source.added", _address(body.url))
    return plugin_sources.available(db)


def _address(url: str) -> str:
    """A source's address for the log, without a query string (it could carry a key)."""
    return url.strip().split("?", 1)[0].split("#", 1)[0]


@router.post("/plugins/sources/remove", dependencies=[manage])
def remove_plugin_source(body: PluginSource, db: Session = Depends(get_db)) -> dict:
    """Stop listing a source. Plugins installed from it stay."""
    try:
        plugin_sources.remove(db, body.url)
    except plugin_sources.SourceError as e:
        raise HTTPException(400, str(e)) from None
    activity.log("plugin_source.removed", _address(body.url))
    return plugin_sources.available(db)


@router.post("/plugins/available/install", dependencies=[manage])
def install_available_plugin(body: dict | None = None, db: Session = Depends(get_db)) -> dict:
    """Install a plugin a source lists ({source, id}), into the data folder's plugins/. A 409 lists
    its permissions; send them back as accept_permissions once the owner agrees."""
    body = body or {}
    source, plugin_id = body.get("source"), body.get("id")
    if not isinstance(source, str) or not isinstance(plugin_id, str):
        raise HTTPException(400, "Send the plugin's source and id")
    accepted = _accepted(body)
    r = _put_in_version(
        db,
        lambda: plugin_sources.install(db, source, plugin_id, accepted),
        "plugin.installed",
        plugin_id,
        {"source": _address(source), **({"permissions": accepted} if accepted else {})},
    )
    return {**r, "available": plugin_sources.available(db)}


@router.post("/plugins/{plugin_id}/uninstall", dependencies=[manage])
def uninstall_plugin(plugin_id: str, db: Session = Depends(get_db)) -> dict:
    """Delete a plugin the owner added (its file or folder in plugins/). Its settings and saved files stay."""
    p = plugins.plugins.get(plugin_id)
    if p is None:
        raise HTTPException(404, "Plugin not found")
    name, version = p.name, p.version
    # a page of its own another running plugin has too: that one's shows after a reload (Plugin API 66);
    # worked out while the plugin is still there
    reload = contested_pages([plugin_id]) if plugin_id not in plugins.disabled else False
    try:
        message = plugin_sources.uninstall(db, plugin_id)
    except SwitchRefused as e:
        raise HTTPException(409, str(e)) from None
    except plugin_updates.UpdateError as e:
        raise HTTPException(400, str(e)) from None
    activity.log("plugin.uninstalled", name, target=("plugin", plugin_id), details={"version": version})
    update_notices.sync_plugins(db)  # an update of a plugin that's gone isn't offered any more
    library_notices.plugins_running(db, {p.id for p in plugins.enabled()})  # nor is its failure news (#513)
    return {"message": message, "reload": reload, **list_plugins(db)}


@router.post("/plugins/reload", dependencies=[manage])
def reload_plugins(db: Session = Depends(get_db)) -> dict:
    plugins.load()
    plugins.load_switches(db)
    plugins.start(db)
    plugins.log_load_errors()
    return list_plugins(db)
