"""Import reading (built-in plugin, issue #405): bring your reading over from Komga, Kavita or a Mihon /
Tachiyomi backup, into your own account.

Settings → Import reading (#/settings/import, everyone's own): pick the source, connect (a server's address
and key) or upload (a backup file), and see a preview first: which series matched which series here, which
didn't, and how many books would be marked read or get a page. Import then brings it over:
- only forward: a book is marked read or gets a later page, never marked unread or moved back
  (raise_progress, Plugin API 62);
- Kavita's want-to-read series that are here become Plan to read (unless you already have a status);
- the library's files never change; the database is copied first (/data/backups/before-reading-import-*.db,
  like Backup import does, kept apart from its copies), and the import is in the activity log;
- plugins hear it like reading in the reader (reading events: e.g. a tracker sync gets the owner's books).

servers.py reads Komga and Kavita, mihon.py a Mihon backup, match.py matches them to the library. The
previewed plan is kept on the server for PLAN_MINUTES (Import uses it, so nothing is fetched twice).

The server is asked by MangaVibe, from inside the home network: an account that isn't an admin can only name
one that an admin allowed (SERVERS, on the plugin's page).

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
from app.plugins import Context, Plugin, Screenshot, SettingDef, activity
from app.plugins.sdk import (
    N_,
    Book,
    Progress,
    Route,
    Series,
    SeriesRead,
    display_title,
    emit_reading_events,
    raise_progress,
    safety_copy,
    status_of,
    title_lang,
)
from app.plugins.web import plugin_ctx

from . import match, mihon, servers

HERE = Path(__file__).parent
ID = "import-progress"
SERVERS = "servers"  # the plugin's setting: the addresses accounts that aren't admins may import from
PLAN_MINUTES = 30
MAX_BACKUP = 64 * 1024 * 1024
_plans: dict = {}  # token -> {user, at, source, actions: [(book, page, completed)], want: [series ids], series}
CLIENT: servers.Http = servers.direct  # how the person's Komga or Kavita server is asked (the tests swap it)
router = APIRouter(route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _plan(ctx: Context, request: Request, source: str, entries: list[dict]) -> dict:
    """Match the entries, keep the plan, and say what it would do."""
    index = match.series_index(ctx.db, request)
    lang = title_lang(ctx.db)
    # merged: book id -> (book id, page, completed), over every entry
    merged: dict[int, tuple[int, int, bool]] = {}
    want: list[int] = []
    rows: list[dict] = []
    for e in entries:
        s = match.find_series(e, index)
        if s is None:
            rows.append({"title": e["title"], "match": None, "read": 0, "pages": 0, "want": e.get("want", False)})
            continue
        todo = match.plan_series(ctx.db, s, e, source)
        for book_id, page, done in todo:
            # two of the other app's series for one series here (a source moved): read wins, then the later page
            have = merged.get(book_id)
            if have is None or (done and not have[2]) or (not have[2] and not done and page > have[1]):
                merged[book_id] = (book_id, page, done)
        read = sum(1 for _, _, done in todo if done)
        if e.get("want") and s.id not in want:
            want.append(s.id)
        rows.append(
            {
                "title": e["title"],
                "match": {"id": s.id, "title": display_title(s, lang)},
                "read": read,
                "pages": len(todo) - read,
                "want": bool(e.get("want")),
            }
        )
    actions = list(merged.values())
    # Plan to read: only a wanted series not started here (looked at now, before any progress changes)
    uid = users.current_id()
    started = {
        sid
        for (sid,) in ctx.db.query(SeriesRead.series_id).filter(
            SeriesRead.user_id == uid, SeriesRead.series_id.in_(want), (SeriesRead.started + SeriesRead.done) > 0
        )
    }
    want = [sid for sid in want if sid not in started and ctx.db.get_one(Series, sid).reading_status is None]
    # what's matched first, then the rest, each by title
    rows.sort(key=lambda r: (r["match"] is None, r["title"].lower()))
    for token, p in list(_plans.items()):
        if time.monotonic() - p["at"] > PLAN_MINUTES * 60 or p["user"] == users.current_id():
            _plans.pop(token, None)  # old ones, and this person's earlier one
    token = secrets.token_urlsafe(16)
    _plans[token] = {
        "user": users.current_id(),
        "at": time.monotonic(),
        "source": source,
        "actions": actions,
        "want": want,
        "series": sum(1 for r in rows if r["match"]),
    }
    matched = [r for r in rows if r["match"]]
    read = sum(1 for _, _, done in actions if done)
    return {
        "token": token,
        "series": rows,
        "counts": {
            "series": len(rows),
            "matched": len(matched),
            "unmatched": len(rows) - len(matched),
            "read": read,
            "pages": len(actions) - read,
            "want": len(want),
        },
    }


def _check_server(ctx: Context, url: str) -> None:
    """Refuse a server this account may not import from: an admin's own choice is theirs, anyone else's must be
    in the plugin's SERVERS setting."""
    asked = servers.origin(url)
    if asked is None:
        raise HTTPException(400, "Give the server's address, like http://komga:25600")
    if users.current().can_manage:
        return
    if asked not in {servers.origin(x) for x in ctx.setting(SERVERS).replace(",", " ").split()}:
        raise HTTPException(
            403, "Ask an admin to allow this server: Settings → Plugins → Import reading, Servers everyone may use"
        )


class Server(BaseModel):
    url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    key: str | None = Field(None, max_length=500)
    user: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=500)


@router.post("/preview/komga")
def preview_komga(body: Server, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    if not body.key and not (body.user and body.password):
        raise HTTPException(400, "Give an API key, or a name and password")
    _check_server(ctx, body.url)
    try:
        entries = servers.komga(CLIENT, body.url, body.key, body.user, body.password)
    except servers.ServerError as e:
        raise HTTPException(502, str(e)) from None
    return _plan(ctx, request, "komga", entries)


@router.post("/preview/kavita")
def preview_kavita(body: Server, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    if not body.key:
        raise HTTPException(400, "Give the API key from your Kavita account's settings")
    _check_server(ctx, body.url)
    try:
        entries = servers.kavita(CLIENT, body.url, body.key)
    except servers.ServerError as e:
        raise HTTPException(502, str(e)) from None
    return _plan(ctx, request, "kavita", entries)


@router.post("/preview/mihon")
def preview_mihon(request: Request, file: UploadFile = File(...), ctx: Context = Depends(plugin_ctx)) -> dict:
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
def apply(body: Apply, ctx: Context = Depends(plugin_ctx)) -> dict:
    """Bring the previewed reading over, into the person's own account (only forward)."""
    plan = _plans.get(body.token)
    uid = users.current_id()
    if plan is None or plan["user"] != uid or time.monotonic() - plan["at"] > PLAN_MINUTES * 60:
        raise HTTPException(410, "The preview is too old: preview again")
    # as Backup import does: the database before the change, in /data/backups (copies of its own, so
    # people's imports never push out Backup import's)
    safety_copy("before-reading-import")
    read = pages = wanted = 0
    books = {b.id: b for b in ctx.db.query(Book).filter(Book.id.in_([a[0] for a in plan["actions"]]))}
    # series id -> (status before, started book ids, completed book ids), for plugins
    by_series: dict[int, tuple[str, list[int], list[int]]] = {}
    for book_id, page, completed in plan["actions"]:
        b = books.get(book_id)
        if b is None:
            continue
        if b.series_id not in by_series:
            by_series[b.series_id] = (status_of(ctx.db, b.series), [], [])
        had = ctx.db.query(Progress.id).filter_by(book_id=b.id, user_id=uid).first() is not None
        done = raise_progress(ctx.db, uid, b, page, completed)
        if done and not had:
            by_series[b.series_id][1].append(b.id)
        if done == "read":
            by_series[b.series_id][2].append(b.id)
        read += done == "read"
        pages += done == "page"
    for sid in plan["want"]:  # decided at the preview, before this import's progress
        s = ctx.db.get(Series, sid)
        if s is not None and s.reading_status is None:
            s.reading_status = "plan_to_read"
            wanted += 1
    ctx.db.commit()
    # plugins hear it like reading in the reader (e.g. a tracker sync; only the owner's reading reaches them)
    for sid, (old, started, completed) in by_series.items():
        if started or completed:
            emit_reading_events(ctx.db, ctx.db.get_one(Series, sid), old, started=started, completed=completed)
    _plans.pop(body.token, None)
    result = {"read": read, "pages": pages, "wanted": wanted, "series": plan["series"]}
    activity.log("reading.imported", plan["source"], details={"source": plan["source"], **result})
    return result


class ImportProgress(Plugin):
    id = ID
    category = "library"
    name = "Import reading"
    version = "1.0"
    description = (
        "Bring your reading over from Komga, Kavita or a Mihon / Tachiyomi backup: books read, pages and "
        "want-to-read, matched to your library, with a preview first. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/import.webp",
            N_("Settings → Import reading: from Komga, Kavita or a Mihon / Tachiyomi backup, with a preview first"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 63.88}],
        ),
    ]
    permissions = [
        "Connects to the Komga or Kavita server you give, only when you ask",
        "Marks books read in your account (never unread); copies the database first",
    ]
    settings_fields = [
        SettingDef(
            SERVERS,
            "Servers everyone may use",
            help="With accounts: the Komga and Kavita addresses that people who aren't admins may import from, "
            "e.g. http://komga:25600. Several: separate them with commas. Admins can use any.",
        )
    ]
    router = router
    js = _read("import.js")
    css = _read("import.css")
    html = {"settings": _read("settings.html")}
