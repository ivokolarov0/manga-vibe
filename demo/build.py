"""Build the online demo (GitHub Pages) from this checkout: `python demo/build.py [out_dir]`

There is no server behind the demo: it's static files. MangaVibe itself makes them, so the demo always
matches the code it's built from:

1. demo/library.py draws a made-up library (series, covers and pages: nobody's manga).
2. The app runs on it (FastAPI's TestClient: no web server, no metadata or update calls), set up through
   its own API the way an owner would: details, posters, favorites, reading progress.
3. The page (GET /), the static files, the plugins' scripts and the answers to the GETs the page makes
   are recorded into out_dir/rec/, listed in rec/manifest.json. Each plugin is switched once and back,
   so the demo can replay what switching it does (or why it can't be).
4. demo/sw.js, a service worker, answers the app's requests in the visitor's browser from that
   recording. What would change something is kept in the browser's memory only (plugin switches,
   settings, reading progress, favorites), or refused with a message (deleting, installing, uploading,
   editing). Nothing is saved anywhere.

The library's filters and sorting are recorded as the ids each filter value and each sort gives
(rec/list.json); sw.js combines them, so the demo has no copy of the library-query plugin's logic.
"""

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, overload
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

TMP = Path(tempfile.mkdtemp(prefix="mangavibe-demo-"))
os.environ.update(
    {
        "DATA_DIR": str(TMP / "data"),
        "LIBRARY_PATHS": f"{TMP / 'library' / 'Manga'},{TMP / 'library' / 'Comics'}",
        "RESCAN_HOURS": "0",
        "START_WORKERS": "0",  # no metadata lookups: the details come from demo/library.py
        "WATCH_FOLDERS": "0",
        "AUTO_UPDATE": "0",  # no update checks against GitHub
    }
)

from library import (  # noqa: E402
    BOOKMARKS,
    COLLECTIONS,
    READING_LISTS,
    RELEASES,
    SERIES,
    WANTED,
    cover_path,
    make_library,
    spine_path,
    wanted_cover,
)
from website import write_site  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.plugins import manager as plugins  # noqa: E402
from app.scanner import walker  # noqa: E402

# Query parameters that only bust caches or pick an image size: the demo has one copy of each image.
# sw.js drops the same ones (keep the two lists the same).
# tz: the visitor's time zone (Reading stats, New books); the demo answers as it was recorded, in UTC.
IGNORED_PARAMS = {"v", "w", "_", "tz"}
# Plugins the demo doesn't let you switch: Accounts would ask for a login nobody has, and Remote
# control needs a server to talk to.
NO_SWITCH = {
    "accounts": "Accounts can't be switched on in the demo: it would ask for a login.",
    "mcp": "Remote control needs a MangaVibe of your own to talk to.",
}


def key_of(method: str, url: str) -> str:
    """The recording's key for a request: method, path and the sorted query (sw.js: keyOf)."""
    parts = urlsplit(url)
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in IGNORED_PARAMS)
    return f"{method} {parts.path}" + (f"?{urlencode(query)}" if query else "")


def hide_paths(body: bytes) -> bytes:
    """The build's temporary folders as a Docker install shows them: the library under /manga, the
    data folder under /data, with / between folders also when built on Windows. The demo must not show
    where, or by whom, it was built."""
    text = body.decode("utf-8")
    for folder, shown in (
        (TMP / "library" / "Manga", "/manga"),
        (TMP / "library" / "Comics", "/comics"),
        (TMP / "library", "/library"),
        (TMP / "data", "/data"),
        (TMP, "/tmp"),
    ):
        for form in (json.dumps(str(folder))[1:-1], str(folder)):
            start = 0
            while (i := text.find(form, start)) >= 0:
                end = i + len(form)
                m = re.match(r'(?:\\\\|\\|/)[^"<>\n]*', text[end:])  # the rest of the path
                rest = m.group(0) if m else ""
                new = shown + re.sub(r"\\\\|\\", "/", rest)
                text = text[:i] + new + text[end + len(rest) :]
                start = i + len(new)
    return text.encode("utf-8")


def check_private(out: Path) -> None:
    """Stop the build when the builder's home folder or login name is anywhere in the demo."""
    import getpass

    words = {str(Path.home()), json.dumps(str(Path.home()))[1:-1]}
    if not os.environ.get("GITHUB_ACTIONS"):  # on GitHub it's "runner", a word the page may well use
        try:
            words.add(getpass.getuser())
        except (OSError, KeyError, ImportError):  # no user name: OSError (3.13+), KeyError or no pwd before
            pass
    words = {w.lower() for w in words if len(w) >= 3}
    for f in out.rglob("*"):
        if f.is_file() and f.suffix in (".json", ".html", ".js", ".css", ".txt", ".svg"):
            data = f.read_bytes().lower()
            for w in words:
                if w.encode() in data:
                    raise SystemExit(
                        f"{f.relative_to(out)} has the home folder or login name of whoever "
                        "built the demo in it: hide_paths() missed a path"
                    )


def official_source(request: httpx.Request) -> httpx.Response:
    """MangaVibe's own plugin source (Settings → Plugins → Get plugins), read from this checkout's
    plugins.json instead of GitHub: no network needed, and it lists what this version lists."""
    if request.url.path.endswith("/plugins.json"):
        return httpx.Response(200, content=(ROOT / "plugins.json").read_bytes())
    return httpx.Response(404)


def ok(r: httpx.Response) -> httpx.Response:
    if r.status_code >= 400:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text[:300]}")
    return r


class Recorder:
    def __init__(self, client: TestClient, out: Path) -> None:
        self.c, self.out = client, out
        self.files = out / "rec" / "r"
        self.files.mkdir(parents=True, exist_ok=True)
        self.manifest: dict[str, dict] = {}

    def save(self, key: str, status: int, ctype: str, body: bytes) -> None:
        ext = mimetypes.guess_extension((ctype or "").split(";")[0].strip()) or ".bin"
        if ctype.startswith(("application/json", "text/")):
            body = hide_paths(body)
        name = hashlib.sha1(key.encode()).hexdigest()[:16] + ext
        (self.files / name).write_bytes(body)
        self.manifest[key] = {"f": name, "t": ctype, "s": status}

    @overload
    def get(self, url: str, must: Literal[True]) -> httpx.Response: ...
    @overload
    def get(self, url: str, must: bool = False) -> httpx.Response | None: ...

    def get(self, url: str, must: bool = False) -> httpx.Response | None:
        """Record GET url; returns the response (or None when it failed and must is False: with must,
        ok() stops the build first)."""
        key = key_of("GET", url)
        r = self.c.get(url)
        if must:
            ok(r)
        if r.status_code >= 500:
            print(f"  skipped {url}: {r.status_code}")
            return None
        if key not in self.manifest:  # the first answer is the one the demo starts with
            self.save(key, r.status_code, r.headers.get("content-type", "application/octet-stream"), r.content)
        return r

    def json(self, url: str, must: bool = True) -> Any:
        """The answer's JSON (None for a 204 and such, or a failure when must is False)."""
        r = self.get(url, must)
        return r.json() if r is not None and r.status_code == 200 else None

    def write(self) -> None:
        (self.out / "rec" / "manifest.json").write_text(
            json.dumps(self.manifest, separators=(",", ":")), encoding="utf-8"
        )


def set_up(c: TestClient) -> None:
    """The demo library's details, posters, favorites and progress, through the app's own API."""
    by_folder: dict[str, int] = {}  # folder name: series id
    books_of: dict[str, list[dict]] = {}  # folder name: its books, as the API lists them
    for item in ok(c.get("/api/series", params={"limit": 200})).json()["items"]:
        by_folder[ok(c.get(f"/api/series/{item['id']}")).json()["folder_name"]] = item["id"]
    for i, s in enumerate(SERIES):
        sid = by_folder[s["folder"]]
        ok(
            c.put(
                f"/api/series/{sid}/metadata",
                json={
                    "authors": [{"name": "Demo Studio", "role": "Story & Art"}],
                    "links": [{"site": "MangaVibe", "url": "https://github.com/ivokolarov0/manga-vibe"}],
                    **s["meta"],
                },
            )
        )
        with (TMP / "library" / f"_poster_{i}.webp").open("rb") as f:
            ok(c.post(f"/api/series/{sid}/poster/upload", files={"file": ("poster.webp", f, "image/webp")}))
        patch = {**({"favorite": True} if s["favorite"] else {}), **({"reader_mode": "vertical"} if s["strip"] else {})}
        if patch:
            ok(c.patch(f"/api/series/{sid}", json=patch))
        books = ok(c.get(f"/api/series/{sid}/books")).json()
        books = books_of[s["folder"]] = books["books"] if isinstance(books, dict) else books
        # the Shelf view's spines (#337): a drawn picture per volume file, as an owner would upload one
        for b in books:
            path = spine_path(TMP / "library", i, b["file_name"])
            if path.is_file():
                with path.open("rb") as f:
                    ok(c.post(f"/api/books/{b['id']}/spine", files={"file": ("spine.webp", f, "image/webp")}))
            # …and the fronts (#351): a cover of its own where library.py drew one
            path = cover_path(TMP / "library", i, b["file_name"])
            if path.is_file():
                with path.open("rb") as f:
                    ok(c.post(f"/api/books/{b['id']}/cover", files={"file": ("cover.webp", f, "image/webp")}))
        if s.get("split"):  # chapters only: the owner's own split puts them into volumes on the shelf
            ok(c.patch(f"/api/series/{sid}/bookcase", json={"volume_split": s["split"]}))
        for n, state in s["progress"].items():
            b = books[n - 1]
            body = {"page": b["page_count"] - 1, "completed": True} if state == "done" else {"page": state}
            ok(c.put(f"/api/books/{b['id']}/progress", json=body))
            time.sleep(0.01)  # distinct "last read" times, so Continue reading has an order
    # the details were typed in (no network here), so nothing was matched: say they were, as AniList
    # would have, instead of every series showing "No metadata"
    from app.metadata import rating
    from app.models import Series
    from app.plugins.sdk import SessionLocal

    with SessionLocal() as db:
        for s in db.query(Series):
            s.match_status, s.match_confidence = "auto", 100
            rating.refresh(db, s)  # Safe / Suggestive / Mature from the genres, as after a match (#404)
        db.commit()
        # Home's Recently updated (#291): the demo's library comes from one scan, so nothing got new books
        # after it was added. A few long series did here: added a month ago, a new book in the last days
        from datetime import UTC, datetime, timedelta

        now = datetime.now(UTC)
        longest = sorted(db.query(Series), key=lambda s: (-len(s.books), s.folder_name))[:4]
        for days, s in enumerate(longest, start=1):
            s.added_at = now - timedelta(days=30 + days)
            s.books_added_at = now - timedelta(days=days)
        db.commit()
        updated = [(s.id, s.books_added_at) for s in longest]
    set_up_plugins(c, by_folder, books_of, updated)


def set_up_plugins(
    c: TestClient, by_folder: dict[str, int], books_of: dict[str, list[dict]], updated: list[tuple[int, Any]]
) -> None:
    """What the plugins since #392 show: collections and a reading list, bookmarks, want to read, and what
    they'd have gathered over time (reading stats, releases, new books), put straight into their tables."""
    import random
    from datetime import UTC, date, datetime, timedelta

    from app import config
    from app.models import SeriesExternalId
    from app.plugins.sdk import SessionLocal

    # the modules of the plugins install_extras() put in, under the names the app loads them by
    new_books = sys.modules["mangavibe_plugin_new_books"]
    release_calendar = sys.modules["mangavibe_plugin_release_calendar"]
    stats = sys.modules["mangavibe_plugin_reading_stats.store"]

    book = lambda folder, n: books_of[folder][n - 1]
    lists = "/api/plugins/collections/api/lists"
    for name, folders in COLLECTIONS.items():
        ok(c.post(lists, json={"kind": "collection", "name": name, "ids": [by_folder[f] for f in folders]}))
    for name, items in READING_LISTS.items():
        ok(c.post(lists, json={"kind": "list", "name": name, "ids": [book(f, n)["id"] for f, n in items]}))
    for folder, n, page, note in BOOKMARKS:
        ok(c.put(f"/api/books/{book(folder, n)['id']}/bookmarks/{page}", json={"note": note}))
    covers = config.CACHE_DIR / "plugins" / "want-to-read" / "covers"
    covers.mkdir(parents=True, exist_ok=True)
    for i, w in enumerate(WANTED):
        url = f"https://s4.anilist.co/file/anilistcdn/media/manga/cover/large/mangavibe-demo-{i + 1}.webp"
        (covers / (hashlib.sha1(url.encode()).hexdigest() + ".webp")).write_bytes(wanted_cover(w))
        ok(
            c.post(
                "/api/plugins/want-to-read/api/items",
                json={
                    "title": {"english": w["title"], "native": w["native"]},
                    "cover": url,
                    "authors": "Demo Studio",
                    "status": w["status"],
                    "volumes": w.get("volumes"),
                    "chapters": w.get("chapters"),
                    "url": "https://github.com/ivokolarov0/manga-vibe",
                    "site": "AniList",
                    "ids": {"anilist": str(990000001 + i)},
                },
            )
        )  # far past AniList's real ids
        time.sleep(0.01)  # distinct "added" times

    now = datetime.now(UTC).replace(tzinfo=None)
    today = date.today()
    rng = random.Random(394)
    with SessionLocal() as db:
        # Reading stats (#394): five months of evenings, most days lately, the last week every day
        started = [s["folder"] for s in SERIES if s["progress"]]
        rows = []
        for day in range(150, -1, -1):
            if day > 6 and rng.random() > (0.7 if day < 45 else 0.4):
                continue
            for _ in range(rng.choice((1, 1, 1, 2))):
                folder = rng.choice(started)
                b = rng.choice(books_of[folder])
                at = now.replace(hour=rng.randint(18, 22), minute=rng.randint(0, 59)) - timedelta(days=day)
                if at > now:
                    at = now - timedelta(minutes=rng.randint(30, 90))
                seconds = rng.randint(8, 45) * 60
                pages = max(1, min(b["page_count"] or 6, seconds // 40))
                done = rng.random() < 0.3
                volume = b.get("volume") is not None and b.get("chapter") is None
                rows.append(
                    {
                        "user_id": 1,
                        "book_id": b["id"],
                        "series_id": by_folder[folder],
                        "started_at": at - timedelta(seconds=seconds),
                        "ended_at": at,
                        "seconds": seconds,
                        "pages": pages,
                        "first_page": 0,
                        "last_page": pages - 1,
                        "chapters": int(done and not volume),
                        "volumes": int(done and volume),
                    }
                )
        db.execute(stats.table.insert(), rows)
        # Release calendar (#403): the latest releases of the series still coming out, a chapter every few
        # days up to a few days ago, some past the library's last chapter
        for folder, (every, ahead) in RELEASES.items():
            sid, last = by_folder[folder], max(int(b.get("chapter") or b.get("volume") or 0) for b in books_of[folder])
            db.add(SeriesExternalId(series_id=sid, site="mangaupdates", value=f"demo-{sid}"))
            newest = last + ahead
            out = today - timedelta(days=rng.randint(1, max(1, every - 1)))
            releases = [
                {
                    "chapter": str(n),
                    "volume": None,
                    "groups": rng.choice(["Demo Scans", "Official"]),
                    "date": out - timedelta(days=every * (newest - n)),
                }
                for n in range(newest, max(0, newest - 12), -1)
            ]
            release_calendar.store(db, sid, f"demo-{sid}", releases, today)
        # New books (#395): what the last scans brought (the "Recently updated" series above): their newest books
        news = []
        for sid, at in updated:
            folder = next(f for f, i in by_folder.items() if i == sid)
            for b in books_of[folder][-rng.randint(1, 2) :]:
                news.append(
                    {"book_id": b["id"], "series_id": sid, "new_series": False, "added_at": at.replace(tzinfo=None)}
                )
        db.execute(new_books.table.insert(), news)
        db.commit()


def record_lists(rec: Recorder, scopes: list[tuple[str, str]]) -> None:
    """rec/list.json: what sw.js needs to answer GET /api/series for any filters and sort."""
    c = rec.c
    ids = lambda params: ok(c.get("/api/series", params={**params, "ids_only": "true"})).json()["ids"]
    schema = ok(c.get("/api/library/schema")).json()
    cards, facts = {}, {}
    for item in ok(c.get("/api/series", params={"limit": 200})).json()["items"]:
        cards[item["id"]] = item
        d = ok(c.get(f"/api/series/{item['id']}")).json()
        facts[item["id"]] = {
            "text": " ".join(
                str(x)
                for x in [
                    d.get("folder_name"),
                    d.get("title_english"),
                    d.get("title_romaji"),
                    d.get("title_native"),
                    *(d.get("synonyms") or []),
                    *[a.get("name") for a in d.get("authors") or []],
                ]
                if x
            ).lower(),
            "year": d.get("start_year"),
            "score": d.get("average_score"),
            "chapters": d.get("chapters_total"),
            "volumes": d.get("volumes_total"),
        }
    # each filter value on its own: {param: {value: [ids]}}
    values: dict[str, dict[str, list]] = {}
    for f in schema["filters"]:
        if f["kind"] == "choice":
            for param in f["params"]:
                values[param] = {v: ids({param: v}) for v, _ in f.get("options", [])}
        elif f["kind"] == "toggle":
            for param in f["params"]:
                values[param] = {"1": ids({param: "1"})}
        elif f["kind"] == "letter":
            for param in f["params"]:
                values[param] = {ch: ids({param: ch}) for ch in "abcdefghijklmnopqrstuvwxyz#"}
        elif f["kind"] == "tags":
            names = [t["name"] for t in ok(c.get("/api/tags")).json()]
            include = f["params"][0]
            values[include] = {n: ids({include: n}) for n in names}
    sorts = {}
    for s in schema["sorts"]:
        key = s[0] if isinstance(s, (list, tuple)) else s["key"]
        sorts[key] = {o: ids({"sort": key, "order": o}) for o in ("asc", "desc")}
        sorts[key]["default"] = ids({"sort": key})
    scope_ids = {f"{k}={v}": ids({k: v}) for k, v in scopes}
    (rec.out / "rec" / "list.json").write_text(
        json.dumps(
            {
                "cards": cards,
                "facts": facts,
                "values": values,
                "sorts": sorts,
                "scopes": scope_ids,
                "default_sort": schema.get("default_sort") or "title",
                "all": ids({}),
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )


def record_switches(rec: Recorder) -> None:
    """Switch each plugin once and back. rec/switches.json has, per plugin: what PUT /api/plugins/<id>
    answered (`s`, `body`), its /ui while it was on (`ui`: its markup and script for the page), and
    the page as it was put together with it switched (`page`, a file in rec/r/), for the plugins
    whose switch makes the app load the page again."""
    c, out = rec.c, {}
    default_page = c.get("/").text
    for p in ok(c.get("/api/plugins")).json()["plugins"]:
        pid, was = p["id"], p["enabled"]
        if pid in NO_SWITCH:
            out[pid] = {"s": 409, "body": {"detail": NO_SWITCH[pid]}}
            continue
        r = c.put(f"/api/plugins/{pid}", json={"enabled": not was})
        entry = out[pid] = {"s": r.status_code, "body": r.json()}
        if r.status_code != 200:
            continue
        if not was:
            ui = c.get(f"/api/plugins/{pid}/ui")
            if ui.status_code == 200:
                entry["ui"] = ui.json()
        page = c.get("/").text
        if page != default_page:
            key = f"PAGE {pid}"
            rec.save(key, 200, "text/html; charset=utf-8", page.encode())
            entry["page"] = rec.manifest.pop(key)["f"]
        replaced = [other for other in r.json().get("stopped", []) if other != pid]
        if not was and replaced:
            # it took over a job from them, maybe one MangaVibe needs (the sidebar's Navigation), so it
            # can't just be switched off again: switching them back on is what replaces it
            for other in replaced:
                ok(c.put(f"/api/plugins/{other}", json={"enabled": True}))
            if any(q["id"] == pid and q["enabled"] for q in ok(c.get("/api/plugins")).json()["plugins"]):
                ok(c.put(f"/api/plugins/{pid}", json={"enabled": False}))
            continue
        r2 = c.put(f"/api/plugins/{pid}", json={"enabled": was})
        if r2.status_code != 200:
            raise SystemExit(f"Couldn't switch {pid} back: {r2.text}")
        # switching it back on doesn't bring back what it replaced: switch those on again
        for other in replaced:
            ok(c.put(f"/api/plugins/{other}", json={"enabled": True}))
    if c.get("/").text != default_page:
        raise SystemExit("The plugins aren't as they were after switching each one and back")
    (rec.out / "rec" / "switches.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")


def record(rec: Recorder) -> None:
    c = rec.c
    page = rec.get("/", must=True).text
    for src in re.findall(r'src="(/plugins/[^"]+\.js)"', page):
        rec.get(src, must=True)
    for url in (
        "/custom.css",
        "/manifest.json",
        "/api/settings",
        "/api/menu",
        "/api/plugins",
        "/api/library/schema",
        "/api/libraries",
        "/api/providers",
        "/api/metadata/providers",
        "/api/metadata/status",
        "/api/metadata/picks",
        "/api/scan/status",
        "/api/update",
        "/api/update/versions",
        "/api/health",
        "/api/plugins/libraries/api/shelves",
        "/api/plugins/libraries/api/access",
        "/api/plugins/saved-searches/api/searches",
        "/api/plugins/accounts/api/me",
        "/api/plugins/available",
    ):
        rec.get(url)
    # the Home page (#291): every row as the demo starts (none hidden) and the list Settings → Display
    # shows; sw.js puts the visitor's order and hidden rows on them
    for url in ("/api/home", "/api/home/sections"):
        rec.get(url, must=True)
    for p in rec.json("/api/plugins")["plugins"]:
        rec.get(f"/api/plugins/{p['id']}/ui")
    shelves = rec.json("/api/plugins/libraries/api/shelves", must=False) or []
    scopes = [("shelf", str(s["id"])) for s in shelves]
    # the plugins since #392
    for url in (
        "/api/bookmarks",
        "/api/plugins/content-limits/api/limits",
        "/api/plugins/reading-stats/api/people",
        "/api/plugins/new-books/api/unseen",
        "/api/plugins/want-to-read/api/items?sort=added",
        "/api/plugins/want-to-read/api/items?sort=title",
        "/api/plugins/want-to-read/api/export.csv",
    ):
        rec.get(url)
    for scope in ("mine", "all"):
        rec.get(f"/api/plugins/new-books/api/feed?scope={scope}", must=True)
        rec.get(f"/api/plugins/new-books/api/behind?scope={scope}", must=True)
    for scope in ("mine", "favorites", "all"):  # releases.js: AHEAD and BACK
        rec.get(f"/api/plugins/release-calendar/api/releases?scope={scope}&days=92&back=62", must=True)
    for item in rec.json("/api/plugins/want-to-read/api/items?sort=added")["items"]:
        if item.get("shown_cover"):
            rec.get(item["shown_cover"], must=True)
    summary = rec.json("/api/plugins/reading-stats/api/summary")
    for year in summary.get("years") or []:
        rec.get(f"/api/plugins/reading-stats/api/year?year={year}", must=True)
    lists = "/api/plugins/collections/api/lists"
    rec.get(lists)
    for kind in ("collection", "list"):
        for row in rec.json(f"{lists}?kind={kind}"):
            one = rec.json(f"{lists}/{row['id']}")
            if kind == "collection":
                scopes.append(("collection", str(row["id"])))
            for b in one.get("books") or []:  # a book opened from the list reads on through it
                bid = b.get("id") or b.get("book")
                rec.get(f"/api/books/{bid}?list={row['id']}", must=True)
    for scope in [None, *scopes]:
        q = f"{scope[0]}={scope[1]}&" if scope else ""
        for url in (
            f"/api/tags?{q}",
            f"/api/continue-reading?{q}",
        ):
            rec.get(url, must=True)
    # what refreshAttentionCount() (app.js) asks: the counts, and with them a page of the open list, of all the
    # libraries or one
    rec.get("/api/attention/count", must=True)
    counts = "/api/attention?counts=true"
    for one in rec.json(counts)["lists"]:
        for part in ("", *(f"&part={s['id']}" for s in shelves)):
            for ignored in ("", "&ignored=true"):
                url = f"{counts}&list={one['key']}{part}{ignored}"
                for n in range(1, rec.json(f"{url}&page=1")["pages"] + 1):
                    rec.get(f"{url}&page={n}", must=True)
    for sid in ok(c.get("/api/series", params={"ids_only": "true"})).json()["ids"]:
        for url in (
            f"/api/series/{sid}",
            f"/api/series/{sid}/books",
            f"/api/series/{sid}/books?all=1",
            f"/api/series/{sid}/badges",
            f"/api/series/{sid}/badges?all=1",
            f"/api/series/{sid}/poster",
            f"/api/series/{sid}/poster?size=sm",
            f"/api/series/{sid}/bookcase",
            f"/api/series/{sid}/bookmarks",
            f"/api/plugins/collections/api/series/{sid}/collections",
        ):
            rec.get(url, must=True)
        books = c.get(f"/api/series/{sid}/books?all=1").json()
        for b in books["books"] if isinstance(books, dict) else books:
            for picture in ("spine", "cover"):  # the shelf's own pictures: only the books given one
                if c.get(f"/api/books/{b['id']}/{picture}").status_code == 200:
                    rec.get(f"/api/books/{b['id']}/{picture}")
            rec.get(f"/api/books/{b['id']}")
            rec.get(f"/api/books/{b['id']}/progress")
            rec.get(f"/api/books/{b['id']}/thumbnail")
            rec.get(f"/api/books/{b['id']}/bookmarks")
            rec.get(f"/api/plugins/collections/api/books/{b['id']}/lists")
            for n in range(b.get("page_count") or 0):
                rec.get(f"/api/books/{b['id']}/pages/{n}", must=True)
    record_lists(rec, scopes)
    record_switches(rec)
    # every plugin's script and style, for switching one on in the demo
    for p in plugins.plugins.values():
        if p.js:
            rec.get(f"/plugins/{p.id}.js")
        if p.css:
            rec.get(f"/plugins/{p.id}.css")


def install_extras() -> None:
    """The plugins that were built in before they got repos of their own (MOVED: Collections, Reading stats...),
    from GitHub at the releases this version names, as an update installs them. The demo shows them too."""
    from app import plugin_sources
    from app.db import SessionLocal, get_setting, set_setting
    from app.plugins import MOVED

    with SessionLocal() as db:
        moved = {pid for pid, m in MOVED.items() if "version" in m}
        set_setting(db, "plugins_known", sorted({*get_setting(db, "plugins_known", []), *moved}))
        db.commit()
        plugins.load_switches(db)
        plugin_sources.install_moved(db)
    if plugin_sources.moving():
        raise SystemExit(f"Could not install the demo's plugins: {plugin_sources.move_errors}")


def main() -> None:
    out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / "site"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    make_library(TMP / "library")
    import httpx

    from app import plugin_sources

    plugin_sources.transport = httpx.MockTransport(official_source)
    with TestClient(app) as c:
        install_extras()
        while walker.status["running"]:
            time.sleep(0.05)
        walker.scan_all()
        set_up(c)
        rec = Recorder(c, out)
        record(rec)
        rec.write()
    shutil.copytree(ROOT / "app" / "web" / "static", out / "rec" / "static")
    for name in ("index.html", "sw.js", "demo.js", "demo.css"):
        shutil.copy2(HERE / name, out / name)
    write_site(out)  # the homepage and developer pages next to the demo (demo/website.py)
    (out / ".nojekyll").write_text("")
    check_private(out)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"Demo built in {out}: {len(rec.manifest)} recorded answers, {size / 1e6:.1f} MB")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
