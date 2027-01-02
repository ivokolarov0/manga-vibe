"""Library grid, series details, continue reading, plugin actions."""

import logging
import os
import traceback
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, insert, or_, update
from sqlalchemy.orm import Query, Session

from app.api import filters
from app.contracts import LibraryQuery
from app.i18n import t, tn
from app.api.common import (
    READING_STATUSES,
    Route,
    IMMUTABLE,
    book_dict,
    book_labeller,
    check_book_number,
    continue_target,
    continue_targets,
    derived_status,
    emit_reading_events,
    error_text,
    first_thumbnail,
    get_or_404,
    has_etag,
    poster_version,
    series_card,
    series_counts,
    status_of,
    title_lang,
    visible_books_query,
    series_lengths,
)
from app.api.common import load_states, my_progress, my_progress_join, retry_on_conflict
from app.api.cards import library_cards
from app.api.filters import visible_series
from app.api.setting_rules import BOOK_VIEWS
from app.api.system import personal_setting
from app import activity, bookcase, config, users, volume_lists
from app.users import manage
from app.db import get_db
from app.direction import MODES, reading_direction
from app.metadata import names, picks, service as metadata, worker as metadata_worker
from app.metadata.creators import ART_ROLES, creators
from app.metadata.http import ProviderError, SearchRefused
from app.models import Book, Library, Link, PluginField, Progress, Series, SeriesState, SeriesTag, Shelf, Tag
from app.plugins import Context, Plugin, action_result, implements, manager as plugins
from app.plugins.query import ListQuery, schema_params
from app.scanner.walker import OrderChanged, apply_order, is_file_series, older_revisions, place_books, unplace_books
from app.times import now

router = APIRouter(prefix="/api", route_class=Route)
log = logging.getLogger("mangavibe.plugins")

# 1x1 transparent PNG for series without any readable page
BLANK_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


JOB = "library-query"


def _ask_query_plugin[T](db: Session, what: str, run: Callable[[LibraryQuery, Context], T]) -> T | None:
    """run(plugin, ctx) with the plugin doing the library-query job (#204). One of the owner's own that
    fails (not an HTTPException: that's its answer) is logged and the built-in one is asked instead,
    so a broken replacement never leaves the library empty. None when no plugin does it."""
    found = plugins.doing(JOB)
    for i, p in enumerate(found):
        try:
            if not isinstance(p, LibraryQuery):
                raise TypeError("it does the library-query job without query_schema, filter_query and sort_order")
            return run(p, Context(p, db))
        except HTTPException:
            raise
        except Exception:
            if i == len(found) - 1:
                raise
            log.error(
                "Plugin %s failed in %s, using %s instead:\n%s", p.id, what, found[i + 1].id, traceback.format_exc()
            )
    return None


@router.get("/library/schema")
def library_schema(db: Session = Depends(get_db)) -> dict:
    """What the library can be filtered and sorted by: the library-query plugin's query_schema(), and
    `params`, every query parameter its filters read (what saved searches keep, with sort and order).
    The page's filter, sort and letter sheets, its chips and saved searches are built from it."""
    schema = _ask_query_plugin(db, "query_schema", lambda p, ctx: (ctx.plugin.id, p.query_schema(ctx)))
    if schema is None:
        return {"plugin": None, "filters": [], "sorts": [], "default_sort": "", "params": []}
    pid, found = schema
    return {
        "plugin": pid,
        "filters": found.get("filters") or [],
        "sorts": found.get("sorts") or [],
        "default_sort": found.get("default_sort") or "",
        "params": schema_params(found),
    }


def library_query(
    db: Session,
    request: Request,
    *only: ColumnElement[bool],
    shared: dict[str, Any] | None = None,
    place: str = "library",
) -> tuple[Query[Series], str]:
    """The series the library lists for this request's query parameters (filters, sort, and what plugins add,
    e.g. shelf=3), in order, and the title language it's in. The library page (GET /api/series) and people's own
    rows on Home (app/api/home_rows.py) both ask this, so a row and its "See all" show the same. `only`: more
    conditions of the caller's. `shared`: ListQuery.shared, the same dict for several queries of one request.
    `place`: where it shows, "home" for those rows (visible_series)."""
    # what may be seen at all: the core's, never the filter plugin's (e.g. a locked library)
    core = [Series.missing_since.is_(None), *visible_series(db, request, place), *only]
    base = db.query(Series).filter(*core)
    lq = ListQuery(db, base, title_lang(db), shared)

    def run(plugin: LibraryQuery, ctx: Context) -> list:
        lq.query, lq._reading = base, None  # from the start again if the one before failed
        plugin.filter_query(ctx, lq, request.query_params)
        return list(plugin.sort_order(ctx, lq, request.query_params) or [])

    order = _ask_query_plugin(db, "filter_query", run) or []
    # the core's conditions again, in case the plugin built a new query; the last sorts keep the order
    # stable for paging
    return lq.result().filter(*core).order_by(*order, lq.title, Series.id), lq.lang


@router.get("/series")
def list_series(
    request: Request,
    cursor: int = 0,
    limit: int = 60,
    library: int | None = None,
    ids_only: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    """Library grid. What it can be filtered and sorted by is the library-query plugin's (#204; the
    built-in one: q, genre, exclude, read, pub, match, format, have, fav, letter, chapters_min/max,
    volumes_min/max, length_unknown, year_min/max, score_min, sort, order, seed; GET /api/library/schema).
    Plugins narrow it further (filters.visible_series), e.g. the libraries plugin's shelf=<id>.
    library=<id>: one library folder.
    ids_only=true: just {"ids": [...]} of every match, in order (multi-select's "Select all")."""
    limit = max(1, min(limit, 200))
    query, lang = library_query(db, request, *([Series.library_id == library] if library else []))
    if ids_only:
        return {"ids": [sid for (sid,) in query.with_entities(Series.id)]}
    # Only ids are sorted (sorting whole rows, descriptions and all, was most of the time), and the
    # number of matches comes with them: a window count, worked out before LIMIT.
    rows = query.with_entities(Series.id, func.count().over()).offset(cursor).limit(limit).all()
    ids = [sid for sid, _ in rows]
    # none on the first page: none at all, no need to search again
    total = rows[0][1] if rows else query.count() if cursor else 0
    found = {s.id: s for s in db.query(Series).filter(Series.id.in_(ids))} if ids else {}
    items = library_cards(db, [found[sid] for sid in ids], lang)
    nxt = cursor + len(rows)
    return {"items": items, "next_cursor": nxt if nxt < total else None, "total": total}


@router.get("/tags")
def list_tags(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    """Genres and tags with the number of series using them (for the filter panel), of the series the
    request may see (e.g. one library)."""
    rows = (
        db.query(Tag.name, Tag.kind, func.count(SeriesTag.series_id))
        .join(SeriesTag, SeriesTag.tag_id == Tag.id)
        .join(Series, Series.id == SeriesTag.series_id)
        .filter(Series.missing_since.is_(None), *visible_series(db, request, "library"))
        .group_by(Tag.id)
        .order_by(Tag.name)
        .all()
    )
    return [{"name": n, "kind": k, "count": c} for n, k, c in rows]


@router.get("/authors")
def list_authors(request: Request, art: bool = False, db: Session = Depends(get_db)) -> list[dict]:
    """Author names with the number of series by them (the filter panel's Author group), of the series
    the request may see. Only the creators (story, art), as on the series page: not translators and
    other staff. A name listed twice on a series (Author and Artist) counts it once.
    art=true: only who drew them (artist: in the search box)."""
    counts: Counter[str] = Counter()
    shown = visible_series(db, request, "library")
    for (people,) in db.query(Series.authors).filter(Series.missing_since.is_(None), *shown):
        counts.update(p["name"] for p in creators(people) if not art or any(r.lower() in ART_ROLES for r in p["roles"]))
    return [{"name": n, "count": counts[n]} for n in sorted(counts)]


def host_path(lib: Library | None, folder: str) -> str | None:
    """A series folder as seen outside Docker: the library's host_path plus the part of the folder
    under the library's root, with the host path's own separator (\\ for a Windows or SMB path).
    None when the library has no host_path or the folder isn't under its root."""
    if not lib or not lib.host_path:
        return None
    root, path = lib.root_path.replace("\\", "/").rstrip("/"), folder.replace("\\", "/")
    if path != root and not path.startswith(root + "/"):
        return None
    rest = [p for p in path[len(root) :].split("/") if p]
    sep = "\\" if "\\" in lib.host_path else "/"
    return sep.join([lib.host_path.rstrip("/\\"), *rest])


@router.get("/series/{series_id}")
def get_series(series_id: int, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    counts = series_counts(db, [s.id])[s.id]
    lang = title_lang(db)
    book, page = continue_target(db, s.id)
    tags = (
        db.query(Tag, SeriesTag)
        .join(SeriesTag, SeriesTag.tag_id == Tag.id)
        .filter(SeriesTag.series_id == s.id)
        .order_by(SeriesTag.rank.desc().nulls_last())
        .all()
    )
    off = plugins.off_for(db, [s.id]).get(s.id, set())  # the ones off for its library (#649)
    here = [p for p in plugins.enabled() if p.id not in off]
    choices = _series_choices(db, s, here)
    shown = {(c["plugin"], c["key"]) for c in choices}  # a dropdown replaces the field with its key
    fields = [
        f
        for f in db.query(PluginField).filter_by(series_id=s.id)
        if (f.plugin, f.key) not in shown and f.plugin not in off
    ]
    folder = db.get(Library, s.library_id)
    paths = users.current().can_manage  # where the files are is the admins' to know
    mode, source, why = reading_direction(db, s)
    default_view, view_from = book_view_default(db, s)
    working = _action_progress(db, s, here)

    return {
        **series_card(s, counts, lang),
        "length": series_lengths(db, [s])[s.id],  # what is here, whatever its match says
        "folder_name": s.folder_name,
        "search_name": names.search_name(db, s.folder_name)[0],  # what the metadata sources are asked for
        "folder_path": s.folder_path if paths else None,
        "host_path": host_path(folder, s.folder_path) if paths else None,
        "is_file": is_file_series(db, s),  # folder_path is its one book file, not a folder (#628)
        # what plugins add, e.g. the library it shows in: {"libraries": {"shelf": {...}, ...}}
        "plugin_data": _series_info(db, s, here),
        "plugins_off": sorted(off),  # for what a plugin's script draws (MangaVibe.worksOn)
        "titles": {"english": s.title_english, "romaji": s.title_romaji, "native": s.title_native},
        "synonyms": s.synonyms or [],
        "description": s.description,
        "start_year": s.start_year,
        "format": s.format,
        "chapters_total": s.chapters_total,
        "volumes_total": s.volumes_total,
        "collection": filters.collections(db, [s])[s.id],
        "editions": s.editions or [],
        "edition_volumes": s.edition_volumes,
        "average_score": s.average_score,
        "authors": s.authors or [],
        # the writers and artists among them, each once (the page shows these; the editor all of them)
        "creators": creators(s.authors),
        "match_status": s.match_status,
        "match_confidence": s.match_confidence,
        "metadata_source": s.metadata_source,
        # the other sources whose tags, links and missing fields it has too: [{"provider", "id"}]
        "other_sources": metadata.other_sources(db, s),
        # the ids of the sources it's searched in, in order (its library may have its own); [] when in none
        "metadata_sources": [p.id for p in metadata.ordered_providers(db, s)],
        "match_candidates": s.match_candidates or [],
        "ids": s.ids,  # its id on other sites: {"anilist": "30013", "mangabaka": "123", ...}
        # what only one site has: all of it ({source: {key: value}}), and the ones its provider labels, to show
        "meta": s.meta,
        "extra": _extra(s, here),
        "publication_status": s.publication_status,
        "country_of_origin": s.country_of_origin,
        # its content rating (#404): the one that counts (None: unrated), the metadata's and the owner's own
        "content_rating": s.content_rating_manual or s.content_rating,
        "content_rating_auto": s.content_rating,
        "content_rating_manual": s.content_rating_manual,
        "banner_url": s.banner_url,
        "has_duplicates": s.has_duplicates,
        "reader_mode": s.reader_mode,
        "manual_reading_status": s.reading_status,
        # how the page shows the books for this person: picked for this series (None: not), else a plugin's (its
        # library's), else their setting; book_view_from: which of these two the default is, "plugin" or "setting"
        "book_view": s.book_view if s.book_view in BOOK_VIEWS else None,
        "book_view_default": default_view,
        "book_view_from": view_from,
        # the reading mode the reader uses, what decided it (series, plugin or default) and in words
        "direction": {"mode": mode, "source": source, "why": why},
        "tags": [{"name": t.name, "kind": t.kind, "spoiler": st.is_spoiler} for t, st in tags],
        "links": [
            {"id": link.id, "site": link.site, "url": link.url} for link in db.query(Link).filter_by(series_id=s.id)
        ],
        "locked_fields": s.locked_fields or [],
        "poster_source": s.poster_source,
        "plugin_fields": [{"plugin": f.plugin, "key": f.key, "label": t(f.label), "value": f.value} for f in fields],
        "actions": [
            {
                "plugin": p.id,
                "key": a.key,
                "label": t(a.label),
                "confirm": t(a.confirm) if a.confirm else a.confirm,
                "progress": working.get((p.id, a.key), ""),  # what it says while it works on the series
            }
            for p in here
            for a in p.actions
        ],
        "choices": choices,
        "continue": {
            "book_id": book.id,
            "page": page,
            "label": book_dict(book)["label"],
            "page_count": book.page_count,
            "started": bool(counts[1] or counts[2]),
        }
        if book
        else None,
    }


class SeriesPatch(BaseModel):
    reading_status: str | None = None
    reader_mode: str | None = None
    favorite: bool | None = None
    clear_reading_status: bool = False
    book_view: str | None = None  # grid | list | shelf | pages, or "default" (its library's, else the setting)


READER_MODES = set(MODES)


def book_view_default(db: Session, series: Series) -> tuple[str, str]:
    """(view, where it's from) for a person who picked none for the series: a plugin's (its library's), else
    their setting."""
    if own := plugins.book_view(db, series):
        return own, "plugin"
    v = personal_setting(db, "series_book_view")
    return (v if v in BOOK_VIEWS else "grid"), "setting"


@router.patch("/series/{series_id}")
@retry_on_conflict
def patch_series(series_id: int, body: SeriesPatch, db: Session = Depends(get_db)) -> dict:
    """The current user's reading status, favorite and books view; the series' reading mode (for everyone:
    admins)."""
    s = get_or_404(db, Series, series_id)
    if body.reader_mode is not None and not users.current().can_manage:
        raise HTTPException(403, "Only an admin can change the series' reading mode")
    old_status, was_mode = status_of(db, s), s.reader_mode
    if body.reading_status is not None:
        if body.reading_status not in READING_STATUSES:
            raise HTTPException(400, "Unknown reading status")
        s.reading_status = body.reading_status
    if body.clear_reading_status:
        s.reading_status = None
    if body.reader_mode == "default":
        s.reader_mode = None  # work it out again (app/direction.py)
    elif body.reader_mode is not None:
        if body.reader_mode not in READER_MODES:
            raise HTTPException(400, "Unknown reader mode")
        s.reader_mode = body.reader_mode
    if body.favorite is not None:
        s.favorite = body.favorite
    if body.book_view is not None:
        if body.book_view != "default" and body.book_view not in BOOK_VIEWS:
            raise HTTPException(400, "Unknown books view")
        s.book_view = None if body.book_view == "default" else body.book_view
    db.commit()
    emit_reading_events(db, s, old_status)
    if body.reader_mode is not None and s.reader_mode != was_mode:  # the series' own, for everyone
        activity.log(
            "metadata.changed",
            s.folder_name,
            target=("series", s.id),
            details={"fields": ["reader_mode"], "old": was_mode, "new": s.reader_mode},
        )
    return {"ok": True}


@router.get("/series/{series_id}/books")
def series_books(series_id: int, all: bool = False, db: Session = Depends(get_db)) -> list[dict]:
    get_or_404(db, Series, series_id)
    q = db.query(Book).filter(Book.series_id == series_id, Book.missing_since.is_(None))
    if not all:
        q = q.filter(Book.hidden.is_(False))
    books = q.order_by(Book.sort_index, Book.id).all()
    prog = {p.book_id: p for p in db.query(Progress).filter(Progress.book_id.in_([b.id for b in books]), my_progress())}
    badges = _book_badges(db, books, plugins.enabled_for(db, series_id))
    label_of = book_labeller()
    out = [{**book_dict(b, prog.get(b.id), label_of), "badges": badges.get(b.id, [])} for b in books]
    if all:  # the Files tab: which ones a newer revision replaces (they can be hidden by the owner too)
        older = older_revisions(books)
        for d in out:
            d["older_revision"] = d["id"] in older
    return out


class BooksPatch(BaseModel):
    """The same change to several files of one series (the Files tab's selection, issue #340). Missing
    fields are left alone. volume / extra null: back to what the file name says. reset: every number of
    those files back to the file name's, and shown again (like PATCH /api/books/<id> with reset)."""

    ids: list[int]
    volume: float | None = None
    extra: bool | None = None
    hidden: bool | None = None
    reset: bool = False


@router.patch("/series/{series_id}/books", dependencies=[manage])
def patch_series_books(series_id: int, body: BooksPatch, db: Session = Depends(get_db)) -> dict:
    """Set the volume of several files at once, mark them extra or hidden, or reset their numbers. One
    request and one activity entry for all of them; the series is re-sorted once. Chapter numbers stay
    per file (PATCH /api/books/<id>). As there, a value the file name already says isn't kept as the
    owner's own: it would stop following the file name."""
    s = get_or_404(db, Series, series_id)
    ids = list(dict.fromkeys(body.ids))
    if not ids:
        raise HTTPException(400, "Pick at least one file")
    books = db.query(Book).filter(Book.series_id == series_id, Book.missing_since.is_(None), Book.id.in_(ids)).all()
    if len(books) != len(ids):
        raise HTTPException(404, "Some of these files aren't in this series")
    fields = body.model_fields_set - {"ids"}
    if body.reset and fields - {"reset"}:
        raise HTTPException(400, "Reset can't be combined with other changes")
    check_book_number("volume", body.volume)
    if not body.reset and not fields - {"reset"}:
        raise HTTPException(400, "Nothing to change")
    for b in books:
        if body.reset:
            b.override_volume = b.override_chapter = b.override_chapter_end = b.override_extra = None
            b.hidden_by_owner = False
            continue
        if "volume" in fields:
            b.override_volume = None if body.volume == b.volume else body.volume
        if "extra" in fields:
            b.override_extra = None if body.extra is None or body.extra == b.extra else body.extra
        if "hidden" in fields:
            b.hidden_by_owner = bool(body.hidden)
    apply_order(s)  # re-sort the series with the new numbers, once
    db.commit()
    change = (
        {"reset": True} if body.reset else {k: getattr(body, k) for k in ("volume", "extra", "hidden") if k in fields}
    )
    activity.log("books.changed", s.folder_name, target=("series", s.id), details={"count": len(books), **change})
    return {"done": len(books)}


class BooksPick(BaseModel):
    ids: list[int] = Field(min_length=1)


BOOKS_GONE = "Some of these files aren't in this series"


@router.post("/series/{series_id}/books/delete-info", dependencies=[manage])
def delete_books_info(series_id: int, body: BooksPick, db: Session = Depends(get_db)) -> dict:
    """For the confirmation (#694): each file with its size, and whether they can be deleted. A POST, as the ids of a
    long series don't fit in an address."""
    from app.scanner import deleting

    get_or_404(db, Series, series_id)
    try:
        return deleting.books_info(db, series_id, body.ids)
    except KeyError:
        raise HTTPException(404, BOOKS_GONE) from None


@router.post("/series/{series_id}/books/delete", dependencies=[manage])
def delete_books(series_id: int, body: BooksPick, db: Session = Depends(get_db)) -> dict:
    """Delete these files of the series from the drive, then from the library (#694). The series stays, so they can't
    be all it has. An error when one couldn't be deleted; the others are then gone all the same."""
    get_or_404(db, Series, series_id)
    db.close()  # the delete uses its own session, and may wait for a scan first
    from app.scanner import deleting, walker

    try:
        result = deleting.delete_books(series_id, body.ids)
    except deleting.CannotDelete as e:
        raise HTTPException(400, str(e)) from None
    except walker.Busy as e:
        raise HTTPException(409, str(e)) from None
    except KeyError:  # deleted while this waited
        raise HTTPException(404, BOOKS_GONE) from None
    if result["left"]:
        raise HTTPException(
            500,
            tn(
                "{n} file could not be deleted ({error}). It stays in the library.",
                "{n} files could not be deleted ({error}). They stay in the library.",
                result["left"],
                error=result["error"],
            ),
        )
    return {"deleted": len(result["deleted"])}


class Reorder(BaseModel):
    """The series' books in their new order (every file but older revisions, which have no place), and the
    ones that were moved. Without `moved` it's worked out: the fewest that explain the new order."""

    ids: list[int]
    moved: list[int] = []


@router.post("/series/{series_id}/reorder", dependencies=[manage])
def reorder_books(series_id: int, body: Reorder, db: Session = Depends(get_db)) -> dict:
    """Put the books in an order of the owner's own (#530), which wins over the file names' and the numbers
    set by hand. Only the moved books are kept as placed by hand; the others follow the parsed order."""
    s = get_or_404(db, Series, series_id)
    try:
        count = place_books(s, body.ids, body.moved)
    except OrderChanged:
        raise HTTPException(409, "The files of this series have changed. Reload the page and try again.") from None
    db.commit()
    if count:
        activity.log("books.reordered", s.folder_name, target=("series", s.id), details={"count": count})
    return {"moved": count}


@router.delete("/series/{series_id}/reorder", dependencies=[manage])
def reset_order(series_id: int, book_id: int | None = None, db: Session = Depends(get_db)) -> dict:
    """Books placed by hand go back to their parsed place: one (`book_id`) or all of the series."""
    s = get_or_404(db, Series, series_id)
    book = None
    if book_id is not None:
        book = get_or_404(db, Book, book_id)
        if book.series_id != s.id:
            raise HTTPException(404, "Book not in this series")
    count = unplace_books(s, book)
    db.commit()
    if count:
        details = {"count": count, "reset": True}
        activity.log("books.reordered", s.folder_name, target=("series", s.id), details=details)
    return {"reset": count}


@router.get("/series/{series_id}/bookcase")
def series_bookcase(series_id: int, db: Session = Depends(get_db)) -> dict:
    """The books as a shelf holds them, one spine per volume (app/bookcase.py, issue #337): items with
    book ids, in reading order; join them with GET /series/<id>/books for titles and progress."""
    s = get_or_404(db, Series, series_id)
    books = visible_books_query(db, series_id).all()
    case = bookcase.bookcase(s, books)
    # chapter files no volume holds by the files' own numbers: which volume each is in (the owner's
    # split, MangaDex's list, a guess); MangaDex is asked in the background, the page asks again while
    # it's `pending`. Nothing loose: no list, and nothing asked
    loose = next((i["books"] for i in case["items"] if i["kind"] == "loose"), [])
    pending = volume_lists.maybe_fetch(s, bool(loose))
    vmap = volume_lists.volume_map(s, loose) if loose else None
    if vmap:
        case = bookcase.bookcase(s, books, vmap)
    return bookcase.as_json(case, s, poster_version(s), vmap, pending)


class BookcasePatch(BaseModel):
    spine_from: Literal["volume", "series"] | None = None
    cover_from: Literal["volume", "series"] | None = None  # the books' fronts (#351)
    # the owner's own volumes: [[first chapter, last chapter], ...] in volume order; null: none
    volume_split: list[list[float]] | None = None


@router.patch("/series/{series_id}/bookcase", dependencies=[manage])
def patch_bookcase(series_id: int, body: BookcasePatch, db: Session = Depends(get_db)) -> dict:
    """The series' spines show each volume's cover or the series' poster (#337, step 3), so do its
    books' fronts (`cover_from`, #351), and the owner's own split of chapters into volumes (step 4),
    each only when sent."""
    s = get_or_404(db, Series, series_id)
    sent = body.model_fields_set
    if "spine_from" in sent and body.spine_from:
        s.spine_from = None if body.spine_from == "volume" else body.spine_from
    if "cover_from" in sent and body.cover_from:
        s.cover_from = None if body.cover_from == "volume" else body.cover_from
    if "volume_split" in sent:
        try:
            s.volume_split = volume_lists.check_split(body.volume_split) if body.volume_split else None
        except volume_lists.SplitError as e:
            raise HTTPException(400, t(e.text, **e.values)) from None
    db.commit()
    return {"ok": True}


@router.get("/series/{series_id}/badges")
def series_badges(series_id: int, all: bool = False, db: Session = Depends(get_db)) -> dict:
    """Only the plugins' labels on the books and what their buttons say while they work (`actions`), so the
    series page can keep them live (e.g. a translation going "Translated 12/40", "13/40", …) without
    reloading the whole list. `live` is False when no plugin has either, so there's nothing to keep asking for."""
    series = get_or_404(db, Series, series_id)
    q = db.query(Book).filter(Book.series_id == series_id, Book.missing_since.is_(None))
    if not all:
        q = q.filter(Book.hidden.is_(False))
    here = plugins.enabled_for(db, series_id)
    labels = any(implements(p, "book_badges") for p in here)
    badges = _book_badges(db, q.all(), here) if labels else {}
    return {
        "live": labels or any(p.actions and implements(p, "action_progress") for p in here),
        "badges": {str(k): v for k, v in badges.items()},
        "actions": [
            {"plugin": plugin, "key": key, "progress": text}
            for (plugin, key), text in _action_progress(db, series, here).items()
        ],
    }


# `here` in these: the plugins that are on for the series (plugins.enabled_for())


def _action_progress(db: Session, series: Series, here: list[Plugin]) -> dict[tuple[str, str], str]:
    """{(plugin id, action key): text} for the plugins' buttons that are working on the series or waiting to
    (action_progress(), Plugin API 110). A broken one shows its buttons as usual."""
    out: dict[tuple[str, str], str] = {}
    for p in here:
        if not p.actions or not implements(p, "action_progress"):
            continue
        try:
            found = p.action_progress(Context(p, db), series) or {}
            out |= {(p.id, a.key): str(found[a.key]) for a in p.actions if found.get(a.key)}
        except Exception:
            log.exception("Plugin %s failed in action_progress", p.id)
    return out


def _book_badges(db: Session, books: list[Book], here: list[Plugin]) -> dict[int, list[dict]]:
    """{book_id: [{"plugin", "text"}]} from the plugins' book_badges(). A broken one shows no badges."""
    out: dict[int, list[dict]] = {}
    for p in here:
        if not implements(p, "book_badges"):
            continue
        try:
            labels = p.book_badges(Context(p, db), books) or {}
        except Exception:
            log.exception("Plugin %s failed in book_badges", p.id)
            continue
        for book_id, text in labels.items():
            if text:
                out.setdefault(book_id, []).append({"plugin": p.id, "name": p.name, "text": str(text)})
    return out


@router.get("/series/{series_id}/poster")
def series_poster(
    series_id: int, request: Request, size: str = "", v: str = "", db: Session = Depends(get_db, scope="function")
) -> Response:
    """The series' poster (size=sm: the small one), else its first book's thumbnail, else an empty picture. Under
    its version now (v, poster_version) the poster is kept for a year: another poster has another address. The
    others may change under the same address, so they're asked for again after a day."""
    # the session closes when this returns, not after the file is sent: a page of posters to a
    # slow phone held a database connection each and ran the pool dry
    s = get_or_404(db, Series, series_id)
    cache = IMMUTABLE if v == str(poster_version(s)) else "private, max-age=86400"
    path = s.poster_path
    if path and size == "sm":
        small = config.COVERS_DIR / f"{s.id}_sm.webp"
        path = str(small) if small.exists() else path
    if not path or not Path(path).is_file():
        path, cache = first_thumbnail(db, s.id), "private, max-age=86400"
    try:
        stat = os.stat(path or "")
    except OSError:  # no book, or a lost file: the next scan makes it again
        return Response(BLANK_PNG, media_type="image/png")
    answer = FileResponse(path or "", headers={"Cache-Control": cache}, stat_result=stat)
    etag = answer.headers["etag"]
    if has_etag(request, etag):
        return Response(status_code=304, headers={"Cache-Control": cache, "ETag": etag})
    return answer


def _set_read(db: Session, series_id: int, completed: bool, up_to_book: int | None = None) -> dict:
    series = get_or_404(db, Series, series_id)
    old_status = status_of(db, series)
    count, newly_read = _apply_read(db, [series_id], completed, up_to_book)
    db.commit()
    emit_reading_events(db, series, old_status, completed=newly_read.get(series_id, []))
    return {"ok": True, "count": count}


def _apply_read(
    db: Session, series_ids: list[int], completed: bool, up_to_book: int | None = None
) -> tuple[int, dict[int, list[int]]]:
    """Mark the visible books of these series read (or unread), all or, of one series, those before
    up_to_book. Doesn't commit. Returns (how many books, {series id: ids of the ones that weren't read
    before}, in reading order). Reads and writes the books of many series together: one by one, 300 series
    took 12,000 queries (#547)."""
    uid = users.current_id()
    count, newly_read = 0, {}
    for at in range(0, len(series_ids), 500):
        books = (
            db.query(Book.id, Book.series_id, Book.page_count, Progress.id, Progress.completed)
            .outerjoin(Progress, my_progress_join())
            .filter(Book.series_id.in_(series_ids[at : at + 500]), Book.missing_since.is_(None), Book.hidden.is_(False))
            .order_by(Book.series_id, Book.sort_index, Book.id)
            .all()
        )
        if up_to_book is not None:
            idx = next((i for i, b in enumerate(books) if b[0] == up_to_book), None)
            if idx is None:
                raise HTTPException(404, "Book not in this series")
            books = books[:idx]
        count += len(books)
        if not completed:
            mine = [progress_id for _, _, _, progress_id, _ in books if progress_id is not None]
            for i in range(0, len(mine), 1000):
                db.query(Progress).filter(Progress.id.in_(mine[i : i + 1000])).delete(synchronize_session=False)
            continue
        new: list[dict] = []
        changed: list[dict] = []
        for book_id, sid, pages, progress_id, was_completed in books:
            if not was_completed:
                newly_read.setdefault(sid, []).append(book_id)
            # device: nobody's reader, so an open one doesn't take it for its own place (#430)
            row = {"completed": True, "page": max((pages or 0) - 1, 0), "updated_at": now(), "device": None}
            if progress_id is None:
                new.append({**row, "book_id": book_id, "user_id": uid})
            else:
                changed.append({**row, "id": progress_id})
        if new:
            db.execute(insert(Progress), new)
        if changed:
            db.execute(update(Progress), changed)
    return count, newly_read


@router.post("/series/{series_id}/mark-read")
@retry_on_conflict
def mark_read(series_id: int, before_book: int | None = None, db: Session = Depends(get_db)) -> dict:
    """Mark all books read, or only those before `before_book` ("mark previous as read")."""
    return _set_read(db, series_id, True, before_book)


@router.post("/series/{series_id}/mark-unread")
@retry_on_conflict
def mark_unread(series_id: int, db: Session = Depends(get_db)) -> dict:
    """Clear all progress; the series also drops out of Continue reading."""
    s = get_or_404(db, Series, series_id)
    s.last_read_at = None
    return _set_read(db, series_id, False)


def _statuses(db: Session, series: list[Series]) -> dict[int, str]:
    """status_of() for many series, by id."""
    counts = series_counts(db, [s.id for s in series])
    return {s.id: derived_status(s, counts[s.id]) for s in series}


class BulkBody(BaseModel):
    ids: list[int]
    action: str


BULK_ACTIONS = ("read", "unread", "favorite", "unfavorite", "refresh")


@router.post("/series/bulk")
@retry_on_conflict
def bulk(body: BulkBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """One action for many series (the library's multi-select). Deleting goes one series at a time
    through DELETE /api/series/{id}, so the page can show progress and stop on a read-only folder.
    refresh queues the series that have a metadata source for the background worker.
    Series the request may not see (e.g. in a locked library) are skipped."""
    if body.action not in BULK_ACTIONS:
        raise HTTPException(400, "Unknown action")
    if body.action == "refresh" and not users.current().can_manage:
        raise HTTPException(403, "Only an admin can refresh metadata")
    ids = list(dict.fromkeys(body.ids))[:10000]
    visible = visible_series(db, request)
    found = {s.id: s for s in db.query(Series).filter(Series.id.in_(ids), *visible)} if ids else {}
    load_states(db, list(found.values()))  # the user's statuses and favorites in one go, not one each
    done = 0
    reading = [s for sid in ids if (s := found.get(sid))] if body.action in ("read", "unread") else []
    old_status = _statuses(db, reading)
    newly_read: dict[int, list[int]] = {}
    if reading:
        _, newly_read = _apply_read(db, [s.id for s in reading], body.action == "read")
    for sid in ids:
        s = found.get(sid)
        if s is None:
            continue
        if body.action == "read":
            pass  # done above, all at once
        elif body.action == "unread":
            s.last_read_at = None
        elif body.action in ("favorite", "unfavorite"):
            s.favorite = body.action == "favorite"
        elif s.metadata_source:
            metadata_worker.enqueue("refresh", sid)
        else:
            continue
        done += 1
    db.commit()  # once for the whole batch: committing per series made big selections slow
    new_status = _statuses(db, reading)
    for s in reading:
        emit_reading_events(db, s, old_status[s.id], completed=newly_read.get(s.id, []), new_status=new_status[s.id])
    if body.action == "refresh" and done:  # reading and favorites are each person's own: not logged
        activity.log("metadata.refetched", "", details={"count": done})
    return {"done": done, "skipped": len(ids) - done}


@router.get("/continue-reading")
def continue_reading(request: Request, limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    """Series the current user is reading, the last read first, of the series the request may see (e.g.
    one library)."""
    return continue_cards(db, request, limit)


def continue_cards(db: Session, request: Request, limit: int) -> list[dict]:
    """Continue reading's cards (also the Home page's row, app/api/home.py), each with the book and page
    to go on with. A series the user marked Dropped is left out; its progress is kept, so it comes back
    when the status is changed."""
    # from the user's own rows (index user_id, last_read_at), not a look at every series
    rows = (
        db.query(Series)
        .join(SeriesState, and_(SeriesState.series_id == Series.id, SeriesState.user_id == users.current_id()))
        .filter(
            SeriesState.last_read_at.is_not(None),
            Series.missing_since.is_(None),
            or_(SeriesState.reading_status.is_(None), SeriesState.reading_status != "dropped"),
            *visible_series(db, request, "continue"),
        )
        .order_by(SeriesState.last_read_at.desc())
        .limit(limit * 2)
        .all()
    )
    load_states(db, rows)
    lang = title_lang(db)
    counts = series_counts(db, [s.id for s in rows])
    targets = continue_targets(db, [s.id for s in rows])
    off = plugins.off_for(db, [s.id for s in rows])
    out: list[dict] = []
    for s in rows:
        book, page = targets[s.id]
        if book is None:
            continue
        card = series_card(s, counts[s.id], lang)
        card["plugins_off"] = sorted(off.get(s.id, ()))
        card["continue"] = {
            "book_id": book.id,
            "page": page,
            "label": book_dict(book)["label"],
            "page_count": book.page_count,
        }
        out.append(card)
        if len(out) >= limit:
            break
    return out


def _extra(series: Series, here: list[Plugin]) -> list[dict]:
    """[{source, key, label, value, text}] of the series' meta that its provider labels (extra_fields), in
    the provider's order; text is the label of the value when the provider gives one, else None. After the
    providers, the other plugins' that label what they wrote with ctx.edit_metadata (Plugin API 75)."""
    by_source = series.meta
    out: list[dict] = []
    providers = plugins.providers()
    others = [p for p in here if not p.is_provider and getattr(p, "extra_fields", None)]
    for p in [*providers, *others]:
        values = by_source.get(p.id) or {}
        for f in getattr(p, "extra_fields", None) or []:
            if values.get(f.key) is None:
                continue
            v = values[f.key]
            text = next((t(label) for value, label in f.options or [] if value == v), None)
            out.append({"source": p.id, "key": f.key, "label": t(f.label), "value": v, "text": text})
    return out


def _series_info(db: Session, series: Series, here: list[Plugin]) -> dict[str, dict]:
    """{plugin id: what its series_info() adds}; a broken one is left out."""
    out: dict[str, dict] = {}
    for p in here:
        if implements(p, "series_info"):
            try:
                info = p.series_info(Context(p, db), series)
            except Exception:
                log.exception("Plugin %s failed in series_info", p.id)
                continue
            if info is not None:
                out[p.id] = info
    return out


def _series_choices(db: Session, series: Series, here: list[Plugin]) -> list[dict]:
    """The plugins' dropdowns for the series page. A broken get_choice() only hides its dropdown."""
    out: list[dict] = []
    for p in here:
        for c in p.choices:
            try:
                value = p.get_choice(Context(p, db), c.key, series)
            except Exception:
                log.exception("Plugin %s failed in get_choice", p.id)
                continue
            if value is False:
                continue
            out.append(
                {
                    "plugin": p.id,
                    "key": c.key,
                    "label": t(c.label),
                    "options": [[str(v), t(str(label))] for v, label in c.options],
                    "value": None if value is None else str(value),
                }
            )
    return out


class ChoiceBody(BaseModel):
    value: str


@router.put("/series/{series_id}/choices/{plugin_id}/{key}", dependencies=[manage])
def set_choice(series_id: int, plugin_id: str, key: str, body: ChoiceBody, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    p = plugins.get_for(db, plugin_id, s.id)
    c = next((c for c in p.choices if c.key == key), None) if p else None
    if p is None or c is None:
        raise HTTPException(404, "Dropdown not found")
    if body.value not in {str(v) for v, _ in c.options}:
        raise HTTPException(400, "Not one of the options")
    try:
        result = p.set_choice(Context(p, db), key, s, body.value)
        db.commit()
    except Exception as e:
        db.rollback()
        log.exception("Plugin %s failed in set_choice(%r)", p.id, key)
        raise HTTPException(500, t("Plugin error: {error}", error=error_text(e))) from None
    return action_result(result)


@router.post("/series/{series_id}/actions/{plugin_id}/{action_key}", dependencies=[manage])
def run_action(series_id: int, plugin_id: str, action_key: str, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    p = plugins.get_for(db, plugin_id, s.id)
    if p is None or action_key not in {a.key for a in p.actions}:
        raise HTTPException(404, "Action not found")
    try:
        result = p.run_action(Context(p, db), action_key, s)
        db.commit()
    except Exception as e:
        db.rollback()
        log.exception("Plugin %s failed in run_action(%r)", p.id, action_key)
        raise HTTPException(500, t("Plugin error: {error}", error=error_text(e))) from None
    return action_result(result)


# ---------------------------------------------------------------- metadata matching


@router.get("/providers")
def providers(db: Session = Depends(get_db)) -> list[dict]:
    return [
        {"id": p.id, "name": p.name, "available": not metadata._is_down(p.id)} for p in metadata.ordered_providers(db)
    ]


@router.get("/metadata/providers")
def metadata_providers(db: Session = Depends(get_db)) -> list[dict]:
    """All provider plugins for the Settings page: enabled ones in the order they are tried
    (the first is the main source, the rest are fallbacks; the owner can change it, the metadata_order
    setting), then disabled ones. "order": each one's place among them all, disabled ones too, so moving
    a source keeps a disabled one's place for when it's switched on again."""
    disabled = [p for p in plugins.plugins.values() if p.is_provider and p.id in plugins.disabled]
    enabled = metadata.ordered_providers(db)
    place = {p.id: i for i, p in enumerate(metadata.in_order(db, [*enabled, *disabled]))}
    out = [
        {
            "id": p.id,
            "name": p.name,
            "description": t(p.description),
            "url": p.url or None,
            "enabled": True,
            "role": "main" if i == 0 else "fallback",
            "available": not metadata._is_down(p.id),
            "order": place[p.id],
        }
        for i, p in enumerate(enabled)
    ]
    out += [
        {
            "id": p.id,
            "name": p.name,
            "description": t(p.description),
            "url": p.url or None,
            "enabled": False,
            "role": None,
            "available": False,
            "order": place[p.id],
        }
        for p in metadata.in_order(db, disabled)
    ]
    return out


@router.get("/metadata/status")
def metadata_status() -> dict:
    return metadata_worker.status


@router.post("/metadata/stop", dependencies=[manage])
def stop_metadata() -> dict:
    """Stop looking up metadata: what's still queued isn't done, the series being worked on is finished. What's
    matched already stays. A scan queues the unmatched series again while auto_match is on. `stopped`: how many
    were still waiting."""
    stopped = metadata_worker.stop()
    if stopped:
        activity.log("metadata.stopped", "", details={"count": stopped})
    return {"stopped": stopped}


class SearchAgainBody(BaseModel):
    providers: list[str] = []  # only these sources; none: all of them, in their order
    provider: str | None = None  # the same for a single one
    library: int | None = None  # only this library's series (a Shelf's id); none: every library's
    # the series without a match; "missing": also the matched ones the source gave nothing for; "all": every one
    series: metadata_worker.Which = "unmatched"


def _library_conditions(db: Session, request: Request, shelf: Shelf) -> list:
    """SQL conditions on Series: one library's, asked of the plugin that knows them, as the lists do with
    shelf=<id> (a library locked for this browser is refused)."""
    if not any("shelf" in p.list_params for p in plugins.enabled()):
        raise HTTPException(400, t("The Libraries plugin is switched off."))
    return visible_series(db, Request({**request.scope, "query_string": f"shelf={shelf.id}".encode()}))


@router.post("/metadata/search-again", dependencies=[manage])
def search_metadata_again(request: Request, body: SearchAgainBody | None = None, db: Session = Depends(get_db)) -> dict:
    """Search the sources again for every series without a match (#626), in all libraries and all sources, or
    in the ones given. A library with its own sources is only searched in those of them. `series` takes matched ones
    too: they keep their match, and the sources add to it. `queued`: how many were added to the queue now; `waiting`:
    how many were in it already; `by_hand` (only when there are some): how many matched ones were left out because the
    sources asked for can only be added to them in Fix match."""
    if metadata.main_provider(db) is None:
        raise HTTPException(400, t("No metadata sources are enabled. Turn one on in Plugins."))
    only = frozenset([*body.providers, body.provider or ""]) - {""} if body else frozenset()
    if any(metadata.provider(pid) is None for pid in only):
        raise HTTPException(400, t("This metadata source is not installed, or it's switched off."))
    shelf = get_or_404(db, Shelf, body.library) if body and body.library is not None else None
    conditions = _library_conditions(db, request, shelf) if shelf else ()
    which = body.series if body else "unmatched"
    try:
        queued, waiting, by_hand = metadata_worker.enqueue_search_again(only or None, conditions, which)
    except metadata_worker.SourceNotUsed:
        if which != "unmatched":
            raise HTTPException(
                400,
                t("The libraries of these series don't use any of these sources.")
                if len(only) > 1
                else t("The libraries of these series don't use this source.")
                if only
                else t("The libraries of these series don't use any metadata source."),
            ) from None
        raise HTTPException(
            400,
            t("The libraries of the series without a match don't use any of these sources.")
            if len(only) > 1
            else t("The libraries of the series without a match don't use this source.")
            if only
            else t("The libraries of the series without a match don't use any metadata source."),
        ) from None
    if queued:
        details: dict[str, object] = {"count": queued}
        if only:
            details["provider"] = ", ".join(sorted(only))
        if shelf:
            details["library"] = shelf.name
        if which != "unmatched":
            details["which"] = f"{which}_series"
        activity.log("metadata.searched_again", "", details=details)
    return {"queued": queued, "waiting": waiting, **({"by_hand": by_hand} if by_hand else {})}


class SearchNameBody(BaseModel):
    name: str = Field(max_length=500)
    rules: list[Any] | None = None  # the search_replace setting's; none: the saved ones


@router.post("/metadata/search-name", dependencies=[manage])
def search_name(body: SearchNameBody, db: Session = Depends(get_db)) -> dict:
    """What a folder with this name is searched as, to try replacements out before they're saved."""
    try:
        rules = None if body.rules is None else names.clean_rules(body.rules)
    except names.RuleError as e:
        raise HTTPException(400, str(e)) from None
    query, year = names.search_name(db, body.name, rules)
    return {"query": query, "year": year}


class SearchBody(BaseModel):
    query: str
    provider: str = "anilist"


@router.post("/series/{series_id}/match/search", dependencies=[manage])
def match_search(series_id: int, body: SearchBody, db: Session = Depends(get_db)) -> list[dict]:
    s = get_or_404(db, Series, series_id)
    try:
        return metadata.search(db, s, body.provider, body.query.strip() or names.search_name(db, s.folder_name)[0])
    except SearchRefused as e:  # not down: its own words say what to do
        raise HTTPException(409, e.message) from None
    except ProviderError as e:
        metadata._mark_down(metadata.provider(body.provider), e)
        raise HTTPException(503, t("Provider unavailable: {error}", error=e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/metadata/creators", dependencies=[manage])
def entry_creators(provider: str, provider_id: str, db: Session = Depends(get_db)) -> list[dict]:
    """The writers and artists of a source's entry, for the search results that come without them (`creators` is
    null): Fix match asks for them one after another."""
    try:
        return metadata.entry_creators(db, provider, provider_id)
    except ProviderError as e:
        raise HTTPException(503, t("Provider unavailable: {error}", error=e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


class MatchBody(BaseModel):
    provider: str | None = None
    provider_id: str | None = None
    url: str | None = None


def _metadata_call(db: Session, fn: Callable[..., object], *args: Any, **kw: Any) -> None:
    try:
        fn(db, *args, **kw)
        db.commit()
    except ProviderError as e:
        db.rollback()
        raise HTTPException(503, t("Provider unavailable: {error}", error=e)) from None
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None


@router.post("/series/{series_id}/match", dependencies=[manage])
def match(series_id: int, body: MatchBody, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    if not body.url and not (body.provider and body.provider_id):
        raise HTTPException(400, "Give a provider and id, or a URL")
    _metadata_call(db, metadata.manual_match, s, body.provider, body.provider_id, body.url)
    src = s.metadata_source or {}
    activity.log(
        "metadata.matched",
        s.folder_name,
        target=("series", s.id),
        details={
            "provider": src.get("provider") or body.provider,
            "id": src.get("id") or body.provider_id,
            "url": body.url,
            "title": s.title_english or s.title_romaji,
        },
    )
    return get_series(series_id, db)


def _change_other_source(db: Session, series_id: int, provider: str, item_id: str | None) -> dict:
    s = get_or_404(db, Series, series_id)
    _metadata_call(db, metadata.set_other_source, s, provider, item_id)
    activity.log(
        "metadata.sources_changed",
        s.folder_name,
        target=("series", s.id),
        details={"provider": provider, **({"id": item_id} if item_id else {"taken_away": True})},
    )
    return get_series(series_id, db)


class OtherSourceBody(BaseModel):
    provider_id: str = Field(min_length=1, max_length=200)


@router.put("/series/{series_id}/sources/{provider}", dependencies=[manage])
def add_source(series_id: int, provider: str, body: OtherSourceBody, db: Session = Depends(get_db)) -> dict:
    """Add this entry of another source to a matched series: its tags and links, and what the main source doesn't
    have. In place of the one it had from that source. Answers like GET /api/series/<id>."""
    return _change_other_source(db, series_id, provider, body.provider_id)


@router.delete("/series/{series_id}/sources/{provider}", dependencies=[manage])
def take_source_away(series_id: int, provider: str, db: Session = Depends(get_db)) -> dict:
    """Take what this source added out of the series' metadata, and don't look the series up there again until it's
    matched anew. Answers like GET /api/series/<id>."""
    return _change_other_source(db, series_id, provider, None)


def _picks(db: Session, request: Request) -> dict:
    """The queue of picks, of the series this request may see."""
    ids = picks.series_ids()
    if not ids:
        return picks.listed({})
    seen = db.query(Series.id, Series.added_at).filter(Series.id.in_(ids), *visible_series(db, request))
    return picks.listed(dict(seen.tuples()))


@router.get("/metadata/picks", dependencies=[manage])
def list_picks(request: Request, db: Session = Depends(get_db)) -> dict:
    """The series waiting to be matched with what was picked for them in Needs attention (#666), in order:
    `picks`, each {id, series_id, provider, provider_id, state, error}. state: waiting, matching or failed (`error`
    says why). A matched one is in `matched` instead, {id, title}; one that's in neither was cancelled or skipped, or
    forgotten in a restart when its id is below `since`. An answer with a lower `revision` is an older one."""
    return _picks(db, request)


class PickBody(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    provider_id: str = Field(min_length=1, max_length=200)


@router.post("/series/{series_id}/pick", dependencies=[manage])
def pick_match(series_id: int, body: PickBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """Match the series to this entry in the background, after the ones picked before it (#666); .../match does it
    at once and answers when it's done. A series that waits already stays as it is, one that failed is tried again.
    Answers like GET /api/metadata/picks."""
    s = get_or_404(db, Series, series_id)
    if metadata.provider(body.provider) is None:
        raise HTTPException(400, t("This metadata source is not installed, or it's switched off."))
    picks.add(s, body.provider, body.provider_id)
    return _picks(db, request)


@router.delete("/series/{series_id}/pick", dependencies=[manage])
def cancel_pick(series_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """Don't match it after all: take its pick out of the queue while it waits, or after it failed. One being
    matched is finished. Answers like GET /api/metadata/picks."""
    picks.cancel(series_id)
    return _picks(db, request)


@router.post("/series/{series_id}/unmatch", dependencies=[manage])
def unmatch(series_id: int, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    _metadata_call(db, metadata.unmatch, s)
    activity.log("metadata.unmatched", s.folder_name, target=("series", s.id))
    return {"ok": True}


@router.post("/series/{series_id}/ignore-match", dependencies=[manage])
def ignore_match(series_id: int, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    _metadata_call(db, metadata.unmatch, s, ignore=True)
    activity.log("metadata.unmatched", s.folder_name, target=("series", s.id), details={"ignore": True})
    return {"ok": True}


@router.post("/series/{series_id}/auto-match", dependencies=[manage])
def retry_auto_match(series_id: int, db: Session = Depends(get_db)) -> dict:
    """Queue an automatic match again (e.g. after 'Unmatch')."""
    s = get_or_404(db, Series, series_id)
    if not metadata.uses(db, s):
        raise HTTPException(400, t("Its library doesn't use any metadata source."))
    s.match_status = "unmatched"
    db.commit()
    metadata_worker.enqueue("match", s.id)
    return {"ok": True}


@router.post("/series/{series_id}/refresh", dependencies=[manage])
def refresh(series_id: int, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    _metadata_call(db, metadata.refresh, s)
    activity.log(
        "metadata.refetched",
        s.folder_name,
        target=("series", s.id),
        details={"provider": (s.metadata_source or {}).get("provider")},
    )
    return get_series(series_id, db)


@router.get("/series/{series_id}/delete-info", dependencies=[manage])
def delete_info(series_id: int, db: Session = Depends(get_db)) -> dict:
    """For the confirmation: the folder, how many files and bytes, and whether it can be deleted."""
    from app.scanner import deleting

    return deleting.info(db, get_or_404(db, Series, series_id))


@router.delete("/series/{series_id}", dependencies=[manage])
def delete_series(series_id: int, db: Session = Depends(get_db)) -> dict:
    """Delete the series' folder from the drive, then the series from the library."""
    get_or_404(db, Series, series_id)
    db.close()  # the delete uses its own session
    from app.scanner import deleting, walker

    try:
        result = deleting.delete_series(series_id)
    except deleting.CannotDelete as e:
        raise HTTPException(400, str(e)) from None
    except walker.Busy as e:
        raise HTTPException(409, str(e)) from None
    except KeyError:
        raise HTTPException(404, "Series not found") from None
    if not result["deleted"]:
        raise HTTPException(
            500,
            t(
                "{n} files could not be deleted ({error}). The series stays in the library with what is left.",
                n=result["left"],
                error=result["error"],
            ),
        )
    return result


@router.post("/series/{series_id}/rescan", dependencies=[manage])
def rescan(series_id: int, db: Session = Depends(get_db)) -> dict:
    """Re-read this series' folder now: new files, removed files, changed names, errors.
    If the folder itself was deleted, the series is removed from the library."""
    get_or_404(db, Series, series_id)
    db.close()  # the rescan uses its own session, and may wait for a scan first
    from app.scanner import walker

    try:
        result = walker.rescan_series(series_id)
    except walker.Busy as e:
        raise HTTPException(409, str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from None
    except KeyError:  # deleted while this waited
        raise HTTPException(404, "Series not found") from None
    return result
