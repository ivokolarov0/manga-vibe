"""Import reading (built-in plugin, issue #405): bring your reading over from Komga, Kavita or a Mihon /
Tachiyomi backup, into your own account.

Settings → Import reading (#/settings/import, everyone's own): pick the source, connect (a server's address
and key) or upload (a backup file), and see a preview first: which series matched which series here, which
didn't, and how many books would be marked read or get a page. Import then brings it over:
- only forward: a book is marked read or gets a later page, never marked unread or moved back
  (raise_progress, Plugin API 62);
- Kavita's want-to-read series that are here become Plan to read (unless you already have a status);
- the library's files never change; the database is copied first (/data/backups/before-import-*.db, like
  Backup import does), and the import is in the activity log.

servers.py reads Komga and Kavita, mihon.py a Mihon backup, match.py matches them to the library. The
previewed plan is kept on the server for PLAN_MINUTES (Import uses it, so nothing is fetched twice).

Its API, at /api/plugins/import-progress/api/:
- POST preview/komga {url, key | user + password}, POST preview/kavita {url, key}, POST preview/mihon (the
  backup file): {token, series: [{title, match, read, pages, want}], counts}
- POST apply {token}: {read, pages, wanted, series}
"""
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app import users
from app.plugins import Context, Plugin, activity
from app.plugins.sdk import Book, Series, SeriesRead, display_title, http, raise_progress, safety_copy, title_lang
from app.plugins.web import plugin_ctx

from . import match, mihon, servers

HERE = Path(__file__).parent
ID = "import-progress"
PLAN_MINUTES = 30
MAX_BACKUP = 64 * 1024 * 1024
_plans: dict = {}  # token -> {user, at, source, actions: [(book, page, completed)], want: [series ids], series}
router = APIRouter()


def _read(name):
    return (HERE / name).read_text(encoding="utf-8")


def _plan(ctx, request, source, entries) -> dict:
    """Match the entries, keep the plan, and say what it would do."""
    index = match.series_index(ctx.db, request)
    lang = title_lang(ctx.db)
    actions, want, rows, seen = [], [], [], set()
    for e in entries:
        s = match.find_series(e, index)
        if s is None:
            rows.append({"title": e["title"], "match": None, "read": 0, "pages": 0, "want": e.get("want", False)})
            continue
        todo = match.plan_series(ctx.db, s, e, source)
        read = sum(1 for _, _, done in todo if done)
        actions += todo
        if e.get("want") and s.id not in seen:
            want.append(s.id)
        seen.add(s.id)
        rows.append({"title": e["title"], "match": {"id": s.id, "title": display_title(s, lang)},
                     "read": read, "pages": len(todo) - read, "want": bool(e.get("want"))})
    # what's matched first, then the rest, each by title
    rows.sort(key=lambda r: (r["match"] is None, r["title"].lower()))
    for token, p in list(_plans.items()):
        if time.monotonic() - p["at"] > PLAN_MINUTES * 60 or p["user"] == users.current_id():
            _plans.pop(token, None)  # old ones, and this person's earlier one
    token = secrets.token_urlsafe(16)
    _plans[token] = {"user": users.current_id(), "at": time.monotonic(), "source": source, "actions": actions,
                     "want": want, "series": sum(1 for r in rows if r["match"])}
    matched = [r for r in rows if r["match"]]
    return {"token": token, "series": rows,
            "counts": {"series": len(rows), "matched": len(matched), "unmatched": len(rows) - len(matched),
                       "read": sum(r["read"] for r in rows), "pages": sum(r["pages"] for r in rows),
                       "want": len(want)}}


class Server(BaseModel):
    url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    key: str | None = Field(None, max_length=500)
    user: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=500)


@router.post("/preview/komga")
def preview_komga(body: Server, request: Request, ctx: Context = Depends(plugin_ctx)):
    if not body.key and not (body.user and body.password):
        raise HTTPException(400, "Give an API key, or a name and password")
    try:
        entries = servers.komga(http, body.url, body.key, body.user, body.password)
    except servers.ServerError as e:
        raise HTTPException(502, str(e)) from None
    return _plan(ctx, request, "komga", entries)


@router.post("/preview/kavita")
def preview_kavita(body: Server, request: Request, ctx: Context = Depends(plugin_ctx)):
    if not body.key:
        raise HTTPException(400, "Give the API key from your Kavita account's settings")
    try:
        entries = servers.kavita(http, body.url, body.key)
    except servers.ServerError as e:
        raise HTTPException(502, str(e)) from None
    return _plan(ctx, request, "kavita", entries)


@router.post("/preview/mihon")
def preview_mihon(request: Request, file: UploadFile = File(...), ctx: Context = Depends(plugin_ctx)):
    data = file.file.read(MAX_BACKUP + 1)
    if len(data) > MAX_BACKUP:
        raise HTTPException(413, "The backup is too big")
    try:
        entries = mihon.read_backup(data)
    except mihon.BadBackup:
        raise HTTPException(400, "Not a Mihon or Tachiyomi backup (.tachibk or .proto.gz)") from None
    return _plan(ctx, request, "mihon", entries)


class Apply(BaseModel):
    token: str = Field(max_length=100)


@router.post("/apply")
def apply(body: Apply, ctx: Context = Depends(plugin_ctx)):
    """Bring the previewed reading over, into the person's own account (only forward)."""
    plan = _plans.get(body.token)
    uid = users.current_id()
    if plan is None or plan["user"] != uid or time.monotonic() - plan["at"] > PLAN_MINUTES * 60:
        raise HTTPException(410, "The preview is too old: preview again")
    safety_copy()  # as Backup import does: the database before the change, in /data/backups
    read = pages = wanted = 0
    books = {b.id: b for b in ctx.db.query(Book).filter(Book.id.in_([a[0] for a in plan["actions"]]))}
    for book_id, page, completed in plan["actions"]:
        b = books.get(book_id)
        done = raise_progress(ctx.db, uid, b, page, completed) if b is not None else None
        read += done == "read"
        pages += done == "page"
    for sid in plan["want"]:
        s = ctx.db.get(Series, sid)
        r = ctx.db.query(SeriesRead).filter_by(user_id=uid, series_id=sid).one_or_none()
        if s is not None and s.reading_status is None and not (r and (r.done or r.started)):
            s.reading_status = "plan_to_read"
            wanted += 1
    ctx.db.commit()
    _plans.pop(body.token, None)
    result = {"read": read, "pages": pages, "wanted": wanted, "series": plan["series"]}
    activity.log("reading.imported", plan["source"], details={"source": plan["source"], **result})
    return result


class ImportProgress(Plugin):
    id = ID
    category = "library"
    name = "Import reading"
    version = "1.0"
    description = ("Bring your reading over from Komga, Kavita or a Mihon / Tachiyomi backup: books read, pages and "
                   "want-to-read, matched to your library, with a preview first. Built in.")
    permissions = ["Connects to the Komga or Kavita server you give, only when you ask",
                   "Marks books read in your account (never unread); copies the database first"]
    router = router
    js = _read("import.js")
    css = _read("import.css")
    html = {"settings": _read("settings.html")}
