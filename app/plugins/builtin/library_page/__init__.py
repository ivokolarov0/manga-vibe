"""Library page (built-in plugin, issue #207): the `view:library` job.

The library: the bar (the quick buttons, Filter, the sort, and a ⋯ menu with grid / list, the page size and
plugins' buttons), the filters that are on, the multi-select bar, the cards and the pages. Its markup is
templates/views/library.html; the data and every action are the app's, MangaVibe.library, and
libraryPage() (library_page.js) gives their names to the markup. A plugin that replaces this one
(provides = {"view:library": 1}) draws the page its own way, or extends this one:
{% extends "@library-page/views/library.html" %}. See docs/PLUGINS.md, "The view:library job".
"""

from pathlib import Path

from app.plugins import Plugin, Screenshot
from app.plugins.sdk import N_

HERE = Path(__file__).parent


class LibraryPage(Plugin):
    id = "library-page"
    name = "Library page"
    category = ["appearance", "library"]
    version = "1.0"
    description = (
        "The library: its buttons and filters, the cards, pages and multi-select. Built in; "
        "replace it with a plugin that draws the library its own way."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/library.webp",
            N_("The library: its buttons and filters, the cards and pages"),
            [{"x": 20.47, "y": 8.62, "w": 77.5, "h": 91.38}],
        ),
    ]
    permissions = ["Draws the library page; connects to nothing"]
    provides = {"view:library": 1}
    js = (HERE / "library_page.js").read_text(encoding="utf-8")
