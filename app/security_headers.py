"""What every answer tells the browser to be careful about (#550), as a plain ASGI middleware:

- X-Content-Type-Options: a file is only what its type says, never a script because it looks like one.
- Referrer-Policy: a link or picture on another website doesn't learn this server's address.
- On pages, Content-Security-Policy: frame-ancestors, which websites may show MangaVibe inside theirs. In a frame a
  website could put its own things over the page and have someone click what they don't see. Home dashboards do show
  apps in a frame, so what's on this server or has a name of the home network may, and FRAME_SITES adds others.
- On pages, a policy for the rest that is only reported in the browser's console and blocks nothing: the page and
  the plugins can be looked at before any of it is enforced.

An answer that has one of these already (a plugin's) keeps its own."""

import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import config
from app.guards import LOCAL_NAMES, host_name

# the home network's names; not Tailscale's or FRITZ!Box's, since those can be public websites
_HOME = [f"http://*{end}:*" for end in LOCAL_NAMES if end not in (".ts.net", ".fritz.box")]
_NAME = re.compile(r"^[a-z0-9._-]{1,253}$")  # a name or IPv4 address; the policy has no way to write an IPv6 one

# scripts: the page has some inline, and Alpine and common.js make functions from text; plugins use workers.
# Pictures: covers from the metadata sites
REPORTED = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' https: data: blob:",
        "font-src 'self' data:",
        "media-src 'self' data: blob:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
    ]
)


def frame_ancestors(host: str) -> str:
    """Who may show the page in a frame, for a request to `host`: MangaVibe itself, whatever else is on this
    server (another port), the home network's names and FRAME_SITES. http: covers https: too."""
    if "*" in config.FRAME_SITES:
        return "*"
    name = host_name(host)
    same = [f"http://{name}:*"] if _NAME.match(name) else []
    return " ".join(["'self'", *same, *_HOME, *config.FRAME_SITES])


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "same-origin")
                if headers.get("content-type", "").startswith("text/html"):
                    host = Headers(scope=scope).get("host", "")
                    headers.setdefault("Content-Security-Policy", f"frame-ancestors {frame_ancestors(host)}")
                    headers.setdefault("Content-Security-Policy-Report-Only", REPORTED)
            await send(message)

        return await self.app(scope, receive, sending)
