"""Libraries (built-in plugin): Manga, Comics... Each shows its own series, picked with the tabs on the
home screen; a folder's series show in its library, one series can be moved to another. Optional
password per library. Switch it off in Settings -> Plugins (not while a library has a password) to have
one list of everything, or replace it with a plugin of your own.

- core.py: libraries ("shelves" in the code), passwords, the unlock cookie and LockGuard
- look.py: the picture on a library's card on Home, its colour and its icon (#608)
- api.py: its API at /api/plugins/libraries/api/...
- libraries.js, *.html, libraries.css: the tabs (and the same in the Sidebar plugin's column,
  nav_libraries.html), the password dialog, Settings -> Libraries, the library pickers (series Edit,
  multi-select, Settings -> Library folders)

The data stays in the core's tables (models.Shelf, Series.shelf_id, Library.shelf_id), unused while the
plugin is off.
"""

from pathlib import Path

from fastapi import HTTPException, Request
from sqlalchemy import ColumnElement, func

from app import config
from app.plugins import Context, HomeSection, Plugin, Screenshot, manager, places_of
from app.plugins.sdk import N_, Library, Series, Shelf, t, tn

from . import api, core, look

HERE = Path(__file__).parent
_cleared = False  # CLEAR_LIBRARY_PASSWORD is applied once per start, not on every Reload plugins


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _shelf_param(request: Request) -> int | None:
    value = request.query_params.get("shelf", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


class Libraries(Plugin):
    id = "libraries"
    name = "Libraries"
    category = ["library", "system"]  # listed under Library; tagged System (passwords, who sees what)
    version = "1.0"
    description = (
        "Separate libraries (Manga, Comics...) with tabs on the home screen, a reading mode, "
        "metadata sources, plugins and an optional password each. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/home.webp",
            N_("Separate libraries (Manga, Comics...) on Home and in the sidebar"),
            [{"x": 0.62, "y": 30.62, "w": 17.11, "h": 21.38}, {"x": 20.47, "y": 57.16, "w": 77.5, "h": 35.59}],
        ),
        Screenshot(
            "shots/settings.webp",
            N_("Settings → Libraries: each one's folders, reading mode and an optional password"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 85.12}],
        ),
    ]
    permissions = [
        "Adds the library tabs, Settings → Libraries and the library pickers",
        "Can hide a library's series behind a password; connects to nothing",
    ]
    router = api.router_all
    middleware = core.LockGuard  # a locked library's series, books, pages and images are refused
    js = _read("libraries.js")
    css = _read("libraries.css")
    html = {
        "home-top": _read("tabs.html"),
        "nav-items": _read("nav_libraries.html"),  # with the Sidebar plugin
        "select-menu": _read("select_menu.html"),
        "library-end": _read("move_dialog.html"),
        "series-edit": _read("edit_field.html"),
        "settings": _read("settings.html"),
        "folder-row": _read("folder_row.html"),
        "attention-tabs": _read("attention_tabs.html"),
        "plugin-page": _read("plugin_page.html"),
        "account-row": _read("account_row.html"),  # with the accounts plugin
        "sheets": _read("unlock_dialog.html") + _read("picture_dialog.html"),
    }

    # --- what a request may see -------------------------------------------------------------------
    def series_filter(self, ctx: Context, request: Request, /) -> list[ColumnElement[bool]]:
        """Never a locked library's series; with shelf=<id>, only that library's (the home tabs).
        A locked one asked for is refused."""
        locked = core.locked_for(ctx.db, request)
        shelf = _shelf_param(request)
        if shelf in locked:
            text = N_("This library is locked")
            # which one, so the page asks for its password (not for one the account may not see: none helps)
            raise HTTPException(403, text if shelf in core.hidden_ids(ctx.db) else {"message": text, "shelf": shelf})
        conds = [core.visible(locked)] if locked else []
        if shelf:
            conds.append(core.shelf_column() == shelf)
        return conds

    def place_filter(self, ctx: Context, request: Request, place: str, /) -> list[ColumnElement[bool]]:
        """The libraries with a password that stay out of a place even while they're unlocked (#636). Out of
        "Home and All": of the library page they're only in their own part, shelf=<id>."""
        out = core.kept_out(ctx.db, "home" if place == "library" else place)
        if place == "library":
            out.discard(_shelf_param(request) or 0)
        return [core.visible(out)] if out else []

    list_params = ["shelf"]

    def list_param(self, ctx: Context, request: Request, key: str, value: str, /) -> str:
        """The library a row on Home is limited to: its name, "" while it's the only one (then the row is
        for all of them, also the ones added later)."""
        db = ctx.db
        hidden = core.hidden_ids(db)
        there = {s.id: s for s in db.query(Shelf) if s.id not in hidden}
        shelf = there.get(int(value)) if value.isdecimal() else None
        if shelf is None:
            raise ValueError(t("Its library is gone, or this account may not see it"))
        if shelf.id in core.locked_for(db, request):
            raise ValueError(t("{library} is locked", library=shelf.name))
        if "home" in core.hides(shelf):
            raise ValueError(t("{library} stays out of Home (Settings → Libraries)", library=shelf.name))
        return shelf.name if len(there) > 1 else ""

    def series_info(self, ctx: Context, series: Series, /) -> dict | None:
        """The library it shows in: its own (moved by hand) or its folder's."""
        db = ctx.db
        folder = db.get(Library, series.library_id)

        def shelf_of(shelf_id: int | None) -> dict | None:
            x = db.get(Shelf, shelf_id) if shelf_id is not None else None
            return {"id": x.id, "name": x.name} if x else None

        return {
            "shelf": shelf_of(core.shelf_id_of(db, series)),
            "shelf_override": series.shelf_id is not None,
            "folder_shelf": shelf_of(folder.shelf_id if folder else None),
        }

    # --- the Home page's Libraries row (#291) ----------------------------------------------------------
    # at the top of Home: a card for each library, even when there's just one
    home_sections = [HomeSection("libraries", N_("Libraries"), kind="tiles", shape="wide", order=10)]

    def home_section(self, ctx: Context, request: Request, key: str, limit: int, /) -> list:
        """A card per library this person sees (with accounts, the ones an admin shares with them), with
        its picture (look.py: a random cover, a different one each time, unless the owner picked one) and
        how many series it has; a locked one without either. Opening one shows it in the Library
        (libraries.js, "home-tile"). Every library, even when there's only one."""
        db = ctx.db
        locked, hidden = core.locked_for(db, request), core.hidden_ids(db)
        found = [s for s in db.query(Shelf).order_by(Shelf.id) if s.id not in hidden]
        n, seen = api.counts(db, locked), look.seen_by(db, request)
        out: list[dict] = []
        for s in found[:limit]:
            out.append(
                {
                    "id": s.id,
                    "title": s.name,
                    "href": f"#/library?shelf={s.id}",
                    "subtitle": t("Locked") if s.id in locked else tn("{n} series", "{n} series", n.get(s.id, 0)),
                    "image": "" if s.id in locked else look.picture_url(db, s, seen),
                    "icon": "lock" if s.id in locked else "books",
                }
            )
        return out

    def reading_mode(self, ctx: Context, series: Series, /) -> tuple[str, str] | None:
        """Its library's reading mode, for series without their own."""
        shelf_id = core.shelf_id_of(ctx.db, series)
        shelf = ctx.db.get(Shelf, shelf_id) if shelf_id is not None else None
        if shelf is not None and shelf.reader_mode:
            return shelf.reader_mode, t("the mode of {library}", library=shelf.name)
        return None

    def book_view(self, ctx: Context, series: Series, /) -> str | None:
        """How its library's series show their books; None: as each person's Settings → Display says."""
        shelf_id = core.shelf_id_of(ctx.db, series)
        shelf = ctx.db.get(Shelf, shelf_id) if shelf_id is not None else None
        return shelf.book_view if shelf is not None else None

    def metadata_sources(self, ctx: Context, series: Series, /) -> list[str] | None:
        """The sources picked for its library; None: all of them."""
        shelf_id = core.shelf_id_of(ctx.db, series)
        shelf = ctx.db.get(Shelf, shelf_id) if shelf_id is not None else None
        return shelf.metadata_sources if shelf is not None else None

    def metadata_order(self, ctx: Context, series: Series, /) -> list[str] | None:
        """Its library's own order of the sources (#650); None: the one in Settings → Metadata."""
        shelf_id = core.shelf_id_of(ctx.db, series)
        shelf = ctx.db.get(Shelf, shelf_id) if shelf_id is not None else None
        return shelf.metadata_order if shelf is not None else None

    # --- plugins that are off for a library (#649) ---------------------------------------------------
    per_library = False  # it's what the libraries are

    def plugins_off(self, ctx: Context, /) -> dict[str, ColumnElement[bool]]:
        """The series of the libraries each plugin was switched off for in Settings → Libraries, and for the
        installed ones also those of the libraries kept away from plugins (#636)."""
        # not one that shows reading stats: that has a switch of its own, and what's read is still to be saved
        every = list(manager.plugins.values())  # the switched-off ones too (manager.off_for)
        kept_away = [p.id for p in every if not manager.is_builtin(p.id) and "stats" not in places_of(p)]
        off: dict[str, list[int]] = {}
        for shelf in ctx.db.query(Shelf):
            more = kept_away if "plugins" in core.hides(shelf) else []
            for pid in {*(shelf.plugins_off or []), *more}:
                off.setdefault(pid, []).append(shelf.id)
        return {pid: core.shelf_column().in_(shelf_ids) for pid, shelf_ids in off.items()}

    def attention_part(self, ctx: Context, /) -> ColumnElement[int | None] | None:
        """Needs attention has a tab for each library (#634), once there's more than one."""
        return core.shelf_column() if ctx.db.query(Shelf).count() > 1 else None

    # --- folders and switching on/off ----------------------------------------------------------------
    def on_start(self, ctx: Context, /) -> None:
        """Every folder gets a library (also the ones added while the plugin was off)."""
        global _cleared
        if not _cleared:
            _cleared = True
            core.clear_from_env(ctx.db, config.CLEAR_LIBRARY_PASSWORD)
        core.ensure_folder_shelves(ctx.db)

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        """A removed account's libraries rule goes (a new account with its id would get it)."""
        core.set_access(ctx.db, user_id, None)

    def on_folders_changed(self, ctx: Context, /) -> None:
        core.ensure_folder_shelves(ctx.db)

    def on_folder_removed(self, ctx: Context, folder: Library, /) -> None:
        """The library the app made for this folder goes too, if the owner never set it up and it's
        empty now."""
        db = ctx.db
        shelf = db.get(Shelf, folder.shelf_id) if folder.shelf_id else None
        if (
            shelf
            and shelf.made_for_folder == folder.id
            and not shelf.password_hash
            and db.query(Shelf).count() > 1
            and not db.query(Library).filter(Library.shelf_id == shelf.id).first()
            and not db.query(Series).filter(Series.shelf_id == shelf.id).first()
        ):
            db.delete(shelf)
        core.invalidate()

    def can_switch_off(self, ctx: Context, /) -> str | None:
        """Not while a library has a password: with libraries off, its series would show to everyone."""
        names = [
            n
            for (n,) in ctx.db.query(Shelf.name)
            .filter(Shelf.password_hash.is_not(None))
            .order_by(func.lower(Shelf.name))
        ]
        if names:
            return (
                f"Remove the password of {', '.join(names)} first (Settings → Libraries): with "
                "Libraries off, every series shows to everyone."
            )
        return None
