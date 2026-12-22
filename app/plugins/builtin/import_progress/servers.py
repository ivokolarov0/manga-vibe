"""Reading progress from a running Komga or Kavita server, through their APIs.

Both give the same shape, which match.py matches to the library:
[{title, titles, ids, want, books: [{file, number, kind, page, pages, completed}]}]
- file: the book's file name (the same files moved to MangaVibe match by it first), number its volume or
  chapter number, kind "volume" / "chapter" / None (not known: matched against either), page (from 0) and
  completed. `want`: the series is on the person's want-to-read list there (Kavita).
- Only books with progress are listed.

Komga (https://komga.org): an API key (X-API-Key) or a name and password. GET /api/v1/books with
read_status=READ and IN_PROGRESS, a page at a time.
Kavita (https://www.kavitareader.com): an API key, swapped for a token at /api/Plugin/authenticate; the
series (POST /api/Series/all-v2), their volumes and chapters (GET /api/Series/volumes), and the
want-to-read list (POST /api/want-to-read/v2).
"""

import base64
import logging
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Protocol

import httpx

from app.plugins.sdk import N_  # the messages: the app's error handler shows them in the person's language

log = logging.getLogger("mangavibe.plugins")

PAGE = 500
MAX_PAGES = 200  # 100,000 books at most
MAX_REDIRECTS = 5
PORTS = {"http": 80, "https": 443}
transport: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here


class ServerError(Exception):
    """The server couldn't be read; the message says why, for the person."""


class Direct:
    """The person's own server, asked directly: not through the metadata sites' client, whose limit of
    about one request a second per site would make a big Kavita library take many minutes."""

    class ProviderError(Exception):
        def __init__(self, message: str, status: int | None = None) -> None:
            super().__init__(message)
            self.status = status

    def request(self, method: str, url: str, retries: int = 1, **kw: Any) -> httpx.Response:
        try:
            with httpx.Client(timeout=30, transport=transport) as c:
                r = c.request(method, url, **kw)
                for _ in range(MAX_REDIRECTS):
                    if r.next_request is None:
                        break
                    if not _same_server(r.request.url, r.next_request.url):
                        # it would get the person's key, and may be a server they may not import from
                        raise self.ProviderError(f"{_server(url)} sends to another address")
                    r = c.send(r.next_request)
        except httpx.HTTPError as e:
            log.warning("%s unreachable: %s", _server(url), e)
            raise self.ProviderError(f"{_server(url)} unreachable ({type(e).__name__})") from None
        if r.has_redirect_location:
            raise self.ProviderError(f"{_server(url)} redirects too many times")
        if r.status_code >= 400:
            raise self.ProviderError(f"{_server(url)} answered {r.status_code}", r.status_code)
        return r


def origin(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of a server's address, as the request will use it; None when it isn't a plain one."""
    try:
        u = httpx.URL(url.strip())
    except httpx.InvalidURL:
        return None
    if u.scheme not in PORTS or not u.host or u.userinfo:
        return None
    return u.scheme, u.host.lower(), u.port or PORTS[u.scheme]


def _same_server(old: httpx.URL, new: httpx.URL) -> bool:
    """Whether a redirect stays on the server: the same address, or its https one."""
    a, b = origin(str(old)), origin(str(new))
    if a is None or b is None:
        return False
    return a == b or (a[1] == b[1] and (a[0], b[0]) == ("http", "https") and b[2] in (a[2], PORTS["https"]))


def _server(url: str) -> str:
    """The server's address, without the API path."""
    return url.split("/api/", maxsplit=1)[0]


direct = Direct()


class Http(Protocol):
    """What the servers are asked through: Direct, or the tests' stand-in."""

    @property
    def ProviderError(self) -> type[Exception]: ...  # Direct's nested class, by its name

    def request(self, method: str, url: str, retries: int = 1, **kw: Any) -> Any: ...


def _name(path: object) -> str:
    path = str(path or "")
    return (PureWindowsPath(path) if "\\" in path else PurePosixPath(path)).name


def _number(v: object) -> float | None:
    """A volume or chapter number from "12", "12.5", 12 or "Vol 3" (the first number in it), else None."""
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v or ""))  # Kavita's "-100000": no volume
    return float(m.group()) if m else None


def _call(http: Http, method: str, url: str, **kw: Any) -> Any:
    try:
        r = http.request(method, url, retries=1, **kw)
    except http.ProviderError as e:  # unreachable, or an error status
        if getattr(e, "status", None) in (401, 403):
            raise ServerError(N_("The server refused the login: check the key (or name and password)")) from None
        raise ServerError(str(e)) from None
    except Exception as e:  # e.g. a malformed address
        log.exception("Asking %s failed", _server(url))
        raise ServerError(f"{_server(url)}: {type(e).__name__}") from None
    try:
        return r.json()
    except ValueError:
        raise ServerError(N_("The server's answer isn't JSON: is the address right?")) from None


# ---------------------------------------------------------------- Komga


def komga(
    http: Http, url: str, key: str | None = None, user: str | None = None, password: str | None = None
) -> list[dict]:
    base = url.rstrip("/")
    headers = (
        {"X-API-Key": key}
        if key
        else {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}
    )
    series: dict[str, dict] = {}
    for page in range(MAX_PAGES):
        data = _call(
            http,
            "GET",
            f"{base}/api/v1/books",
            headers=headers,
            params=[("read_status", "READ"), ("read_status", "IN_PROGRESS"), ("page", page), ("size", PAGE)],
        )
        for b in data.get("content") or []:
            progress = b.get("readProgress") or {}
            s = series.setdefault(
                b.get("seriesId") or b.get("seriesTitle"),
                {"title": b.get("seriesTitle") or "", "titles": [], "ids": {}, "want": False, "books": []},
            )
            s["books"].append(
                {
                    "file": _name(b.get("url")) or b.get("name"),
                    "kind": None,
                    "number": _number((b.get("metadata") or {}).get("number") or b.get("number")),
                    # Komga's page is from 1
                    "page": max(0, int(progress.get("page") or 1) - 1),
                    "pages": (b.get("media") or {}).get("pagesCount"),
                    "completed": bool(progress.get("completed")),
                }
            )
        if data.get("last", True):
            break
    return [s for s in series.values() if s["title"]]


# ---------------------------------------------------------------- Kavita


def kavita(http: Http, url: str, key: str) -> list[dict]:
    base = url.rstrip("/")
    auth = _call(http, "POST", f"{base}/api/Plugin/authenticate", params={"apiKey": key, "pluginName": "MangaVibe"})
    token = auth.get("token") if isinstance(auth, dict) else None
    if not token:
        raise ServerError(N_("The server didn't give a token for this key"))
    headers = {"Authorization": f"Bearer {token}"}
    everything = _call(
        http,
        "POST",
        f"{base}/api/Series/all-v2",
        headers=headers,
        params={"PageNumber": 1, "PageSize": 0},
        json={"statements": [], "combination": 1, "limitTo": 0},
    )
    try:
        wanted = _call(
            http,
            "POST",
            f"{base}/api/want-to-read/v2",
            headers=headers,
            params={"PageNumber": 1, "PageSize": 0},
            json={"statements": [], "combination": 1, "limitTo": 0},
        )
    except ServerError:
        wanted = []  # an older Kavita: no want-to-read list
    want_ids = {w.get("id") for w in wanted or []}
    out = []
    for s in everything or []:
        if not s.get("pagesRead") and s.get("id") not in want_ids:
            continue  # nothing read and not wanted: nothing to bring
        entry = {
            "title": s.get("name") or s.get("originalName") or "",
            "titles": [t for t in (s.get("localizedName"), s.get("originalName"), s.get("sortName")) if t],
            "ids": {},
            "want": s.get("id") in want_ids,
            "books": [],
        }
        if s.get("pagesRead"):
            for vol in (
                _call(http, "GET", f"{base}/api/Series/volumes", headers=headers, params={"seriesId": s["id"]}) or []
            ):
                entry["books"] += _kavita_books(vol)
        if entry["title"]:
            out.append(entry)
    return out


def _kavita_books(vol: dict) -> list[dict]:
    """A Kavita volume's chapters with progress. A volume without real chapters (one file for the volume)
    is a volume; loose chapters are chapters."""
    books = []
    vnum = _number(vol.get("minNumber") or vol.get("number") or vol.get("name"))
    loose = vnum is None or vnum <= 0 or vnum >= 100000  # Kavita's "no volume" / specials
    for c in vol.get("chapters") or []:
        read, pages = c.get("pagesRead") or 0, c.get("pages") or 0
        if not read:
            continue
        cnum = _number(c.get("minNumber") or c.get("number") or c.get("range"))
        as_volume = not loose and (cnum is None or cnum <= 0 or cnum < -1000)
        files = c.get("files") or []
        books.append(
            {
                "file": _name(files[0].get("filePath")) if files else None,
                "kind": "volume" if as_volume else "chapter",
                "number": vnum if as_volume else cnum,
                "page": max(0, read - 1),
                "pages": pages,
                "completed": bool(pages) and read >= pages,
            }
        )
    return books
