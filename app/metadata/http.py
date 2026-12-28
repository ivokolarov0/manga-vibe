"""HTTP client for metadata providers: per-host throttling, Retry-After on 429, retries."""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger("mangavibe.http")

# seconds between requests per host, on average (AniList: spec says ~30/min)
MIN_INTERVAL = {
    "graphql.anilist.co": 2.0,
    "api.mangaupdates.com": 1.0,
    "api.mangabaka.org": 2.0,
}  # MangaBaka: 30 uncached searches a minute
DEFAULT_INTERVAL = 1.0
USER_AGENT = "MangaVibe/1.0 (personal self-hosted manga server)"

# The interval is the average rate a site allows (AniList: 30 a minute). The background worker
# (matching a newly added library can take hours) uses at most BACKGROUND_SHARE of it, so a
# search or match the owner starts goes out right away instead of queueing behind the worker.
WINDOW = 60.0
BACKGROUND_SHARE = 0.7
BURST_GAP = 0.25  # the shortest gap between the owner's requests, as a fraction of the interval

_sent: dict[str, deque] = {}  # host -> time.monotonic() of the requests in the last WINDOW seconds
_waiting: dict[str, int] = {}  # host -> the owner's requests waiting for their turn
_cond = threading.Condition()
_thread = threading.local()
transport = None  # tests put an httpx.MockTransport here


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message  # written for people: the page may show it (never another exception's text)
        self.status = status  # the HTTP status code, or None when the site couldn't be reached


class SearchRefused(ProviderError):
    """A provider won't do this search, whether its site is up or not (e.g. a setting of its own is off). Asking
    again later doesn't help, so it isn't taken for down. The message is shown to people. Plugin API 108."""


def is_site_down(e: ProviderError) -> bool:
    """Whether the site itself can't be used now, not just this one entry of it (e.g. a 404)."""
    return isinstance(e.__cause__, httpx.HTTPError) or e.status in (403, 429) or (e.status or 0) >= 500


def run_in_background() -> None:
    """Mark the calling thread as background work: its requests give way to the owner's."""
    _thread.background = True


def _delay(host: str, background: bool, now: float) -> float | None:
    """Seconds until this request may go out (0: now), or None to wait for the owner's requests."""
    gap = MIN_INTERVAL.get(host, DEFAULT_INTERVAL)
    sent = _sent.setdefault(host, deque())
    while sent and sent[0] <= now - WINDOW:
        sent.popleft()
    if background:
        if _waiting.get(host):
            return None
        limit, spacing = max(1, int(WINDOW / gap * BACKGROUND_SHARE)), gap / BACKGROUND_SHARE
    else:
        limit, spacing = max(1, int(WINDOW / gap)), gap * BURST_GAP
    wait = (sent[-1] + spacing - now) if sent else 0
    if len(sent) >= limit:  # wait until enough of the last minute's requests are older than WINDOW
        wait = max(wait, sent[len(sent) - limit] + WINDOW - now)
    return max(wait, 0)


def _wait_turn(host: str) -> None:
    if transport is not None:
        return
    background = getattr(_thread, "background", False)
    with _cond:
        if not background:
            _waiting[host] = _waiting.get(host, 0) + 1
        try:
            while True:
                now = time.monotonic()
                wait = _delay(host, background, now)
                if wait == 0:
                    _sent[host].append(now)
                    return
                _cond.wait(wait if wait is not None else WINDOW)
        finally:
            if not background:
                _waiting[host] -= 1
            _cond.notify_all()


def _client() -> httpx.Client:
    return httpx.Client(timeout=20, transport=transport, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def request(method: str, url: str, retries: int = 4, **kw: Any) -> httpx.Response:
    """The answer to one request, retried on a network error, 429 or 5xx (waiting longer each time);
    raises ProviderError when it can't be had or the site refuses (4xx)."""

    def send() -> httpx.Response:
        with _client() as c:
            return c.request(method, url, **kw)

    return _tried(urlparse(url).hostname or "", send, retries)


def _tried(host: str, send: Callable[[], httpx.Response], retries: int) -> httpx.Response:
    """send()'s answer, read already, with request()'s waiting and retries."""
    delay = 5
    for attempt in range(retries + 1):
        _wait_turn(host)
        try:
            r = send()
        except httpx.HTTPError as e:
            if attempt == retries:
                log.warning("%s unreachable: %s", host, e)
                raise ProviderError(f"{host} unreachable ({type(e).__name__})") from e  # shown to people
            log.warning("%s: %s, retrying in %ss", host, e, delay)
        else:
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == retries:
                    raise ProviderError(f"{host} answered {r.status_code}", r.status_code)
                try:
                    wait = int(r.headers.get("Retry-After", delay)) if r.status_code == 429 else delay
                except ValueError:  # Retry-After given as a date
                    wait = delay
                log.warning("%s answered %s, waiting %ss", host, r.status_code, wait)
                if transport is None:
                    time.sleep(wait)
                delay = min(delay * 2, 120)
                continue
            if r.status_code >= 400:
                raise ProviderError(f"{host} answered {r.status_code}: {_short_error(r)}", r.status_code)
            return r
        if transport is None:
            time.sleep(delay)
        delay = min(delay * 2, 120)
    raise ProviderError(f"{host} unreachable")  # not reached: the last attempt returns or raises


def _short_error(r: httpx.Response) -> str:
    """First error message from a JSON error body, else the start of the text."""
    try:
        body = r.json()
        errs = body.get("errors") if isinstance(body, dict) else None
        if errs:
            return errs[0].get("message", "")[:200]
        return str(body.get("reason") or body.get("message") or body)[:200]
    except (ValueError, AttributeError):  # not JSON, or JSON that isn't an object
        return r.text[:200].strip()


def get_json(url: str, **kw: Any) -> Any:
    return request("GET", url, **kw).json()


def post_json(url: str, body: Any, **kw: Any) -> Any:
    return request("POST", url, json=body, **kw).json()


class TooBig(Exception):
    """The answer passes the limit; the rest of it wasn't downloaded."""


def read_up_to(r: httpx.Response, limit: int) -> bytes:
    """A streamed answer's content, stopping (TooBig) as soon as it passes `limit` bytes: a host that sends
    gigabytes isn't kept in memory first. Counted as unpacked, so a small file that unpacks to a huge one stops
    too."""
    if int(r.headers.get("content-length") or 0) > limit:
        raise TooBig()
    out = bytearray()
    for chunk in r.iter_bytes():
        out += chunk
        if len(out) > limit:
            raise TooBig()
    return bytes(out)


# the most get_bytes() takes unless told otherwise: far more than a cover or a page is (a few MB)
MAX_FILE = 32 * 1024 * 1024


def get_bytes(url: str, retries: int = 4, limit: int = MAX_FILE, **kw: Any) -> bytes:
    """A file (a cover, a page) of at most `limit` bytes; a larger one is a ProviderError, not tried again."""
    host = urlparse(url).hostname or ""

    def send() -> httpx.Response:
        with _client() as c, c.stream("GET", url, **kw) as r:
            try:
                data = read_up_to(r, limit)
            except TooBig:
                if r.is_success:
                    raise
                data = b""  # an error page: only what it says is lost
            # one that's been read: what _tried() looks at, and the content as it's unpacked
            headers = {k: r.headers[k] for k in ("retry-after",) if k in r.headers}
            return httpx.Response(r.status_code, headers=headers, content=data)

    try:
        return _tried(host, send, retries).content
    except TooBig:
        raise ProviderError(f"{host} sent a file larger than {limit / 1024 / 1024:g} MB") from None
