"""Editing a series by hand: metadata fields (locked against refresh), poster, link icons."""

import json
import logging
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Row, event
from sqlalchemy.orm import Session

from app import activity
from app.api.common import Route, ensure_inside_library, first_thumbnail, get_or_404
from app.db import get_db
from app.i18n import t
from app.metadata import combine, favicon, http, rating, service as metadata
from app.models import Book, Link, Series, SeriesTag, Tag
from app.plugins import Context
from app.posters import (
    MAX_UPLOAD,
    PosterError,
    delete_poster_files,
    encode_poster,
    poster_files,
    remove_poster,
    save_poster_bytes,
    write_poster,
)
from app.scanner import archives
from app.users import manage

router = APIRouter(prefix="/api", route_class=Route)
log = logging.getLogger("mangavibe")

Short = Field(default=None, max_length=300)


class AuthorIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role: str = Field(default="", max_length=100)


class LinkIn(BaseModel):
    site: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=1000)

    @field_validator("url")
    @classmethod
    def http_only(cls, v: str) -> str:
        p = urlparse(v.strip())
        if p.scheme not in ("http", "https") or not p.netloc:
            raise ValueError("Links must start with http:// or https://")
        return v.strip()


class MetadataEdit(BaseModel):
    """Only the fields that are sent are changed; each changed field is locked."""

    title_english: str | None = Short
    title_romaji: str | None = Short
    title_native: str | None = Short
    synonyms: list[str] | None = Field(default=None, max_length=combine.MAX_SYNONYMS)
    description: str | None = Field(default=None, max_length=20000)
    publication_status: (
        Literal["RELEASING", "FINISHED", "HIATUS", "CANCELLED", "NOT_YET_RELEASED", "UNKNOWN"] | None
    ) = None
    start_year: int | None = Field(default=None, ge=1900, le=2100)
    format: Literal["MANGA", "ONE_SHOT", "NOVEL"] | None = None
    country_of_origin: Literal["JP", "KR", "CN", "TW"] | None = None
    volumes_total: int | None = Field(default=None, ge=0, le=100000)
    chapters_total: int | None = Field(default=None, ge=0, le=100000)
    average_score: int | None = Field(default=None, ge=0, le=100)
    authors: list[AuthorIn] | None = Field(default=None, max_length=combine.MAX_AUTHORS)
    genres: list[str] | None = Field(default=None, max_length=combine.MAX_GENRES)
    tags: list[str] | None = Field(default=None, max_length=combine.MAX_TAGS)
    links: list[LinkIn] | None = Field(default=None, max_length=combine.MAX_LINKS)
    unlock: list[str] = []  # fields to hand back to automatic metadata
    # keep what a provider's "extra" says now through refreshes and unmatching: "extra" (all of it) or
    # "extra:<key>" (one key, e.g. "extra:content_rating"; series_meta, #332)
    lock: list[Annotated[str, Field(pattern=r"^extra(:[^\s:][^:]{0,63})?$")]] = Field(default=[], max_length=50)
    # Collection: Automatic (False) or Complete (True), e.g. for omnibus editions. Not metadata,
    # so it isn't locked: a refresh never touches it.
    collection_complete: bool | None = None
    # the edition the files are from, as its volume count; 0: worked out automatically. Not locked either.
    edition_volumes: int | None = Field(default=None, ge=0, le=10000)


SIMPLE = [
    "title_english",
    "title_romaji",
    "title_native",
    "synonyms",
    "description",
    "publication_status",
    "start_year",
    "format",
    "country_of_origin",
    "volumes_total",
    "chapters_total",
    "average_score",
]
# the series' metadata, by hand (the Edit dialog) or a plugin's (ctx.edit_metadata, Plugin API 75, #482; "extra" too)
EDITABLE = (*SIMPLE, "authors", "genres", "tags", "links")


def _lock_of(field: str) -> str:
    """The name in Series.locked_fields that locks a field: genres and tags have one lock."""
    return "tags" if field == "genres" else field


def _clean(v: Any) -> Any:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    if isinstance(v, list):
        return [x for x in (_clean(i) for i in v) if x]
    return v


def _set_fields(db: Session, s: Series, body: MetadataEdit, fields: Collection[str]) -> None:
    """Put these of body's fields (EDITABLE's) on the series, cleaned up. The locks are the caller's business."""
    for f in SIMPLE:
        if f in fields:
            v = _clean(getattr(body, f))
            if f == "synonyms":
                v = v or []
            if f == "publication_status":
                v = v or "UNKNOWN"
            setattr(s, f, v)
    if "authors" in fields:
        s.authors = [{"name": a.name.strip(), "role": a.role.strip()} for a in body.authors or []]
    if "genres" in fields or "tags" in fields:
        now_tags = _tags(db, s)  # keep the half that wasn't sent
        genres = _clean(body.genres) if "genres" in fields else [n for n, k in now_tags if k == "genre"]
        tags = _clean(body.tags) if "tags" in fields else [n for n, k in now_tags if k != "genre"]
        metadata.set_tags(db, s, genres or [], [{"name": t} for t in tags or []])
    if "links" in fields:
        metadata.set_links(db, s, [{"site": link.site.strip(), "url": link.url} for link in body.links or []])
    if "title_romaji" in fields or "title_english" in fields:
        s.sort_title = (s.title_romaji or s.title_english or s.folder_name).lower()


@router.put("/series/{series_id}/metadata", dependencies=[manage])
def edit_metadata(series_id: int, body: MetadataEdit, db: Session = Depends(get_db)) -> dict:
    s = get_or_404(db, Series, series_id)
    locked = set(s.locked_fields or [])
    sent = body.model_fields_set & set(EDITABLE)
    if body.collection_complete is not None:
        s.collection_complete = body.collection_complete
    if body.edition_volumes is not None:
        s.edition_volumes = body.edition_volumes or None
    _set_fields(db, s, body, sent)
    if sent & {"genres", "tags"}:
        db.flush()
        rating.refresh(db, s)  # e.g. Ecchi added by hand (#404)
    locked |= {_lock_of(f) for f in sent} | set(body.lock)
    locked -= set(body.unlock)
    s.locked_fields = sorted(locked)
    db.commit()
    fields = sorted(body.model_fields_set - {"unlock"})
    if fields or body.unlock:
        activity.log(
            "metadata.changed",
            s.folder_name,
            target=("series", s.id),
            details={"fields": fields, **({"unlocked": sorted(body.unlock)} if body.unlock else {})},
        )
    return {"ok": True, "locked_fields": s.locked_fields}


def _check_extra(extra: object) -> None:
    """A plugin's extra by the rules set_meta keeps (metadata._clean_meta), as a ValueError instead of a
    warning: {key: value}, a key text of 1 to 64 characters without spaces around it, a value anything JSON
    can hold (None: the key goes)."""
    if not isinstance(extra, dict):
        raise ValueError("extra must be a dict of {key: value}")
    for k, v in extra.items():
        if not isinstance(k, str) or k != k.strip() or not 0 < len(k) <= metadata.MAX_META_KEY:
            raise ValueError(f"extra key {k!r}: text of 1 to {metadata.MAX_META_KEY} characters, no spaces around it")
        try:
            json.dumps(v, allow_nan=False)
        except (TypeError, ValueError) as e:
            raise ValueError(f"extra {k!r} is not a JSON value: {e}") from e


# db.info: what runs at the session's next commit, and what at its next rollback (each drops the other)
_ON_COMMIT, _ON_ROLLBACK = "mangavibe.on_commit", "mangavibe.on_rollback"


def _run(db: Session, run: str, drop: str) -> None:
    db.info.pop(drop, None)
    for fn in db.info.pop(run, []):
        try:
            fn()
        except Exception:
            log.exception("After a commit or rollback")


def _committed(db: Session) -> None:
    _run(db, _ON_COMMIT, _ON_ROLLBACK)


def _rolled_back(db: Session) -> None:
    _run(db, _ON_ROLLBACK, _ON_COMMIT)


def _later(db: Session, key: str, fn: Callable[[], object]) -> None:
    if not event.contains(db, "after_commit", _committed):  # one pair of listeners per session
        event.listen(db, "after_commit", _committed)
        event.listen(db, "after_rollback", _rolled_back)
    db.info.setdefault(key, []).append(fn)


def on_commit(db: Session, fn: Callable[[], object]) -> None:
    """Run fn once the session's transaction commits; a rollback forgets it, so a later commit of other work
    never runs it."""
    _later(db, _ON_COMMIT, fn)


def on_rollback(db: Session, fn: Callable[[], object]) -> None:
    """Run fn if the session's transaction is rolled back; a commit forgets it."""
    _later(db, _ON_ROLLBACK, fn)


def keep_poster_files(db: Session, s: Series) -> None:
    """Before work that writes or deletes a series' poster files at once (service.apply, clear_metadata): put
    them back as they are now if the session rolls back, so the rows (rolled back) and the files agree."""
    sid = s.id  # not the row itself: it's expired once rolled back
    kept = {p: p.read_bytes() for p in poster_files(sid) if p.is_file()}

    def restore() -> None:
        for p in poster_files(sid):
            if p in kept:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(kept[p])
            else:
                p.unlink(missing_ok=True)

    on_rollback(db, restore)


def _log_on_commit(db: Session, s: Series, details: dict) -> None:
    """metadata.changed once the session commits (never for a change rolled back)."""
    name, sid = s.folder_name, s.id
    on_commit(db, lambda: activity.log("metadata.changed", name, target=("series", sid), details=details))


def edit_for_plugin(db: Session, s: Series, fields: dict, plugin_id: str) -> dict:
    """A plugin changes a series' metadata (ctx.edit_metadata) by the Edit dialog's rules (MetadataEdit's checks,
    the same clean-up), but never a field the owner locked: that one is left as it is and listed in "locked".
    It locks nothing itself (a lock is the owner's), so a refresh may write over what it set. `extra`
    ({key: JSON value}) replaces what this plugin gave in the series' extra before (series_meta, source = the
    plugin), except locked keys. Not committed; metadata.changed is logged, with the plugin, when it is. A
    field it doesn't know, or a value MetadataEdit or the extra's rules refuse, raises ValueError (pydantic's
    ValidationError is one) before anything changes."""
    fields = dict(fields)
    extra = fields.pop("extra", None)
    unknown = set(fields) - set(EDITABLE)
    if unknown:
        raise ValueError(f"Not a metadata field a plugin can change: {', '.join(sorted(unknown))}")
    if extra is not None:
        _check_extra(extra)
    body = MetadataEdit.model_validate(fields)
    sent = [f for f in EDITABLE if f in body.model_fields_set]
    locked = set(s.locked_fields or [])
    changed = [f for f in sent if _lock_of(f) not in locked]
    skipped = [f for f in sent if _lock_of(f) in locked]
    _set_fields(db, s, body, changed)
    if extra is not None:
        skipped += [f"extra:{k}" for k in extra if metadata.meta_locked(s, k)]
        before = {r.key: r.value for r in s.meta_rows if r.source == plugin_id}
        metadata.set_meta(s, plugin_id, extra)  # leaves the locked keys as they are
        if {r.key: r.value for r in s.meta_rows if r.source == plugin_id} != before:
            changed.append("extra")
    db.flush()
    rating.refresh(db, s)  # e.g. a tag like Ecchi (#404)
    if changed:
        _log_on_commit(db, s, {"fields": changed, "plugin": plugin_id, **({"locked": skipped} if skipped else {})})
    return {"changed": changed, "locked": skipped}


def poster_source_of(plugin_id: str) -> str:
    """Series.poster_source of a poster a plugin set (Plugin API 76)."""
    return f"plugin:{plugin_id}"


OWNERS_POSTERS = ("upload", "page")  # the posters the owner chose: a plugin never replaces one


def poster_for_plugin(db: Session, s: Series, data: bytes | None, plugin_id: str) -> bool:
    """ctx.set_poster (data) / ctx.remove_poster (None): never over the owner's own poster (an upload or a page,
    locked or not), and a plugin removes only its own. The picture is checked and encoded now (PosterError);
    the files change only once the session commits, so a rollback leaves the poster as it was. The same
    picture again is no change. True when it changed; metadata.changed is logged with the commit."""
    own = poster_source_of(plugin_id)
    sid = s.id
    if data is None:
        if s.poster_source != own:
            return False
        s.poster_path, s.poster_source = None, "first_page"

        def files() -> None:
            delete_poster_files(sid)
    else:
        if "poster" in (s.locked_fields or []) or s.poster_source in OWNERS_POSTERS:
            return False
        big, small = encode_poster(data)
        path = poster_files(sid)[0]
        if s.poster_source == own and path.is_file() and path.read_bytes() == big:
            return False
        s.poster_path, s.poster_source = str(path), own

        def files() -> None:
            write_poster(sid, big, small)

    on_commit(db, files)
    _log_on_commit(db, s, {"fields": ["poster"], "poster": "plugin" if data else "first_page", "plugin": plugin_id})
    return True


def forget_plugin_posters(db: Session, plugin_id: str) -> int:
    """A plugin was uninstalled: the posters it set go back to the automatic one (the first page). Not
    committed; the files go now (the rows say first page either way). How many."""
    rows = db.query(Series).filter(Series.poster_source == poster_source_of(plugin_id)).all()
    for s in rows:
        remove_poster(s)
    return len(rows)


def _poster_changed(s: Series, source: str) -> None:
    activity.log(
        "metadata.changed", s.folder_name, target=("series", s.id), details={"fields": ["poster"], "poster": source}
    )


def _tags(db: Session, s: Series) -> list[Row[str, str]]:
    """[(name, kind)] of the series' current genres and tags."""
    return (
        db.query(Tag.name, Tag.kind)
        .join(SeriesTag, SeriesTag.tag_id == Tag.id)
        .filter(SeriesTag.series_id == s.id)
        .all()
    )


# ---------------------------------------------------------------- poster


def _lock_poster(s: Series, lock: bool) -> None:
    locked = set(s.locked_fields or [])
    (locked.add if lock else locked.discard)("poster")
    s.locked_fields = sorted(locked)


@router.post("/series/{series_id}/poster/upload", dependencies=[manage])
def upload_poster(series_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """Upload an image as the poster. It is checked and re-encoded; the original is not kept."""
    s = get_or_404(db, Series, series_id)
    data = file.file.read(MAX_UPLOAD + 1)  # never read more than the limit into memory
    try:
        save_poster_bytes(s, data, "upload")
    except PosterError as e:
        raise HTTPException(400, str(e)) from None
    _lock_poster(s, True)
    db.commit()
    _poster_changed(s, "upload")
    return {"ok": True}


class PosterChoice(BaseModel):
    source: Literal["page", "provider", "first_page"]
    book_id: int | None = None
    page: int = Field(default=0, ge=0)


def _provider_cover_url(db: Session, s: Series) -> str:
    """The address of the cover the series' metadata provider has now. Raises ProviderError when it can't say."""
    src = s.metadata_source
    p = metadata.provider(src["provider"]) if src else None
    if src is None or p is None:
        raise HTTPException(400, "This series has no metadata source; use Fix match first")
    url = metadata.cover_url(db, s, p.fetch(Context(p, db), src["id"]))
    if not url:
        raise HTTPException(404, "The provider has no cover for this series")
    return url


@router.get("/series/{series_id}/poster/preview", dependencies=[manage])
def preview_poster(
    series_id: int, source: Literal["provider", "first_page"], db: Session = Depends(get_db, scope="function")
) -> Response:
    """What choose_poster would make the poster, without changing it: the Edit dialog shows it by the button."""
    s = get_or_404(db, Series, series_id)
    if source == "first_page":
        path = first_thumbnail(db, s.id)
        if not path or not Path(path).is_file():
            raise HTTPException(404, "No thumbnail")
        return FileResponse(path, headers={"Cache-Control": "private, no-cache"})
    try:
        url = _provider_cover_url(db, s)
        db.close()  # the download may take seconds: don't hold a database connection meanwhile
        big, _ = encode_poster(http.get_bytes(url))
    except http.ProviderError as e:
        raise HTTPException(503, t("Provider unavailable: {error}", error=e)) from None
    except PosterError as e:
        raise HTTPException(400, str(e)) from None
    return Response(big, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/series/{series_id}/poster", dependencies=[manage])
def choose_poster(series_id: int, body: PosterChoice, db: Session = Depends(get_db)) -> dict:
    """Poster from a page of one of this series' books, from the metadata provider, or automatic."""
    s = get_or_404(db, Series, series_id)
    if body.source == "page":
        b = db.get(Book, body.book_id or 0)
        if b is None or b.series_id != s.id:
            raise HTTPException(404, "That book is not in this series")
        path = str(ensure_inside_library(db, b.path))
        try:
            data, _ = archives.read_page(path, b.format, body.page)
            save_poster_bytes(s, data, "page")
        except IndexError:
            raise HTTPException(404, "No such page") from None
        except (PosterError, archives.ArchiveError) as e:
            raise HTTPException(400, str(e)) from None
        _lock_poster(s, True)
    elif body.source == "provider":
        try:
            save_poster_bytes(s, http.get_bytes(_provider_cover_url(db, s)), "provider")
        except http.ProviderError as e:
            raise HTTPException(503, t("Provider unavailable: {error}", error=e)) from None
        except PosterError as e:
            raise HTTPException(400, str(e)) from None
        _lock_poster(s, False)
    else:
        remove_poster(s)
        _lock_poster(s, False)
    db.commit()
    _poster_changed(s, body.source)
    return {"ok": True}


# ---------------------------------------------------------------- link icons


@router.get("/links/{link_id}/icon")
def link_icon(link_id: int, db: Session = Depends(get_db)) -> Response:
    url = get_or_404(db, Link, link_id).url
    db.close()  # the icon may come from the site (seconds): don't hold a database connection meanwhile
    png = favicon.icon_png(url)
    if png is None:
        raise HTTPException(404, "No icon")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=604800"})
