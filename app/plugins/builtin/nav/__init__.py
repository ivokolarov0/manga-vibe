"""The top bar (built-in plugin, issue #208): the `view:nav` job.

The logo, the search box, plugins' buttons (the topbar slot, e.g. the account menu), the Settings button
and the Library / Continue bar. Its markup is templates/views/nav.html. A top bar of one's own must keep
{{ settings_link() }}, the Settings button, or the built-in bar is drawn instead: Settings -> Plugins, where
a plugin is switched off, is always one tap away. See docs/PLUGINS.md, "The view:nav job".

Starts switched off since the redesign (issue #303): the sidebar (nav-sidebar) is the app's navigation;
pick this one in Settings → Plugins (Navigation: pick one).
"""

from app.plugins import Plugin, Screenshot
from app.plugins.sdk import N_


class Nav(Plugin):
    id = "nav"
    name = "Top bar"
    category = "appearance"
    version = "1.0"
    description = "The top bar with the search box and Settings, and the Library / Continue bar. Built in."
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/top-bar.webp",
            N_("The top bar: search and Settings, and the Library / Continue bar"),
            [{"x": 0.0, "y": 0.0, "w": 100.0, "h": 7.88}, {"x": 27.66, "y": 89.66, "w": 44.69, "h": 9.84}],
        ),
    ]
    permissions = ["Draws the top bar; connects to nothing"]
    provides = {"view:nav": 1}
    enabled_by_default = False  # the sidebar (nav-sidebar) is the default; this one is picked
