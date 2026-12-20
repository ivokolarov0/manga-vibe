"""Continue reading page (built-in plugin, issue #207): the `view:continue` job.

The series in progress, the last read first, each with the book and page to go on with. Its markup is
templates/views/continue.html, drawn from MangaVibe.continue. A plugin that replaces this one
(provides = {"view:continue": 1}) draws the page its own way. See docs/PLUGINS.md, "The view:continue job".
"""

from app.plugins import Plugin, Screenshot
from app.plugins.sdk import N_


class ContinuePage(Plugin):
    id = "continue-page"
    name = "Continue reading page"
    category = ["appearance", "library"]
    version = "1.0"
    description = (
        "The series in progress, the last read first. Built in; replace it with a plugin that "
        "draws the page its own way."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/continue.webp",
            N_("Continue reading: the series in progress, the last read first"),
            [{"x": 20.47, "y": 8.62, "w": 77.5, "h": 41.72}],
        ),
    ]
    permissions = ["Draws the Continue reading page; connects to nothing"]
    provides = {"view:continue": 1}
