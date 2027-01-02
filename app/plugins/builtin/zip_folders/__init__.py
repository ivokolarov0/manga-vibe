"""Zip folders (built-in plugin): finds the books that are folders of loose images and makes each a .cbz, by hand on
its page (#/p/zip-folders, admins) or by itself. A library of loose pages has hundreds of thousands of files, which
makes scans, checks for changes and backups slow. Starts switched off: it replaces the owner's files.

How a folder is zipped and swapped safely, and where the .cbz goes, is in swap.py, the queue in core.py. Its API,
admins only, at /api/plugins/zip-folders/api/:
- GET folders?library=&q=&page=: the folders that can be zipped, by series, PAGE_SERIES series at a time
- GET status: how far it is
- POST zip {"books": [ids]} or {"all": "<all of GET folders>", "library", "q"}: everything that list had, refused (409)
  when it isn't the same any more
- POST stop: also switches "by itself" off; PUT auto {"on": bool}: zip new folders by itself
"""

import hashlib
from collections.abc import Iterable
from itertools import groupby
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Session

from app.plugins import Context, Page, Plugin
from app.plugins.sdk import (
    N_,
    Book,
    Route,
    Series,
    Shelf,
    display_title,
    poster_version,
    t,
    title_lang,
    tn,
    visible_series,
)
from app.plugins.web import plugin_ctx
from app.users import manage

from . import core, swap
from .swap import ID

HERE = Path(__file__).parent
PAGE_SERIES = 30
LOOK_EVERY = 600  # seconds between two looks for new folders; one is zipped when two looks find it the same
router = APIRouter(dependencies=[manage], route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _conditions(db: Session, request: Request, library: int | None, q: str) -> list[ColumnElement[bool]]:
    """What the page's filters show, of what the person may see (not a locked library's)."""
    found = list(visible_series(db, request))
    if library is not None:
        found.append(core.in_library(library))
    if q := q.strip():
        names = (Series.folder_name, Series.title_english, Series.title_romaji)
        found.append(or_(*(n.icontains(q, autoescape=True) for n in names)))
    return found


def _these(rows: Iterable[core.Row]) -> str:
    """Says which folders a list has, so "Zip all" zips the ones that were counted and no others."""
    return hashlib.sha256(",".join(str(i) for i in sorted(r.id for r in rows)).encode()).hexdigest()


def _status(ctx: Context) -> dict:
    s = core.state
    return {
        "running": core.running(),
        **{k: s[k] for k in ("current", "done", "files", "failed", "later", "stuck", "total")},
        "blocked": t(s["blocked"]) if s["blocked"] else "",
        "auto": bool(ctx.settings.get("auto")),
    }


@router.get("/status")
def status(ctx: Context = Depends(plugin_ctx)) -> dict:
    return _status(ctx)


@router.get("/folders")
def folders(
    request: Request, library: int | None = None, q: str = "", page: int = 1, ctx: Context = Depends(plugin_ctx)
) -> dict:
    db = ctx.db
    rows = core.zippable(db, *_conditions(db, request, library, q))
    groups = [(sid, list(books)) for sid, books in groupby(rows, key=lambda r: r.series_id)]
    pages = max(1, -(-len(groups) // PAGE_SERIES))
    page = min(max(page, 1), pages)
    shown = groups[(page - 1) * PAGE_SERIES : page * PAGE_SERIES]
    series = {s.id: s for s in db.query(Series).filter(Series.id.in_([sid for sid, _ in shown]))}
    why, queued, lang = core.failures(rows), core.waiting(), title_lang(db)
    shelves = db.query(Shelf).order_by(Shelf.id).all()

    def folder(r: core.Row, top: Path) -> dict:
        path, target = Path(r.path), Path(r.target)
        return {
            "id": r.id,
            "name": path.relative_to(top).as_posix(),
            "target": target.relative_to(top).as_posix(),
            "pages": r.pages,
            "size": r.size,
            "waiting": r.id in queued,
            "error": t(why[r.id]) if r.id in why else "",
        }

    return {
        "series": [
            {
                "id": sid,
                "title": display_title(series[sid], lang),
                "poster": f"/api/series/{sid}/poster?size=sm&v={poster_version(series[sid])}",
                # from the library folder on, so it's clear what happens to the series' own folder
                "folders": [folder(r, _top(series[sid])) for r in books],
            }
            for sid, books in shown
            if sid in series
        ],
        "page": page,
        "pages": pages,
        "folders": len(rows),
        "all": _these(rows),
        "filters": {"library": library, "q": q.strip()},  # what this list is of: the page's may have changed since
        "files": sum(r.pages for r in rows),
        "libraries": [{"id": s.id, "name": s.name} for s in shelves] if len(shelves) > 1 else [],
        "status": _status(ctx),
    }


def _top(series: Series) -> Path:
    """The library folder the series is in."""
    return Path(series.folder_path).parent


class ZipBody(BaseModel):
    books: list[int] = []
    all: str = ""  # everything in a list (its `all`), on every page, with the filters it was asked with
    library: int | None = None
    q: str = ""


@router.post("/zip")
def zip_folders(body: ZipBody, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    db = ctx.db
    if body.all:
        rows = core.zippable(db, *_conditions(db, request, body.library, body.q))
        if _these(rows) != body.all:
            raise HTTPException(409, t("The list changed meanwhile. Look at it again."))
        ids = [r.id for r in rows]
    else:
        can = {r.id for r in core.zippable(db, *visible_series(db, request))}
        ids = [i for i in body.books if i in can]
    if not ids:
        raise HTTPException(409, t("There's nothing to zip"))
    return {"queued": core.add(ctx, ids), "status": _status(ctx)}


@router.post("/stop")
def stop(ctx: Context = Depends(plugin_ctx)) -> dict:
    """Also switches "by itself" off: else it would go on with the same folders a few minutes later."""
    if ctx.settings.get("auto"):
        ctx.save_settings({**ctx.settings, "auto": False})
        ctx.db.commit()
    core.stop()
    return _status(ctx)


class AutoBody(BaseModel):
    on: bool


@router.put("/auto")
def auto(body: AutoBody, ctx: Context = Depends(plugin_ctx)) -> dict:
    ctx.save_settings({**ctx.settings, "auto": body.on})
    ctx.db.commit()
    return {"auto": body.on}


class ZipFolders(Plugin):
    id = ID
    name = "Zip folders"
    category = ["library", "system"]
    version = "1.0"
    description = (
        "Finds folders of loose images and makes each one a .cbz file, so the library has far fewer files. "
        "By hand on its page, or by itself. It replaces your files. Built in."
    )
    permissions = [
        "Replaces folders of images in your manga folder with .cbz files, when you ask it to or by itself once "
        "you switch that on",
        "Connects to nothing",
    ]
    enabled_by_default = False
    per_library = True  # core.zippable() leaves out the libraries it's off for
    pages = [Page("zip-folders", N_("Zip folders"), icon="folder", category="library")]
    router = router
    html = {"page:zip-folders": _read("page.html")}
    js = _read("zip_folders.js")
    css = _read("zip_folders.css")

    def on_start(self, ctx: Context, /) -> None:
        core.load(ctx)
        ctx.every(LOOK_EVERY, core.look, first=60)

    def on_book_deleted(self, ctx: Context, book: Book, series: Series, /) -> None:
        swap.book_deleted(book)

    def on_series_deleted(self, ctx: Context, series: Series, /) -> None:
        for book in series.books:
            swap.book_deleted(book)

    def status(self, ctx: Context, /) -> str:
        s = core.state
        if core.running():
            return t("Zipping folder {n} of {total}", n=s["done"] + s["failed"] + s["later"] + 1, total=s["total"])
        n = core.totals["folders"]
        return tn("{n} folder zipped", "{n} folders zipped", n) if n else t("Nothing zipped yet")
