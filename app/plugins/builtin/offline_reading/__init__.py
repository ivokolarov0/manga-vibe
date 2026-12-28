"""Offline reading (built-in plugin, issue #406): save books to the device and read them with no connection.

- Save a book (the list view's button), the next unread books of a series or all of it (the series page's
  Save for offline), or keep the next few unread of the series you're reading saved by themselves.
- Settings → Downloads (#/settings/downloads, everyone's own) lists what's saved on this device, how much
  space it takes and what's free, with Remove.
- With no connection the app opens anyway, on Downloads, and the reader reads the saved books. Progress made
  offline is kept and sent when the connection is back, only forward (only_forward), so nothing goes back.
  "No connection" is the server out of reach, also with the device online: away from home, the server down, or
  a reverse proxy's 502-504 in its place (#536).

How: a service worker (sw.js, served here with Service-Worker-Allowed: / so it covers the whole app) keeps a
copy of the page and its scripts, and answers from the saved books' copies (the "mv-offline" cache: each page
resized for this device's screen, the book's details and cover; offline.js saves them). Browsers only run a
service worker over HTTPS (or on localhost): over plain http the page says so and saves nothing. The Android
app opens a plain http server through an address on the phone itself, so there it works too (#538).

Saved books belong to the account that saved them: another account logging in on the device, or a book that
isn't readable any more (a locked library, deleted), removes them the next time the app is open online. This
is not a way to read from outside: reaching the server still needs your home network or a VPN.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

from app.plugins import Plugin, Screenshot
from app.plugins.sdk import N_, Route

HERE = Path(__file__).parent
ID = "offline-reading"
router = APIRouter(route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


@router.get("/sw.js")
def service_worker() -> Response:
    """The service worker: allowed to cover the whole app, never cached (a new version takes over at once)."""
    return Response(
        _read("sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


class OfflineReading(Plugin):
    id = ID
    category = "reader"
    per_library = True  # its buttons aren't there, and keepUp() (offline.js) saves none of its books
    name = "Offline reading"
    version = "1.0"
    description = (
        "Save books to this device and read them with no connection, e.g. on a flight; the reading "
        "done offline is sent when you're back. Needs the Android app, or MangaVibe opened over HTTPS. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/series-page.webp",
            N_("On a series' page: save books to this device, to read with no connection"),
            [{"x": 82.29, "y": 49.0, "w": 13.43, "h": 6.5}],
        ),
        Screenshot(
            "shots/downloads.webp",
            N_("Settings → Downloads: what's saved on this device, and the room it takes"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 34.16}],
        ),
    ]
    permissions = [
        "Keeps saved books in this browser's storage, for the account that saved them",
        "Adds a service worker so the app opens without a connection",
    ]
    router = router
    js = _read("offline.js")
    css = _read("offline.css")
    html = {
        "settings": _read("settings.html"),
        "series-actions": _read("series_action.html"),
        "book-row": _read("book_row.html"),
        "sheets": _read("save_dialog.html"),
    }
