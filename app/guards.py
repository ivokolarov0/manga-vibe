"""Guards in front of the routes, as plain ASGI middlewares: ItemGuard, what the plugins that keep series from
someone are made of (libraries: LockGuard, content limits: ContentGuard), and HostGuard, the names this server
answers to."""

import re
from ipaddress import ip_address

from pydantic import TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app import config, users

# ---------------------------------------------------------------- a series, book or link

_ITEM = re.compile(r"^/api/(series|books|links)/([^/]+)")
_ID = TypeAdapter(int)


def item_of(path: str) -> tuple[str, int] | None:
    """("series" | "books" | "links", id) of the item an API address is about, else None (e.g. series/bulk).
    The id is read as FastAPI reads it for the route, which takes more than plain digits: a guard with an
    idea of its own of what an id looks like lets the others through."""
    m = _ITEM.match(path)
    if m is None:
        return None
    try:
        return m[1], _ID.validate_python(m[2])
    except ValidationError:
        return None  # not an id for the route either


class ItemGuard:
    """Refuses /api/series/<id>/..., /api/books/<id>/... and /api/links/<id>/... when refusal() says so:
    details, pages, thumbnails, posters, progress, link icons, changes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    def active(self) -> bool:
        """False: there's nothing to check now, so a request costs nothing."""
        return True

    def refusal(self, kind: str, item_id: int, request: Request) -> dict | None:
        """The 403's detail, or None to let the request through. Runs in a thread: it may use the database."""
        raise NotImplementedError

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.active():
            item = item_of(scope["path"])
            detail = await run_in_threadpool(self.refusal, *item, Request(scope)) if item else None
            if detail is not None:
                return await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
        return await self.app(scope, receive, send)


# ---------------------------------------------------------------- the server's own names

# names nobody can register on the internet, or (Tailscale, FRITZ!Box) can't point at someone else's network
LOCAL_NAMES = [
    ".localhost",
    ".local",
    ".localdomain",
    ".lan",
    ".home",
    ".home.arpa",
    ".internal",
    ".intranet",
    ".private",
    ".corp",
    ".ts.net",
    ".fritz.box",
]


def host_name(host: str) -> str:
    """The name or address in a Host header, without the port, in lower case."""
    host = host.strip().lower()
    name = host[1:].partition("]")[0] if host.startswith("[") else host.partition(":")[0]
    return name.rstrip(".")


def own_host(host: str) -> bool:
    """Whether a Host header can only be this server: an IP address, a name of the local network (nas,
    nas.local, manga.home.arpa), or one in ALLOWED_HOSTS. Any other name may be a website's that points at
    this server's address (DNS rebinding): to the browser its page and MangaVibe are then the same site."""
    name = host_name(host)
    if "." not in name and ":" not in name:  # one word, or no Host at all (not a browser)
        return True
    if name.endswith(tuple(LOCAL_NAMES)) or "*" in config.ALLOWED_HOSTS or name in config.ALLOWED_HOSTS:
        return True
    try:
        ip_address(name)
    except ValueError:
        return False
    return True


FOREIGN_HOST = "MangaVibe doesn't know the address {name}"
HOW_TO = (
    "Without accounts, MangaVibe only answers to its IP address and to names of your home network, so a "
    "website can't pretend to be it. If this address is yours, set the environment variable "
    "ALLOWED_HOSTS={name} and restart MangaVibe, or open it by its IP address and switch on Accounts in "
    "Settings → Plugins."
)
# {name} is safe to put in HTML once it is one of these
_PLAIN_NAME = re.compile(r"^[a-z0-9._-]{1,253}$")


class HostGuard:
    """Without a login, refuses requests to a name that may be a website's (own_host). With one they pass: the
    browser sends the login only to the name it was made on, so that website's page isn't logged in. Sits
    inside the plugins' guards, which say who is asking."""

    # says only that a MangaVibe is there: the Android app and offline reading ask it, then show the page's answer
    OPEN = {"/api/health"}

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and not scope.get("mangavibe.internal")
            and scope["path"] not in self.OPEN
            and scope.get(users.SCOPE_KEY) is None  # a request with a key (the MCP server checked it)
            and users.current() is users.OWNER  # nobody said who is asking: no accounts
        ):
            host = Headers(scope=scope).get("host", "")
            if not own_host(host):
                return await self._refuse(scope["path"], host)(scope, receive, send)
        return await self.app(scope, receive, send)

    @staticmethod
    def _refuse(path: str, host: str) -> Response:
        name = host_name(host)
        name = name if _PLAIN_NAME.match(name) else "?"
        title, text = FOREIGN_HOST.format(name=name), HOW_TO.format(name=name)
        if path.startswith("/api/"):
            return JSONResponse({"detail": {"message": f"{title}. {text}"}}, status_code=403)
        return HTMLResponse(
            '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            "<title>MangaVibe</title>"
            '<body style="font:16px/1.5 system-ui;max-width:36rem;margin:15vh auto;padding:0 1rem">'
            f"<h1>{title}</h1><p>{text}</p>",
            status_code=403,
        )
