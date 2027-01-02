"""Settings from environment variables (see SPEC section 9.3)."""

import os
import re
from pathlib import Path


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


DATA_DIR = Path(_env("DATA_DIR", "/data"))
LIBRARY_PATHS = [p.strip() for p in _env("LIBRARY_PATHS", "/manga").split(",") if p.strip()]
CACHE_MAX_GB = float(_env("CACHE_MAX_GB", "2"))
RESCAN_HOURS = float(_env("RESCAN_HOURS", "6"))
# app/scanner/watcher.py: "1" watches the library folders for changes (network shares and Docker
# Desktop's Windows folders, which don't report them, are checked every 30 seconds, less often when a
# check takes long), "poll" checks every folder that way, "0" leaves it to RESCAN_HOURS
WATCH_FOLDERS = _env("WATCH_FOLDERS", "1").lower()
WATCH_DELAY = float(_env("WATCH_DELAY", "10"))  # seconds without changes before a series is rescanned
START_WORKERS = _env("START_WORKERS", "1") == "1"  # tests turn background metadata off
# forgot a library's password: its name (or "all") removes the password on the next start
CLEAR_LIBRARY_PASSWORD = _env("CLEAR_LIBRARY_PASSWORD", "")
# names of this server that aren't an IP address or of the home network, e.g. manga.example.com behind a
# reverse proxy (app/guards.py, HostGuard); "*" takes any. Only matters without accounts
ALLOWED_HOSTS = {h.strip().lower().rstrip(".") for h in _env("ALLOWED_HOSTS", "").split(",") if h.strip()}
# websites that may show MangaVibe inside a page of theirs, e.g. a home dashboard at https://home.example.com
# (app/security_headers.py); "*" lets any. Only what fits in the header is taken: no spaces, quotes or semicolons
FRAME_SITES = [s for s in (x.strip() for x in _env("FRAME_SITES", "").split(",")) if re.fullmatch(r"[\w.:/*-]+", s)]

DB_PATH = DATA_DIR / "mangavibe.db"
COVERS_DIR = DATA_DIR / "covers"
CACHE_DIR = DATA_DIR / "cache"
THUMBS_DIR = CACHE_DIR / "thumbs"
PAGES_DIR = CACHE_DIR / "pages"
PLUGINS_DIR = DATA_DIR / "plugins"
PLUGIN_DATA_DIR = DATA_DIR / "plugin-data"  # ctx.data_dir: each plugin's files it can't get again (Plugin API 81)
CUSTOM_CSS = DATA_DIR / "custom.css"
TRANSLATIONS_DIR = DATA_DIR / "translations"  # the owner's own <lang>.po files (app/i18n.py, #508)

WEB_DIR = Path(__file__).parent / "web"
STATIC_DIR = WEB_DIR / "static"  # css/, js/, icons/, manifest.json

# auto-update (app/updater.py): the code comes from this repo's newest GitHub release; AUTO_UPDATE=0 turns it off
UPDATE_REPO = _env("UPDATE_REPO", "ivokolarov0/manga-vibe")
AUTO_UPDATE = _env("AUTO_UPDATE", "1") != "0"
# The desktop apps (Windows #365, Mac #375, Linux #376): desktop/launcher.py sets MANGAVIBE_INSTALL to
# its install folder, which takes the image's place: base/ holds the copies, launcher.py picks the
# code, app/ is the built-in code. Which platform's app it is comes from sys.platform (app/updater.py).
DESKTOP_INSTALL = Path(_env("MANGAVIBE_INSTALL", "")) if _env("MANGAVIBE_INSTALL", "") else None
if DESKTOP_INSTALL is not None:
    IMAGE_DIR = Path(_env("IMAGE_DIR", str(DESKTOP_INSTALL / "base")))
    ENTRYPOINT = DESKTOP_INSTALL / "launcher.py"
    BUILTIN_DIR = DESKTOP_INSTALL
else:
    IMAGE_DIR = Path(_env("IMAGE_DIR", "/opt/mangavibe/image"))  # copies of the files the image was built from
    ENTRYPOINT = Path(_env("ENTRYPOINT", "/entrypoint.sh"))
    BUILTIN_DIR = Path("/app")  # the code built into the image (docker/entrypoint.sh runs it without code/current)
