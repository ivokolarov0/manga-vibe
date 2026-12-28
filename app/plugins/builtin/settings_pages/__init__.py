"""Settings' sections (built-in plugins, issue #208): Library folders, Display, Reader (with the Android
app's page), Metadata and Updates, each a `settings:<section>` job of a plugin of its own.

A section is a page in Settings' menu (settings_pages) and its markup (templates/views/settings-<section>.html),
which runs in Settings' component: `st` (the settings, as strings), `save(key)`, `rows` (SETTING_ROWS in
settings-parts.js) and the rest it uses. Its contract is the setting keys it changes: a replacement changes the same
ones (GET / PUT /api/settings), so the library and the reader keep reading them. Switched off, a section and
its menu entry are gone; the keys keep their values. Settings -> Plugins is the core's and can't be
replaced. See docs/PLUGINS.md, "Settings' sections".
"""

from app.plugins import Plugin, Screenshot
from app.plugins.sdk import N_

KEEP = "Draws a Settings page; connects to nothing"


class FoldersPage(Plugin):
    id = "settings-folders"
    name = "Settings: Library folders"
    category = ["appearance", "system"]
    version = "1.0"
    description = "Settings → Library folders: add and remove folders, scan, the path outside Docker. Built in."
    screenshots = [  # taken with demo/plugin_shots.py from screenshots-settings-folders.json
        Screenshot(
            "shots/folders.webp",
            N_("Settings → Library folders: add and remove folders, and scan them"),
            [{"x": 20.47, "y": 8.0, "w": 77.5, "h": 89.75}],
        ),
    ]
    permissions = [KEEP]
    provides = {"settings:library": 1}
    settings_pages = [
        {"key": "library", "label": N_("Library folders"), "icon": "folder", "order": 10, "category": "library"}
    ]


class DisplayPage(Plugin):
    id = "settings-display"
    name = "Settings: Display"
    category = ["appearance", "system"]
    version = "1.0"
    description = "Settings → Display: theme, cards, page width, the library's listing and titles. Built in."
    screenshots = [  # taken with demo/plugin_shots.py from screenshots-settings-display.json
        Screenshot(
            "shots/display.webp",
            N_("Settings → Display: the language, theme, cards, page width and the library's listing"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 85.5}],
        ),
    ]
    permissions = [KEEP]
    provides = {"settings:display": 1}
    settings_pages = [
        {
            "key": "display",
            "label": N_("Display"),
            "icon": "palette",
            "order": 20,
            "personal": True,
            "category": "preferences",
        }
    ]


class ReaderPage(Plugin):
    id = "settings-reader"
    name = "Settings: Reader"
    category = ["appearance", "reader"]
    version = "1.0"
    description = (
        "Settings → Reader: the reading mode, fit, taps, overlays, the page's look; and the Android app. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots-settings-reader.json
        Screenshot(
            "shots/reader.webp",
            N_("Settings → Reader: the reading mode, fit, taps, overlays and the page's look"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 85.5}],
        ),
    ]
    permissions = [KEEP]
    provides = {"settings:reader": 1}
    settings_pages = [
        {
            "key": "app",
            "label": N_("Android app"),
            "icon": "phone",
            "order": 25,
            "personal": True,
            "android": True,
            "category": "preferences",
        },
        {
            "key": "reader",
            "label": N_("Reader"),
            "icon": "book-open",
            "order": 30,
            "personal": True,
            "category": "preferences",
        },
    ]


class MetadataPage(Plugin):
    id = "settings-metadata"
    name = "Settings: Metadata"
    category = ["appearance", "metadata"]
    version = "1.0"
    description = "Settings → Metadata: the sources, automatic matching and its threshold. Built in."
    screenshots = [  # taken with demo/plugin_shots.py from screenshots-settings-metadata.json
        Screenshot(
            "shots/metadata.webp",
            N_("Settings → Metadata: the sources and their order, and automatic matching"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 81.84}],
        ),
    ]
    permissions = [KEEP]
    provides = {"settings:metadata": 1}
    settings_pages = [{"key": "metadata", "label": N_("Metadata"), "icon": "tag", "order": 40, "category": "library"}]


class UpdatesPage(Plugin):
    id = "settings-updates"
    name = "Settings: Updates"
    category = ["appearance", "system"]
    version = "1.0"
    description = "Settings → Updates: the running version, checking, installing and going back. Built in."
    screenshots = [  # taken with demo/plugin_shots.py from screenshots-settings-updates.json
        Screenshot(
            "shots/updates.webp",
            N_("Settings → Updates: the running version, checking, installing and going back"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 45.69}],
        ),
    ]
    permissions = [KEEP]
    provides = {"settings:updates": 1}
    settings_pages = [{"key": "updates", "label": N_("Updates"), "icon": "download", "order": 60, "category": "server"}]
