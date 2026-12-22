"""Cookies that let someone in (the accounts' login, an unlocked library): HttpOnly, SameSite=Lax, and over
HTTPS also Secure, so the browser never sends them unencrypted.

The Secure one has a name of its own (__Host-<name>, which browsers only take over HTTPS, from this very
host). Under one name a login over HTTPS would stop one over plain HTTP at the same address: the browser
neither sends a Secure cookie there nor lets the page replace it.
"""

from starlette.requests import HTTPConnection, Request
from starlette.responses import Response

SECURE = "__Host-"


def over_https(request: Request) -> bool:
    """Whether the browser asked over HTTPS, also when a reverse proxy passes it on as plain HTTP. The page's own
    address (Origin, which browsers send with every change) says it best; else the proxy's X-Forwarded-Proto.
    Only for the asker's own cookies: whoever sends a wrong one only changes their own."""
    origin = request.headers.get("origin", "")
    if origin.startswith(("http://", "https://")):
        return origin.startswith("https://")
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return "https" in (proto, request.url.scheme)


def get_login_cookie(request: HTTPConnection, name: str) -> str | None:
    """The cookie's value: the HTTPS one, else the plain one (over HTTP, or from before there were two)."""
    return request.cookies.get(SECURE + name) or request.cookies.get(name)


def set_login_cookie(
    request: Request, response: Response, name: str, value: str | None, max_age: int | None = None
) -> None:
    """Set the cookie, or take it out (no value). Without max_age the browser forgets it when it closes."""
    https = over_https(request)
    if value:
        response.set_cookie(
            SECURE + name if https else name,
            value,
            max_age=max_age,
            path="/",
            httponly=True,
            samesite="lax",
            secure=https,
        )
    if https and not value:
        response.delete_cookie(SECURE + name, path="/", httponly=True, samesite="lax", secure=True)
    if https or not value:  # over HTTPS the plain one goes too: an old one would still be sent over HTTP
        response.delete_cookie(name, path="/", httponly=True, samesite="lax")
