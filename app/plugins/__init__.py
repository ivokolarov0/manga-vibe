"""Plugin system.

A plugin is a Python file (or package folder) in /data/plugins. It defines one or
more subclasses of `Plugin`. MangaVibe loads them on startup.

What a plugin can do:
- metadata provider: implement search() and fetch() (used by matching, phase 2)
- extra fields:       declare `fields` and call ctx.set_field(series, key, value)
- scan hooks:         on_book_scanned() can change parsed values; on_series_scanned()
- custom actions:     declare `actions` and implement run_action()
- dropdowns:          declare `choices`, implement get_choice() and set_choice()
- styling:            set `css` to change how the app looks (see examples/plugins/sakura_theme.py)
- reading events:     on_book_started(), on_book_completed(), on_series_status_changed()
- the activity log:   activity.log() writes who did what; on_activity() hears every entry (Plugin API 29)
- settings:           declare `settings_fields`, `global_actions` (buttons in Settings) and status()
- web callback:       handle_web() answers GET /api/plugins/<id>/web/<path> (e.g. an OAuth login)
- permissions:        list what it uses in `permissions`; an update that adds one asks first
- page overlays:      set `overlay_label` and implement page_overlay() to draw boxes over reader pages
- page data:          ctx.set_page_data()/get_page_data() keep a value per page (e.g. a translation)
- series data:        ctx.set_series_data()/get_series_data() keep values per series, never shown
- books:              book_badges() labels books in the list; `book_actions` are buttons in the reader
- long work:          ctx.run_in_thread() runs a worker of the plugin's own; it checks ctx.should_stop()
- its own API:        set `router` (a FastAPI APIRouter): served at /api/plugins/<id>/api/...
- its own UI:         `js` runs in the web app; `html` puts markup into the page's slots (see app/plugins/web.py);
                      `pages` are pages of its own outside Settings, at #/p/<key> (Plugin API 66)
- the app's lists:    series_filter() narrows what a request sees; `middleware` guards every request;
                      reading_mode(), book_view(), metadata_sources(), metadata_order(), series_info(),
                      on_start(), can_switch_off(), folder hooks
- some libraries only: plugins_off() says which series a plugin leaves alone; `per_library` is what a plugin
                      says about itself (Plugin API 113)
- assistants (MCP):   `mcp_tools` and run_mcp_tool() add tools to the MCP server (the Remote control
                      plugin, github.com/ivokolarov0/manga-vibe-mcp);
                      find_user() says who a user id is, for a request that comes with a key (Plugin API 13)
- other books:        `reads` names book formats it has a reader for (e.g. "epub-text", light novels);
                      ctx.text_sections() lists a text book's sections (Plugin API 14)
- jobs:               `provides` names the parts of the app it does (and replaces), `requires` the ones
                      it needs another plugin to do (app/contracts, Plugin API 15)

Some of the app's own features are built-in plugins (app/plugins/builtin/), e.g. libraries and
offline reading, so the owner can switch them off and anyone can write a replacement.

Plugins get read-only access to books through `ctx`. They must never write to the
library; their data goes into the database. The one exception is the built-in Optimize plugin,
which replaces books with smaller ones when the owner asks (builtin/optimize/core.py).
See docs/PLUGINS.md and examples/plugins/.

The hooks' and Context's arguments are typed, so an editor (and pyright) knows what a plugin gets: a hook
that leaves its arguments untyped gets the ones of Plugin's version. Hook arguments are positional-only
(the `/`): the app always passes them in order, so a plugin may call them what it likes (`key` for
`action_key`).
"""

from __future__ import annotations

import importlib.util
import logging
import math
import queue
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app import activity, config  # activity: plugins log with `from app.plugins import activity` too
from app.i18n import N_
from app.i18n import forget as _forget_translations

if TYPE_CHECKING:  # types only: importing these here, while the app starts, would import half of it
    from fastapi import APIRouter
    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import InstrumentedAttribute, Query, Session
    from starlette.requests import Request

    from app.models import Book, Library, PluginPage, PluginSeriesData, Series
    from app.scanner.parser import Parsed
    from app.users import User

log = logging.getLogger("mangavibe.plugins")
API_VERSION = 128
# where a list shows, for place_filter() and visible_series(db, request, place) (Plugin API 116, #636): Continue
# reading (its page and Home's row), Home's other rows, the library page (its filters and search too), reading stats
PLACES = ("continue", "home", "library", "stats")
BUILTIN = Path(__file__).parent / "builtin"  # the plugins that come with the app


# built-in plugins that moved to a repo of their own: id -> its name and where to get it now. One with a `repo`,
# a `folder` and a `version` (the release's tag) is installed from there by itself after the update, for whoever
# had it on (plugin_sources.install_moved): that very release, which this MangaVibe was checked with, does and
# asks for what the built-in one did, so nobody has to approve it. Later releases are the owner's to install.
def _to_own_repo(name: str, repo: str, folder: str, version: str = "v1.0.0") -> dict[str, str]:
    return {"name": name, "url": f"https://github.com/{repo}", "repo": repo, "folder": folder, "version": version}


_EXT = "ivokolarov0/manga-vibe-ext-"
MOVED: dict[str, dict[str, str]] = {
    "mcp": {"name": "Remote control (MCP)", "url": "https://github.com/ivokolarov0/manga-vibe-mcp"},
    "random-manga": _to_own_repo("Random manga", f"{_EXT}random-manga", "random_manga"),
    "collections": _to_own_repo("Collections and reading lists", f"{_EXT}collections", "manga_collections"),
    "import-progress": _to_own_repo("Import reading", f"{_EXT}import-reading", "import_progress"),
    "new-books": _to_own_repo("New books", f"{_EXT}new-books", "new_books"),
    "anilist-recommendations": _to_own_repo("Recommendations", f"{_EXT}recommendations", "anilist_recommendations"),
    "reading-stats": _to_own_repo("Reading stats", f"{_EXT}reading-stats", "reading_stats"),
    "release-calendar": _to_own_repo("Release calendar", f"{_EXT}release-calendar", "release_calendar"),
    "saved-searches": _to_own_repo("Saved searches", f"{_EXT}saved-searches", "saved_searches"),
    "want-to-read": _to_own_repo("Want to read", f"{_EXT}want-to-read", "want_to_read"),
    # `job`: the exclusive job it was the default for once (NEW_DEFAULTS)
    "nav": {**_to_own_repo("Top bar", f"{_EXT}top-bar", "top_bar"), "job": "view:nav"},
}
ARRIVED_KEY = "plugins_moved_in"  # the setting: the moved plugins that were installed from their own repo once
# exclusive job -> the built-in plugin that became its default in a later version. Once, on the update, it
# takes the job over from the old built-in default, unless the owner picked a plugin for that job
# (jobs_chosen) or one they installed does it. The sidebar became the navigation (redesign, issue #303).
NEW_DEFAULTS = {"view:nav": "nav-sidebar"}

# Where a plugin is listed in Settings -> Plugins (Plugin.category), in the order shown there
CATEGORIES = {  # the labels are shown in the page's language (catLabel in settings.js)
    "metadata": N_("Metadata"),  # metadata providers (is_provider)
    "reader": N_("Reader"),  # draws on pages, buttons in the reader
    "library": N_("Library"),  # lists, series pages, fields and actions, libraries, searches
    "system": N_("System"),  # accounts, access, middleware, maintenance
    "appearance": N_("Appearance"),  # themes: CSS only
    "other": N_("Other"),
}


@dataclass
class FieldDef:
    key: str
    label: str
    # (value, label): how a value is shown, e.g. [("safe", N_("Safe"))]; others are shown as they are.
    # Used by a provider's extra_fields (Plugin API 43)
    options: list = field(default_factory=list)


@dataclass
class Action:
    key: str
    label: str
    confirm: str | None = None  # optional "Are you sure?" text
    options_label: str = ""  # what its dropdown picks, e.g. "Library" (action_options(), Plugin API 110)


@dataclass
class ActionOption:
    """One entry of the dropdown above a button of global_actions (action_options(), Plugin API 110, #638),
    e.g. a library. The texts are shown as they are: t() the ones that are yours. While this one is picked,
    `confirm` is asked instead of the button's own, and `button` is what the button (and the question's title)
    says instead of its label."""

    value: str
    label: str
    confirm: str | None = None
    button: str | None = None


@dataclass
class Choice:
    """A dropdown on the series page, e.g. a status on a tracker site. `options` is a list of
    (value, label); a value may be "". A plugin field with the same key is hidden while the
    dropdown shows, so the plugin can keep its value there."""

    key: str
    label: str
    options: list = field(default_factory=list)


@dataclass
class SettingDef:
    """A text box on the plugin's page (Settings -> Plugins -> the plugin), or a dropdown when `options` is given
    ([(value, label)]). The value lands in ctx.settings[key]; ctx.setting(key) falls back to
    `default` while nothing is saved."""

    key: str
    label: str
    help: str = ""
    secret: bool = False  # never sent back to the browser (shown as "saved")
    options: list = field(default_factory=list)
    default: str = ""


@dataclass
class OpenUrl:
    """Return this from an action or handle_web() to send the browser to `url`
    (for example a login page). `message` is shown as a toast first."""

    url: str
    message: str = ""


# What an action (run_action, set_choice, run_global_action, run_book_action) or handle_web() returns: a
# short message shown as a toast, OpenUrl to send the browser somewhere, or None for "Done"
type ActionResult = str | OpenUrl | None


@dataclass
class Box:
    """One box drawn over a reader page. x, y, w, h are fractions of the page (0 to 1), so they fit
    any page size and zoom. `title` is shown when the box is held or hovered (e.g. the original text);
    `cls` adds CSS classes, which the plugin's `css` can style."""

    x: float
    y: float
    w: float
    h: float
    text: str = ""
    title: str = ""
    cls: str = ""


@dataclass
class Overlay:
    """What page_overlay() returns. With `pending`, the reader asks again a few seconds later and
    shows `message` (e.g. "Translating…") meanwhile; `message` alone is a short status line
    (e.g. "PC offline"), shown over the page. `note` is a quiet line about the page (e.g.
    "Full context · Haruka, Taro"), shown in the reader's top bar only while the controls are open.
    `speech` is the page as plain text in reading order, for listening: the reader's "Read aloud" reads
    it, and screen readers get it. Without it, read aloud reads the boxes' text (plugin API 5)."""

    boxes: list = field(default_factory=list)  # [Box]
    pending: bool = False
    message: str = ""
    note: str = ""
    speech: str = ""


@dataclass
class McpTool:
    """A tool an assistant can use through the MCP server (the Remote control plugin), run by
    run_mcp_tool(). `params` is a JSON Schema "properties" object, e.g. {"name": {"type": "string",
    "description": "..."}}; `required` lists the ones that must be given. `admin`: only for people who
    may manage the app (it's left out of the list for the others). The tool is called
    `<plugin id>__<name>` (hyphens become _). Plugin API 13."""

    name: str
    description: str
    params: dict = field(default_factory=dict)
    required: list = field(default_factory=list)
    admin: bool = False


@dataclass
class HomeSection:
    """A row of the Home page (Plugin API 30, issue #291), filled by home_section(). kind "series": a
    carousel of series cards (home_section() returns Series rows, the newest first); "tiles": cards of the
    plugin's own, each a dict {id, title, subtitle, image, href} (e.g. the libraries). `title` is marked N_()
    and shown in the person's language. `see_all`: where "See all" goes (a #/ address, e.g. "#/library?sort=added"),
    "" for none. `shape` (tiles): "poster", as tall as a series card, or "wide", a 16:9 card with the
    title written across its picture (e.g. the libraries). Its id on the page and in the settings is
    "<plugin id>:<key>". `order`: where it comes by default (lower first; the app's own rows are 20, 30 and
    40, e.g. the libraries are 10: at the top); each person can move it in Settings → Display."""

    key: str
    title: str
    kind: str = "series"
    see_all: str = ""
    shape: str = "poster"
    order: int = 100


@dataclass
class Page:
    """A page of the plugin's own, outside Settings (Plugin API 66, issue #434): at #/p/<key>, full width, for
    something you read or use (a feed, a calendar, your lists) rather than a setting. Its markup is the
    plugin's `html["page:<key>"]`, shown while the page is open (`page === '<key>'` in it). `key`: lower-case
    letters, digits and hyphens, starting with a letter. `label` is marked N_() and shown in the person's
    language (the page's title, Settings' row). `icon`: a built-in icon's name or any character. `category`:
    the card of Settings' overview that lists it too (a row that opens #/p/<key>, so it's reachable on phones),
    one of web.SETTINGS_CATEGORIES; "" for none."""

    key: str
    label: str
    icon: str = ""
    category: str = ""


@dataclass
class Private:
    """Tables of the plugin's own that a backup copies empty unless the admin includes them (Plugin API 74,
    #481): something not everyone who sees a backup file should, like the activity log's addresses. `tables`:
    their names (letters, digits and _; never one of the app's own tables). `label` and `hint` (marked
    N_(), shown in the admin's language) are the Backup page's row, e.g. "Include the activity log". The
    app remembers the tables, so a backup leaves them out even after the plugin is gone."""

    tables: list[str]
    label: str
    hint: str = ""


@dataclass
class Screenshot:
    """A picture of what the plugin adds, on its page in Settings (Plugin API 84, issue #510). `image`: a
    PNG or WebP (under 1 MB) in the plugin's folder, e.g. "shots/series-page.png" (a single-file plugin has no
    folder: give its screenshots in its plugins.json entry instead). `caption` is marked N_() and shown in
    the person's language. `highlight`: the rectangles outlined over it, each {"x", "y", "w", "h"} in percent
    of the picture, e.g. [{"x": 62, "y": 18, "w": 20, "h": 6}]. At most 6 screenshots are shown."""

    image: str
    caption: str = ""
    highlight: list[dict] = field(default_factory=list)


@dataclass
class Candidate:
    """A search result from a metadata provider."""

    provider_id: str
    title: str
    url: str | None = None
    cover_url: str | None = None
    year: int | None = None
    format: str | None = None
    status: str | None = None
    other_titles: list = field(default_factory=list)
    data: dict = field(default_factory=dict)  # full metadata if the search already returned it
    pages: int | None = None  # how many it has, for a site of single works; Fix match shows it. Plugin API 122


class Plugin:
    id = ""  # unique, e.g. "translation-groups"
    name = ""  # shown in Settings
    version = "1.0"
    description = ""
    # Where Settings -> Plugins lists it: one of CATEGORIES, or a list whose first one is the main
    # category and the rest are shown as tags, e.g. ["reader", "library"]. Left empty, it's worked out
    # from what the plugin uses (categories_of). Plugin API 10
    category: str | list[str] = ""
    fields: list[FieldDef] = []
    actions: list[Action] = []
    choices: list[Choice] = []  # dropdowns on the series page
    is_provider = False  # True for metadata providers
    # a provider of general use, whose tags, links and missing fields may be put together with the other sources' by
    # themselves: a series matched elsewhere is looked up in it by title. Without it that only happens where the entry
    # is certain (another source names its id, or the owner adds it in Fix match), and a series matched with it is only
    # looked up elsewhere by title and author. API 120
    combines = False
    # a provider's "extra" keys the series page shows, with their label (the others are only kept). API 43;
    # any plugin's since API 75, for what it wrote with ctx.edit_metadata(series, {"extra": ...})
    extra_fields: list[FieldDef] = []
    url = ""  # optional: the site a provider gets its data from (shown in Settings)
    css = ""  # extra CSS for the web app (loaded after the built-in styles, so it wins)
    settings_fields: list[SettingDef] = []  # text boxes on the plugin's page in Settings -> Plugins
    global_actions: list[Action] = []  # buttons on the plugin's page (not tied to a series)
    repo = ""  # "owner/name" on GitHub: its releases update this plugin (see app/plugin_updates.py)
    # What the plugin uses, in short sentences, e.g. "Connects to api.myanimelist.net". Shown in
    # Settings. Not enforced (a plugin is Python); an update that adds one asks the owner first.
    permissions: list[str] = []
    overlay_label = ""  # e.g. "Translation": a reader toggle that draws page_overlay() over pages
    # buttons for the open book, in the reader's options. The plugin's `js` can do one's work in the
    # page instead of run_book_action(), with a "book-action" handler (e.g. open an editor; Plugin API 12)
    book_actions: list[Action] = []
    # --- its own API and UI (Plugin API 7, see app/plugins/web.py) ---
    router: APIRouter | None = None  # served at /api/plugins/<id>/api/<its paths>
    js = ""  # JavaScript run in the web app before it starts (window.MangaVibe is there)
    # slot name -> markup put into that slot of the page (web.SLOTS), or (markup, order): lower goes first
    # among the plugins in that slot, 50 when not given (Plugin API 11)
    html: dict[str, str | tuple[str, int]] = {}
    # False: starts switched off the first time it's seen (the owner switches it on), e.g. accounts
    enabled_by_default = True
    # an ASGI middleware class, middleware(app), put in front of every request while the plugin is on,
    # e.g. to refuse what a request may not see (Plugin API 8; app/plugins/web.py PluginMiddleware)
    middleware: Callable[[Any], Any] | None = None
    # lower runs first (outermost). Who is asking is known from 0 on (accounts), so guards that look at
    # the user (e.g. libraries' LockGuard) need a higher number; equal ones keep the plugins' order
    middleware_order = 100
    # tools for assistants, through the MCP server (the Remote control plugin), run by run_mcp_tool(). Plugin API 13
    mcp_tools: list[McpTool] = []
    # book formats this plugin has a reader for, e.g. ["epub-text"] (light novels): such a book opens in
    # the reader its `js` gives MangaVibe.registerReader() instead of the page reader (Plugin API 14)
    reads: list[str] = []
    # --- jobs (Plugin API 15, app/contracts): the parts of the app this plugin does, and replaces ---
    # job -> contract version, e.g. {"library-query": 1}. One plugin at a time does an exclusive job:
    # switching this one on switches the other off. A job or version this MangaVibe doesn't have stops
    # the plugin from running (Settings says why)
    provides: dict[str, int] = {}
    # jobs another switched-on plugin must do for this one to run, e.g. {"library-query": 1}
    requires: dict[str, int] = {}
    # pages it adds to Settings' menu while it runs (Plugin API 20), each a dict: key (the section,
    # #/settings/<key>), label, icon, order (Plugins is 50; lower comes first), personal (everyone sees it,
    # not only admins), android (only on Android phones), category (Plugin API 64: "preferences", "reading",
    # "library", "server" or "plugins", the card of #/settings it's on; "plugins" when it has none,
    # app/plugins/web.py SETTINGS_CATEGORIES). The section's markup is the plugin's own: a
    # settings:<section> view, or its html in the "settings" slot
    settings_pages: list[dict] = []
    # rows it adds to the Home page (Plugin API 30): HomeSection(key, title, kind, see_all), filled by
    # home_section(). Everyone can move and hide them in Settings → Display, like the app's own
    home_sections: list[HomeSection] = []
    # pages of its own outside Settings, at #/p/<key> (Plugin API 66): Page(key, label, icon, category), each
    # with its markup in html["page:<key>"]. Old #/settings/<key> addresses of the same key go there
    pages: list[Page] = []
    # tables of its own a backup copies empty unless the admin includes them (Plugin API 74): Private(tables,
    # label, hint), e.g. the activity log's
    private: Private | None = None
    # pictures of what it adds, with that part outlined, on its page in Settings (Plugin API 84):
    # Screenshot(image, caption, highlight), the images in the plugin's folder
    screenshots: list[Screenshot] = []
    # categories of its own for ctx.notify (Plugin API 85, #513), each a dict: key (a-z, 0-9, - and _), label
    # (marked N_()), icon (a built-in icon's name or any character); the inbox calls them "<plugin id>.<key>".
    # The app's own (updates, plugins, library, problems) are there for every plugin
    notification_categories: list[dict] = []
    # languages it adds to the app (Plugin API 94), by code, e.g. ["fr", "pt-BR"], each with every text of the
    # app in i18n/<code>.po next to its __init__.py (app/i18n.py). Without this, a plugin's .po files only
    # translate its own texts
    languages: list[str] = []
    # the query parameters its series_filter() reads that a person's own row on Home may keep (Plugin API 99,
    # #605), e.g. ["shelf"]: the row then shows only that. list_param() says what a value of one is
    list_params: list[str] = []
    # whether the owner can switch it off for some libraries (Settings → Libraries, Plugin API 113, #649). The app
    # itself keeps its buttons, badges, events and Home cards away from their series. True: its own queries,
    # pages and background work leave them out too (sdk.plugin_series). False: it's about the whole app, so there's
    # nothing to pick. None: worked out from what it uses (per_library_of), and Settings says what may still show
    per_library: bool | None = None
    # the places (PLACES) this plugin shows by itself and asks visible_series(db, request, place) for (Plugin API 116,
    # #636), e.g. ["stats"] for reading stats. The owner has a switch for stats of its own, so a library kept away
    # from plugins still tells such a plugin what's read, and it leaves the library out of what it shows
    places: list[str] = []

    # --- assistants (MCP, Plugin API 13)---------------------------------------------
    def run_mcp_tool(self, ctx: Context, name: str, args: dict, /) -> Any:
        """Run one of `mcp_tools` for an assistant, as the person whose key it uses (users.current()).
        Return text, or anything JSON can hold; raise (e.g. HTTPException or ValueError) to report an
        error to the assistant."""
        return "Not implemented"

    def find_user(self, ctx: Context, user_id: int, /) -> User | None:
        """Who user `user_id` is (a users.User), or None if there is no such user any more. Asked for a
        request that comes with a key instead of a login (the MCP server): the accounts plugin answers.
        Without any plugin answering, only the owner (id 1) exists."""
        return None

    def list_users(self, ctx: Context, /) -> list[User]:
        """Every account there is, as users.User (id, name, can_manage), for work done for each person
        (a digest, a sync for everyone). Answered by the accounts plugin, like find_user(); [] before its
        first account is made. Without any plugin answering, only the owner. Plugin API 73."""
        return []

    # --- shaping the app's lists and pages (Plugin API 8): how features like libraries plug in ---
    def series_filter(self, ctx: Context, request: Request, /) -> list:
        """SQL conditions on models.Series for what this request may see in every list and count (the
        grid, tags, Continue reading, Needs attention, folder counts, multi-select). Read your own query
        parameters from `request.query_params` (e.g. shelf=3). Raise HTTPException to refuse. Not called
        inside try/except: if it fails, the request fails, so nothing is shown by mistake. Fast: it runs
        for every list. Also asked for someone outside a request (visible_series_for, Plugin API 72): then
        users.current() is that person and `request` is background_request(), with no cookies or query
        (request.scope.get(BACKGROUND) is True), so hide anything only a browser's request can unlock."""
        return []

    def place_filter(self, ctx: Context, request: Request, place: str, /) -> list:
        """SQL conditions on models.Series for one place, on top of series_filter(): what this request may see but
        that place leaves out, e.g. an unlocked library that stays out of Continue reading. `place` is one of
        PLACES. A list that isn't one of them (Needs attention, a dialog) doesn't ask. Not caught and fast, as
        series_filter(), and also asked outside a request. Plugin API 116."""
        return []

    def list_param(self, ctx: Context, request: Request, key: str, value: str, /) -> str:
        """What a value of one of `list_params` stands for, for the person asking, e.g. shelf=3 -> "Comics"
        (Settings shows it with a row's filters). "" when it narrows nothing: a new row doesn't keep it. Raise
        ValueError with a text for people when it can't be shown (gone, locked): the row is left out of Home
        and Settings says why. Plugin API 99."""
        return value

    def series_info(self, ctx: Context, series: Series, /) -> dict | None:
        """Extra data for the series page, as `plugin_data[<plugin id>]` in GET /api/series/<id>."""
        return None

    def reading_mode(self, ctx: Context, series: Series, /) -> tuple[str, str] | None:
        """A default reading mode for a series that has none of its own: (mode, why), e.g.
        ("vertical", "the mode of Webtoons"). mode is paged or vertical; None: no opinion."""
        return None

    def book_view(self, ctx: Context, series: Series, /) -> str | None:
        """How a series' page shows its books for someone who picked no view for it: "grid", "list", "shelf" or
        "pages" (every page as a small picture), e.g. its library's. None: no opinion (the person's Settings →
        Display). The first plugin with an answer wins. Plugin API 124."""
        return None

    def metadata_sources(self, ctx: Context, series: Series, /) -> list[str] | None:
        """The metadata sources (provider plugin ids) the app may search for a series by itself, e.g.
        ["mangaupdates"]; the order they're tried in is metadata_order()'s, not this list's. []: none, it isn't
        looked up; None: no opinion (all of them). The first plugin with an answer wins. What the owner matches
        by hand isn't limited. Fast: asked for each series without a match after a scan. Plugin API 107."""
        return None

    def metadata_order(self, ctx: Context, series: Series, /) -> list[str] | None:
        """The order a series' metadata sources (provider plugin ids) are tried in, the main one first, e.g.
        ["mangaupdates", "anilist"]. Only the order: which are used is metadata_sources()'s, and an id that
        isn't used, or isn't installed, does nothing. The ones left out go after these, in the order of
        Settings → Metadata. None: no opinion (that order). The first plugin with an answer wins. Fast, as
        metadata_sources(). Plugin API 112."""
        return None

    def plugins_off(self, ctx: Context, /) -> dict[str, ColumnElement[bool]]:
        """The series some plugins leave alone: {plugin id: an SQL condition on models.Series, true for the ones
        it's off for}, e.g. a library's (the Libraries plugin). Every answer counts, and so does an id that isn't
        installed (it's left out), but a plugin that can't be limited (per_library_of) is on everywhere.
        Fast: asked for each series page, event and list of cards. Plugin API 113."""
        return {}

    def attention_part(self, ctx: Context, /) -> ColumnElement | InstrumentedAttribute | None:
        """Splits Settings → Needs attention in parts (the Libraries plugin: a tab for each library): an SQL
        expression on models.Series, the part a series is in (an id or a short name, NULL for none). GET
        /api/attention then counts each part's rows (`parts`) and gives only one's with part=. Draw the tabs in the
        attention-tabs slot. None: not split. The first plugin with an answer wins. Not caught, as in
        series_filter(). Plugin API 114."""
        return None

    def book_neighbours(self, ctx: Context, book: Book, request: Request, /) -> dict | None:
        """The books before and after `book` when it's read some other way than its series' order (Plugin
        API 59, e.g. a reading list: the reader opened with #/read/<id>?list=5, so request.query_params
        has list=5; the request also says what may be seen, for series_conditions()). Return None (no
        opinion: the series' order), or a dict: prev, next (Book rows or None: the start or end; only ones
        this request may see), keep (the query the reader keeps on the next and previous book's address,
        e.g. "list=5") and label (what the reader says it follows, e.g. "the reading list Monogatari").
        The first plugin with an answer wins."""
        return None

    def home_section(self, ctx: Context, request: Request, key: str, limit: int, /) -> list:
        """What one of `home_sections` shows to the person asking (users.current()), at most `limit`: Series
        rows for a "series" section (the app leaves out what this request may not see, and draws the
        cards), dicts {id, title, subtitle, image, href} for "tiles". [] hides the row. A failure is
        logged and hides the row; keep it fast (GET /api/home asks every row at once). Plugin API 30."""
        return []

    def on_start(self, ctx: Context, /) -> None:
        """The plugin starts working: at app start, after Reload plugins and when switched on."""

    def can_switch_off(self, ctx: Context, /) -> str | None:
        """Why the plugin can't be switched off right now (shown to the owner), or None."""
        return None

    def on_folders_changed(self, ctx: Context, /) -> None:
        """A library folder was added (at start too, for the LIBRARY_PATHS folders)."""

    def on_folder_removed(self, ctx: Context, folder: Library, /) -> None:
        """A library folder was just removed (flushed, not committed): clean up what was made for it."""

    # --- scan hooks -------------------------------------------------------
    def on_book_scanned(self, ctx: Context, book: Book, parsed: Parsed, /) -> None:
        """Called for each new/changed book. May change `parsed` (volume, chapter,
        chapter_end, extra, extra_index, version) to fix ordering."""

    def on_series_scanned(self, ctx: Context, series: Series, books: list[Book], /) -> None:
        """Called after a series was scanned and ordered."""

    def on_series_deleted(self, ctx: Context, series: Series, /) -> None:
        """The owner is deleting this series (its folder and everything about it). Called just
        before, so the series, its books and the plugin's own data for it can still be read.
        Plugin API 6. Also for a series that became part of another one, after on_series_merged()."""

    def on_series_merged(self, ctx: Context, series: Series, into: Series, /) -> None:
        """The owner put several series in one folder: `series` becomes part of `into` and goes. Called for each
        one that goes, while both and their books are still as they were: give `into` what your own tables have
        about `series` (ctx's series data and fields move by themselves, where `into` has none). The books keep
        their ids. Called in the app's own database session before the commit, for every loaded plugin, switched
        off too (it may still have data about it). Don't commit: it's in a savepoint of its own, undone if the
        hook raises. A table may not be there yet: check with sdk.has_table(). Plugin API 126."""

    def on_book_deleted(self, ctx: Context, book: Book, series: Series, /) -> None:
        """The owner deleted this book's file, and the series stays: delete what your own tables have about the
        book (ctx's page data goes by itself). Called once for each book, when its file is gone but its row, and
        what you have for it, can still be read. Not when the whole series is deleted (on_series_deleted), nor for
        a file that disappeared by itself. Called in the app's own database session before the commit, for every
        loaded plugin, switched off too. Don't commit: it's in a savepoint of its own, undone if the hook raises.
        A table may not be there yet: check with sdk.has_table(). on_series_scanned comes after it. Plugin API
        128."""

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        """An account was removed: delete its rows in the plugin's own tables (a person's lists, stats,
        sync state). Called in the same database session as the app's own clean-up, before the commit,
        and for every loaded plugin, switched off too (it may still have their data). Don't commit: it's
        in a savepoint of its own, undone if the hook raises. A table may not be there yet (the plugin
        never ran): check with sdk.has_table(). Plugin API 71."""

    # --- reading events ---------------------------------------------------
    # Called in the background after the change is saved, one event at a time, so a slow
    # website never slows the reader. Only changes made by the owner fire them (reading,
    # the Read/Unread buttons, picking a status), not scans and not other plugins.
    def on_book_started(self, ctx: Context, book: Book, series: Series, /) -> None:
        """The owner opened a book for the first time (or again after marking it unread)."""

    def on_book_completed(self, ctx: Context, book: Book, series: Series, /) -> None:
        """A book became read: its last page was reached or it was marked read."""

    def on_series_status_changed(self, ctx: Context, series: Series, old: str, new: str, /) -> None:
        """The series' reading status changed. Values: unread, reading, completed,
        plan_to_read, on_hold, dropped. `series.publication_status` says whether it has ended."""

    # --- reading, page by page (Plugin API 58, issue #394) --------------------
    def on_page_read(self, ctx: Context, event: dict, /) -> None:
        """Someone's reader showed a page (it saved their place): every account, not only the owner's.
        `event` is a dict: at (UTC, ISO: when it happened, not when this runs), user_id, book_id,
        series_id, page (from 0), previous (the page saved before, or None: the book was new to them),
        pages (the book's), completed (true when this made the book read), kind ("volume" or "chapter":
        what the book is). Only the reader's saves, not the Read / Unread buttons. In the background, in
        order, like the reading events. For stats: the Reading stats plugin keeps sessions from these."""

    def on_bookmark_changed(self, ctx: Context, event: dict, /) -> None:
        """Someone marked a page, changed a bookmark's note or took a bookmark away (Plugin API 78, #485):
        every account, like on_page_read. `event` is a dict: at (UTC, ISO; an added one's created_at), user_id,
        book_id, series_id, page (from 0), note (its text now; the one taken away for "removed"), action
        ("added", "changed" or "removed"). In the background, in the order they were saved. Not for bookmarks
        that go with their book or account, nor for a backup's import, which replaces them all (on_start runs
        again after it: read Bookmark then to start over)."""

    def on_scan_finished(self, ctx: Context, summary: dict, /) -> None:
        """A scan that ran ended (Plugin API 79, #486), whether it changed something or not, in the background
        after it's saved; one that couldn't start (busy, the share not mounted) sends nothing. `summary` is a
        dict: at (UTC, ISO), kind and library_id (the Library, a folder; None: every one), and by kind: "full"
        (a scan of every folder or one: ok (False: it failed halfway, the counts are partial), new_series,
        new_books, changed_books, missing_series, missing_books, errors, series, seconds), "series" (one
        series read again, Rescan or sdk.rescan_series: series_id, removed, books, errors) or "folder" (one
        series folder after its files changed, the folder watcher or sdk.scan_folder: folder, new_series)."""

    # --- new books (Plugin API 61, issue #395) ---------------------------------
    def on_books_added(self, ctx: Context, event: dict, /) -> None:
        """A scan (or a folder change the watcher saw) added books: once per scan, after it's saved.
        `event` is a dict: at (UTC, ISO) and books: [{book, series, new_series}] (ids; new_series: the book
        came with a series new to the library). Only news: the new books of series that were here
        before, and new series in libraries that had series before; a new library's first scan sends
        nothing. In the background, in order. The New books plugin keeps a feed and sends notifications."""

    # --- the activity log (Plugin API 29, issue #279) ------------------------
    def on_activity(self, ctx: Context, entry: dict, /) -> None:
        """Someone (or the app itself) did something an admin may want to know: activity.log() was
        called. `entry` is a dict: at (UTC, ISO), user_id (None: System, the app's own background
        work; 0: not logged in), user_name, ip, via ("key": a request that came with a key), kind
        (e.g. "series.deleted"), group, summary, target ([type, id] or None), details. Runs in the
        background, in order, like the reading events; every entry, whoever's it is."""

    # --- custom actions ---------------------------------------------------
    def run_action(self, ctx: Context, action_key: str, series: Series, /) -> ActionResult:
        """Run a button action on the series page. Return a short message, or OpenUrl."""
        return "Not implemented"

    def action_progress(self, ctx: Context, series: Series, /) -> dict[str, str]:
        """For `actions` that go on in the background after run_action() returned: {action key: what its button
        says meanwhile}, e.g. {"sync": t("Syncing… {n} of {total}", n=3, total=12)}, in the language of the person
        asking. That button shows it with a spinner and can't be pressed; one that's left out is as usual. Asked
        for with the series page and every 3 seconds while it's open, so keep it fast. Plugin API 110."""
        return {}

    # --- dropdowns on the series page --------------------------------------
    def get_choice(self, ctx: Context, key: str, series: Series, /) -> str | bool | None:
        """The selected value of dropdown `key` for this series: one of its option values,
        None when it isn't known yet, or False to hide the dropdown for this series.
        Called each time the series page opens, so keep it fast (no website calls).
        By default it's the plugin field with the same key."""
        return ctx.get_field(series, key)

    def set_choice(self, ctx: Context, key: str, series: Series, value: str, /) -> ActionResult:
        """The owner picked `value` (always one of the option values). Return a short message,
        or OpenUrl. Raise or return an error message if it couldn't be done."""
        return "Not implemented"

    def run_global_action(self, ctx: Context, action_key: str, /) -> ActionResult:
        """Run a button from the plugin's page in Settings. Return a short message, or OpenUrl.
        For long work, start it with ctx.run_in_background() and return right away. With action_options(),
        ctx.option is the one picked."""
        return "Not implemented"

    def action_options(self, ctx: Context, action_key: str, /) -> list[ActionOption]:
        """The dropdown for a button of `global_actions`, e.g. which library to do: a row above the buttons, named
        by the Action's options_label. The first one is picked at
        first. [] for none. Asked for with the plugin's page, and again when the button is pressed: run_global_action()
        gets one of these values in ctx.option, or "" when the request had none. Plugin API 110."""
        return []

    # --- settings page ------------------------------------------------------
    def setting_defs(self, /) -> list[SettingDef]:
        """The plugin's settings, asked for each time the app needs them (its page, saving, a default):
        `settings_fields`. Override it for settings worked out anew each time, e.g. a dropdown of the
        library folders. Plugin API 70; MangaVibe before that reads `settings_fields` itself."""
        return list(self.settings_fields)

    def status(self, ctx: Context, /) -> str:
        """A short line shown under the plugin in Settings, e.g. "Connected as Ivo"."""
        return ""

    # --- web callback -------------------------------------------------------
    def handle_web(self, ctx: Context, path: str, params: dict[str, str], /) -> ActionResult:
        """Answer GET /api/plugins/<id>/web/<path> (ctx.web_url(path) builds the full address).
        `params` is a dict of the query string. Return a message (shown on a small page with a
        link back to the app) or OpenUrl to redirect."""
        return None

    # --- reader pages and books ---------------------------------------------
    def page_overlay(self, ctx: Context, book: Book, page: int, /) -> Overlay | None:
        """Boxes to draw over page `page` (0-based) of `book`, asked for while the owner reads it
        with the plugin's overlay switched on. Return an Overlay, or None for nothing. Called as
        pages are shown, so keep it fast: read what was saved (ctx.get_page_data), and do slow work
        in a thread (ctx.run_in_thread) while returning Overlay(pending=True)."""
        return None

    def book_badges(self, ctx: Context, books: list[Book], /) -> dict[int, str]:
        """Short labels for the books in a series list, e.g. {12: "Translated", 13: "4/20"}.
        Called once for the whole list; keep it fast (no website calls)."""
        return {}

    def run_book_action(self, ctx: Context, action_key: str, book: Book, /) -> ActionResult:
        """Run a button from `book_actions` for the book open in the reader. Return a short
        message, or OpenUrl."""
        return "Not implemented"

    # --- metadata provider (phase 2) --------------------------------------
    def search(self, ctx: Context, query: str, year: int | None = None, /) -> list[Candidate]:
        return []

    def fetch(self, ctx: Context, provider_id: str, /) -> dict:
        """Return a dict of series fields (title_english, description, ...)."""
        return {}

    def id_from_url(self, url: str, /) -> str | None:
        """The provider's id for a link to one of its series pages (e.g. https://anilist.co/manga/30002 ->
        "30002"), or None: not a link of this site. Matching with a pasted link asks it. Plugin API 67."""
        return None


def implements(plugin: Plugin, hook: str) -> bool:
    """True when the plugin overrides `hook` (the base class versions do nothing)."""
    fn = getattr(plugin, hook, None)
    return fn is not None and getattr(fn, "__func__", None) is not getattr(Plugin, hook, None)


# what a plugin can set besides css; a plugin with css and none of these is a theme
_FEATURES = (
    "fields",
    "actions",
    "choices",
    "settings_fields",
    "global_actions",
    "book_actions",
    "overlay_label",
    "router",
    "js",
    "html",
    "middleware",
    "is_provider",
    "mcp_tools",
    "reads",
    "provides",
    "home_sections",
    "pages",
    "private",
)
# the hooks that do something, so a theme overriding one isn't only a theme. status() only shows a line,
# and search()/fetch()/id_from_url() count only for providers (is_provider is in _FEATURES)
_HOOKS = tuple(
    k
    for k, v in vars(Plugin).items()
    if callable(v) and not k.startswith("_") and k not in ("status", "search", "fetch", "id_from_url")
)


def categories_of(plugin: Plugin) -> list[str]:
    """The plugin's categories, main one first: what it says (unknown names are dropped), else worked
    out from what it uses: a provider is metadata, an overlay or reader buttons are reader, only css
    is appearance, anything else is other."""
    said = plugin.category
    said = [said] if isinstance(said, str) else list(said or [])
    found = list(dict.fromkeys(c.strip().lower() for c in said if isinstance(c, str) and c.strip()))
    known = [c for c in found if c in CATEGORIES]
    if known:
        return known
    if found:
        log.warning("Plugin %s: unknown category %s (one of %s)", plugin.id, found, ", ".join(CATEGORIES))
    if plugin.is_provider:
        return ["metadata"]
    if plugin.overlay_label or plugin.book_actions or plugin.reads:
        return ["reader"]
    if plugin.css and not any(getattr(plugin, k) for k in _FEATURES) and not any(implements(plugin, h) for h in _HOOKS):
        return ["appearance"]
    return ["other"]


# what a plugin does with one series or book, which the app keeps away from the libraries it's off for (#649)
SERIES_SLOTS = (  # of web.SLOTS
    "series-edit",
    "series-actions",
    "series-menu",
    "series-panels",
    "series-end",
    "book-row",
    "card-badges",
)
_SERIES_PARTS = ("fields", "actions", "choices", "extra_fields", "book_actions", "overlay_label")
_SERIES_HOOKS = (
    "series_info",
    "reading_mode",
    "book_view",
    "metadata_sources",
    "metadata_order",
    "book_neighbours",
    "book_badges",
    "on_book_scanned",
    "on_series_scanned",
    "on_book_started",
    "on_book_completed",
    "on_series_status_changed",
    "on_page_read",
    "on_bookmark_changed",
    "on_books_added",
)
# what a plugin does by itself, where only its own code can leave series out
_OWN_PARTS = ("router", "js", "global_actions", "mcp_tools", "pages", "settings_pages", "middleware")
_OWN_HOOKS = ("on_start", "on_scan_finished", "on_activity", "series_filter", "handle_web")


def places_of(plugin: Plugin) -> list[str]:
    """Plugin.places, only what's one of PLACES: a plugin from before Plugin API 116 may use the name for something
    of its own, and that mustn't stop the others."""
    found: object = plugin.places
    return [x for x in PLACES if x in found] if isinstance(found, (list, tuple, set, frozenset)) else []


def per_library_of(plugin: Plugin) -> str:
    """Whether the plugin can be switched off for some libraries (Plugin.per_library, #649): "" no, "full" it then
    leaves their series alone everywhere, "partly" the app keeps it away from them, but its own pages, lists and
    background work may not (it doesn't say, e.g. it's from before Plugin API 113)."""
    # sources have their own list per library, and a language is for the whole page
    if plugin.is_provider or plugin.languages or plugin.per_library is False:
        return ""
    if plugin.per_library:
        return "full"
    if plugin.provides:  # a part of the app (the library page, the parser): there for every library
        return ""
    rows = [getattr(s, "kind", "") for s in plugin.home_sections or []]
    if not (
        any(getattr(plugin, k) for k in _SERIES_PARTS)
        or any(implements(plugin, h) for h in _SERIES_HOOKS)
        or any(slot in SERIES_SLOTS for slot in plugin.html)
        or "series" in rows
    ):
        return ""
    own = (
        any(getattr(plugin, k) for k in _OWN_PARTS)
        or any(slot not in SERIES_SLOTS for slot in plugin.html)
        or any(implements(plugin, h) for h in _OWN_HOOKS)
        or "tiles" in rows
    )
    return "partly" if own else "full"


class Context:
    """What plugins may use. Read-only for library files."""

    def __init__(self, plugin: Plugin, db: Session) -> None:
        from app.metadata import http

        self.plugin = plugin
        self.db = db
        self.log = logging.getLogger(f"mangavibe.plugin.{plugin.id}")
        self.http = http  # http.request/get_json/...: throttled, retries; raises http.ProviderError
        self.option = ""  # in run_global_action(): what was picked in the button's dropdown (action_options())

    def web_url(self, path: str = "") -> str:
        """Full address of this plugin's handle_web() page as the browser reaches the app
        (taken from the last request), e.g. for an OAuth redirect address."""
        return f"{manager.base_url}/api/plugins/{self.plugin.id}/web/{path.lstrip('/')}"

    @property
    def cache_dir(self) -> Path:
        """A folder of the plugin's own for files it can get again (e.g. pictures it downloaded):
        <data folder>/cache/plugins/<plugin id>, made on first use. Plugin API 26."""
        path = config.CACHE_DIR / "plugins" / self.plugin.id
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def data_dir(self) -> Path:
        """A folder of the plugin's own for files it can't get again (a model, an export to download later, a
        database file of its own): <data folder>/plugin-data/<plugin id>, made on first use. Unlike cache_dir,
        nothing ever clears it, and it's kept when the plugin is updated or uninstalled (like its settings), for
        when it's installed again. Not in a backup (it could be big): Settings → Backup says so. A backup's
        import keeps it while the database becomes the file's, so ids kept here may mean other series then:
        on_start runs again after an import, check there. Plugin API 81."""
        path = config.PLUGIN_DATA_DIR / self.plugin.id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def notify(
        self,
        category: str,
        title: str | tuple[str, str],
        body: str = "",
        link: str = "",
        to: str | int = "admins",
        key: str | None = None,
        values: dict | None = None,
    ) -> int:
        """Put a notification in people's inboxes (Plugin API 85, #513); how many it reached (since Plugin API 89 not
        who muted the category: it may be 0). `category`: one of
        the app's (updates, plugins, library, problems) or a key of the plugin's notification_categories. `title`
        and `body`: English texts marked N_() with {name} placeholders that `values` fills in, shown in each
        person's language; a title Nn_(singular, plural) takes its form from values["n"]. `link`: where clicking
        it goes, "#/series/3" or a web page. `to`: "admins", "all" or a user id. `key`: sending again with the
        same key replaces that person's earlier one (unread again) instead of adding another. Not committed
        (a hook's session is; from a thread of the plugin's own, commit ctx.db). ValueError for a category, link
        or recipient it doesn't know (an id no account has, accounts it can't list), and for a title (200), body
        (2000) or key (200) that's too long."""
        from app import notifications

        return notifications.send(self.db, category, title, body, link, to, key, values, plugin=self.plugin)

    def run_in_background(self, fn: Callable[..., object], *args: object) -> None:
        """Run fn(ctx, *args) later on the plugin worker, with its own database session that
        is committed afterwards. Pass ids, not database rows."""
        manager.submit(self.plugin, fn, args)

    # reading status: what the app shows (manual choice, else worked out from progress)
    def reading_direction(self, series: Series) -> str:
        """paged or vertical (webtoons): the way the reader shows the series (its own setting, its
        library's default, then Settings → Reader). Paged always turns forward to the right. Plugin API 5."""
        from app.direction import reading_direction

        return reading_direction(self.db, series)[0]

    def reading_status(self, series: Series) -> str:
        from app.api.common import derived_status, series_counts

        return derived_status(series, series_counts(self.db, [series.id])[series.id])

    def set_reading_status(self, series: Series, status: str | None) -> None:
        """Set the series' status by hand (None = work it out from progress again).
        Does not fire on_series_status_changed, so a sync can't loop back to itself."""
        from app.api.common import READING_STATUSES

        if status is not None and status not in READING_STATUSES:
            raise ValueError(f"unknown reading status {status!r}")
        series.reading_status = status

    # settings stored in the DB under "plugin:<id>"
    @property
    def settings(self) -> dict[str, Any]:
        from app.db import get_setting

        return get_setting(self.db, f"plugin:{self.plugin.id}", {}) or {}

    def setting(self, key: str) -> Any:
        """One saved setting, or its SettingDef default while nothing is saved."""
        value = self.settings.get(key)
        if value in (None, ""):
            value = next((f.default for f in self.plugin.setting_defs() if f.key == key), None)
        return value

    def save_settings(self, values: dict[str, Any]) -> None:
        from app.db import set_setting

        set_setting(self.db, f"plugin:{self.plugin.id}", values)

    # each person's own values of the plugin, e.g. their token for a sync (Plugin API 83, #490): one dict per
    # person, under a key of its own (not ctx.settings, the plugin's settings for everyone); gone with the account
    def user_settings(self, user_id: int | None = None) -> dict[str, Any]:
        """This person's own values of the plugin (the current user's when not given), {} when none."""
        from app import users
        from app.db import get_setting

        uid = users.current_id() if user_id is None else user_id
        found = get_setting(self.db, users.personal_key_for(uid, f"plugin-personal:{self.plugin.id}"), {})
        return dict(found) if isinstance(found, dict) else {}

    def save_user_settings(self, values: dict[str, Any], user_id: int | None = None) -> None:
        """Replace this person's own values of the plugin with `values`, all of them, as save_settings does
        (the current user's when not given). Not committed."""
        from app import users
        from app.db import set_setting

        uid = users.current_id() if user_id is None else user_id
        set_setting(self.db, users.personal_key_for(uid, f"plugin-personal:{self.plugin.id}"), dict(values))

    def set_field(self, series: Series, key: str, value: Any) -> None:
        from app.models import PluginField

        labels = {f.key: f.label for f in self.plugin.fields}
        row = self.db.query(PluginField).filter_by(series_id=series.id, plugin=self.plugin.id, key=key).one_or_none()
        if value is None:
            if row:
                self.db.delete(row)
            return
        if row is None:
            row = PluginField(series_id=series.id, plugin=self.plugin.id, key=key)
            self.db.add(row)
        row.label = labels.get(key, key)
        row.value = value

    def edit_metadata(self, series: Series, fields: dict[str, Any]) -> dict[str, list[str]]:
        """Change a series' metadata the way the Edit dialog does (Plugin API 75, #482), for a plugin that isn't
        a metadata provider: title_english, title_romaji, title_native, synonyms, description,
        publication_status, start_year, format, country_of_origin, volumes_total, chapters_total,
        average_score, authors ([{"name", "role"}]), genres, tags (names), links ([{"site", "url"}]), and
        extra ({key: JSON value}: replaces what this plugin gave before; the series page shows the keys its
        extra_fields label). A field the owner locked is never changed, and it locks nothing itself: the next
        metadata refresh may write over what it set. Not committed; metadata.changed is logged, with the
        plugin, when it is. Returns {"changed": [fields], "locked": [fields left alone]}; a field it doesn't
        know or a value the Edit dialog wouldn't take raises ValueError, before anything changes."""
        from app.api.edit import edit_for_plugin

        return edit_for_plugin(self.db, series, fields, self.plugin.id)

    # --- matching a series to a metadata provider (Plugin API 77, #484): what Fix match does -----------
    # Each asks the provider over the network (seconds): call them from ctx.run_in_thread (a long job: it
    # doesn't hold up the other plugins' events) passing ids, with ctx.db.commit() after each series (a
    # write waiting on the network holds the database for everyone else), never from a page's request.
    # A provider that can't be reached raises sdk.http.ProviderError (and is left alone for a while, as
    # Fix match does), a provider or id that doesn't exist ValueError. Not committed; the activity log says
    # what happened, with the plugin, once the session commits, and a rollback puts the poster files back.
    def search_metadata(self, series: Series, provider: str, query: str | None = None) -> list[dict]:
        """A provider's candidates for the series, best first, as Fix match lists them: {provider, provider_id,
        title, other_titles, year, format, status, url, cover_url, score}. `query`: the folder name's search
        (the owner's replacements, then sdk.clean_query) when not given."""
        from app.metadata import names, service

        q = (query or "").strip() or names.search_name(self.db, series.folder_name)[0]
        try:
            return service.search(self.db, series, provider, q)
        except service.http.ProviderError as e:
            service._mark_down(service.provider(provider), e)
            raise

    def match(
        self, series: Series, provider: str | None = None, provider_id: str | None = None, url: str | None = None
    ) -> None:
        """Match the series to an entry: a provider and its id (a search's provider_id), or the entry's link
        (an AniList, MangaUpdates or MangaBaka address). Its metadata replaces what it had, except the fields
        the owner locked, as with Fix match."""
        from app.api.edit import keep_poster_files
        from app.metadata import service

        keep_poster_files(self.db, series)
        try:
            service.manual_match(self.db, series, provider, provider_id, url)
        except service.http.ProviderError as e:
            if provider:
                service._mark_down(service.provider(provider), e)
            raise
        src = series.metadata_source or {}
        title = series.title_english or series.title_romaji
        details = {"provider": src.get("provider"), "id": src.get("id"), "url": url, "title": title}
        self._log_match("metadata.matched", series, details)

    def auto_match(self, series: Series) -> bool:
        """Match it the way a new series is: the providers in order, a confident result taken. False when none
        was confident (the series is then "failed", with candidates, for the owner to pick). Only a series
        that's unmatched or failed: unmatch a matched one first (ValueError otherwise), and one the owner
        ignored stays so. ValueError too when no metadata source is used for it (metadata_sources(), e.g. its
        library has none). Raises sdk.AllProvidersDown when no provider answered, and its subclass
        sdk.AllProvidersRefused when none is down but none wanted to search (trying later is no use)."""
        from app.api.edit import keep_poster_files
        from app.metadata import service

        if series.match_status not in ("unmatched", "failed"):
            raise ValueError(f"Only an unmatched series is matched automatically (this one is {series.match_status})")
        if not service.uses(self.db, series):
            raise ValueError("No metadata source is used for this series (its library has none)")
        keep_poster_files(self.db, series)
        ok = bool(service.auto_match(self.db, series))
        if ok:
            src = series.metadata_source or {}
            title = series.title_english or series.title_romaji
            self._log_match(
                "metadata.matched",
                series,
                {"provider": src.get("provider"), "id": src.get("id"), "title": title, "auto": True},
            )
        return ok

    def unmatch(self, series: Series, ignore: bool = False) -> None:
        """Take its metadata away (the fields the owner locked stay). ignore=True: and never match it again
        by itself, as Ignore does."""
        from app.api.edit import keep_poster_files
        from app.metadata import service

        keep_poster_files(self.db, series)
        service.unmatch(self.db, series, ignore=ignore)
        self._log_match("metadata.unmatched", series, {"ignore": True} if ignore else {})

    def refresh_metadata(self, series: Series) -> None:
        """Fetch its metadata again from the provider it's matched with. ValueError when it isn't matched."""
        from app.api.edit import keep_poster_files
        from app.metadata import service

        keep_poster_files(self.db, series)
        service.refresh(self.db, series)
        self._log_match("metadata.refetched", series, {"provider": (series.metadata_source or {}).get("provider")})

    def _log_match(self, kind: str, series: Series, details: dict) -> None:
        from app.api.edit import on_commit

        name, sid, done = series.folder_name, series.id, {**details, "plugin": self.plugin.id}
        on_commit(self.db, lambda: activity.log(kind, name, target=("series", sid), details=done))

    def set_poster(self, series: Series, data: bytes) -> bool:
        """Make an image the series' poster (Plugin API 76, #483), checked and re-encoded like an upload (the
        formats an upload takes, up to 10 MB and 40 million pixels; raises sdk.PosterError at once otherwise).
        Never over one the owner chose (an upload or a page): then False and nothing changes, as for the same
        picture again. A metadata refresh may put the provider's cover back, as over any automatic poster.
        Not committed: the files change, and metadata.changed is logged, when the session commits."""
        from app.api.edit import poster_for_plugin

        return poster_for_plugin(self.db, series, data, self.plugin.id)

    def remove_poster(self, series: Series) -> bool:
        """Take away the poster this plugin set, back to the automatic one (the first page). Only its own:
        False, and nothing changes, for any other poster. Not committed. Plugin API 76."""
        from app.api.edit import poster_for_plugin

        return poster_for_plugin(self.db, series, None, self.plugin.id)

    def get_field(self, series: Series, key: str, default: Any = None) -> Any:
        from app.models import PluginField

        row = self.db.query(PluginField).filter_by(series_id=series.id, plugin=self.plugin.id, key=key).one_or_none()
        return default if row is None else row.value

    def list_pages(self, book: Book) -> list[str]:
        from app.scanner import archives

        return archives.list_pages(book.path, book.format)

    def read_entry(self, book: Book, name: str) -> bytes:
        """Read any entry inside a book, e.g. 'ComicInfo.xml'."""
        from app.scanner import archives

        return archives.read_entry(book.path, book.format, name)

    def list_entries(self, book: Book) -> list[str]:
        """All entry names inside a book (not only images)."""
        from app.scanner import archives

        return archives.list_entries(book.path, book.format)

    def text_sections(self, book: Book) -> list[str]:
        """The sections of a text book (format "epub-text"): its spine documents in reading order,
        entry names for read_entry(). Section n is page n of the book's progress. Plugin API 14."""
        from app.scanner import archives

        return archives.text_sections(book.path)

    def read_series_file(self, series: Series, name: str) -> bytes | None:
        """Read a sidecar file in the series folder (e.g. 'series.json'), or None. A series that is one file
        in the library folder (#628) has none: the files next to it aren't its own."""
        root = Path(series.folder_path).resolve()
        if not root.is_dir():
            return None
        p = (root / name).resolve()
        if root not in p.parents or not p.is_file():
            return None
        return p.read_bytes()

    # --- page images and per-page data ---------------------------------------
    def read_page(self, book: Book, index: int, max_width: int | None = None) -> bytes:
        """Page `index` (0-based) as image bytes, for every book format (PDF and EPUB pages come
        rendered). With `max_width`, larger pages are shrunk to that width and returned as WebP,
        e.g. to send less over the network; pages that already fit come back untouched (each
        re-encoding blurs a little, which text detection notices). Raises IndexError for a page that
        doesn't exist."""
        import io

        from PIL import Image

        from app import images
        from app.scanner import archives

        data, mime = archives.read_page(book.path, book.format, index)
        if max_width and mime in archives.WEB_MIME:
            with Image.open(io.BytesIO(data)) as im:  # reads only the header
                if im.width <= max_width:
                    return data
        if max_width or mime not in archives.WEB_MIME:
            data = images.resize(data, int(max_width or 100_000), quality=92)
        return data

    def _page_rows(self, book: Book) -> Query[PluginPage]:
        from app.models import PluginPage

        return self.db.query(PluginPage).filter_by(plugin=self.plugin.id, book_id=book.id)

    def set_page_data(self, book: Book, page: int, value: Any) -> None:
        """Save a value (anything JSON can hold) for one page; None removes it."""
        from app.models import PluginPage, now

        row = self._page_rows(book).filter_by(page=page).one_or_none()
        if value is None:
            if row:
                self.db.delete(row)
            return
        if row is None:
            row = PluginPage(plugin=self.plugin.id, book_id=book.id, page=page)
            self.db.add(row)
        row.value, row.updated_at = value, now()

    def get_page_data(self, book: Book, page: int, default: Any = None) -> Any:
        row = self._page_rows(book).filter_by(page=page).one_or_none()
        return default if row is None else row.value

    def page_data(self, book: Book) -> dict[int, Any]:
        """All saved pages of a book: {page: value}."""
        return {r.page: r.value for r in self._page_rows(book)}

    def page_data_counts(self, books: Iterable[Book]) -> dict[int, int]:
        """How many pages have saved data, per book: {book_id: count} (books with none are left out).
        One query for a whole list, e.g. for book_badges()."""
        from sqlalchemy import func
        from app.models import PluginPage

        ids = [b.id for b in books]
        if not ids:
            return {}
        rows = (
            self.db.query(PluginPage.book_id, func.count(PluginPage.id))
            .filter(PluginPage.plugin == self.plugin.id, PluginPage.book_id.in_(ids))
            .group_by(PluginPage.book_id)
        )
        return dict(rows.all())

    def clear_page_data(self, book: Book | None = None) -> None:
        """Remove the saved pages of one book, or of every book with book=None."""
        from app.models import PluginPage

        q = self.db.query(PluginPage).filter_by(plugin=self.plugin.id)
        if book is not None:
            q = q.filter_by(book_id=book.id)
        q.delete(synchronize_session=False)

    # --- per-series data (never shown in the app) --------------------------------
    def _series_rows(self, series: Series | int) -> Query[PluginSeriesData]:
        from app.models import PluginSeriesData

        series_id = getattr(series, "id", series)  # a Series or its id (e.g. book.series_id)
        return self.db.query(PluginSeriesData).filter_by(plugin=self.plugin.id, series_id=series_id)

    def set_series_data(self, series: Series | int, key: str, value: Any) -> None:
        """Save a value (anything JSON can hold) under `key` for a series (a Series or its id);
        None removes it. For the plugin's own use: unlike set_field(), nothing is shown."""
        from app.models import PluginSeriesData, now

        row = self._series_rows(series).filter_by(key=key).one_or_none()
        if value is None:
            if row:
                self.db.delete(row)
            return
        if row is None:
            row = PluginSeriesData(plugin=self.plugin.id, series_id=getattr(series, "id", series), key=key)
            self.db.add(row)
        row.value, row.updated_at = value, now()

    def get_series_data(self, series: Series | int, key: str, default: Any = None) -> Any:
        row = self._series_rows(series).filter_by(key=key).one_or_none()
        return default if row is None else row.value

    def series_data(self, series: Series | int) -> dict[str, Any]:
        """All saved values of a series: {key: value}."""
        return {r.key: r.value for r in self._series_rows(series)}

    def clear_series_data(self, series: Series | int, key: str | None = None) -> None:
        """Remove one key of a series, or all of them with key=None."""
        q = self._series_rows(series)
        if key is not None:
            q = q.filter_by(key=key)
        q.delete(synchronize_session=False)

    # --- a worker thread of the plugin's own -----------------------------------
    def run_in_thread(self, fn: Callable[..., object], *args: object) -> threading.Thread:
        """Run fn(ctx, *args) in a new thread of its own, with its own database session (committed
        when fn returns; call ctx.db.commit() yourself to save along the way). Unlike
        run_in_background(), it doesn't wait behind other plugins' work, so it suits a queue that
        runs for hours. The loop must check ctx.should_stop() and return when it's True: the plugin
        was reloaded, updated or switched off. Pass ids, not database rows."""
        stop = manager.stop_event(self.plugin)

        def run() -> None:
            from app.db import SessionLocal

            try:
                with SessionLocal() as db:
                    ctx = Context(self.plugin, db)
                    ctx._stop = stop
                    try:
                        fn(ctx, *args)
                        db.commit()
                    except Exception:
                        db.rollback()
                        log.exception("Plugin %s failed in its thread", self.plugin.id)
            finally:
                manager._threads.discard(threading.current_thread())

        t = threading.Thread(target=run, daemon=True, name=f"plugin-{self.plugin.id}")
        manager._threads.add(t)
        t.start()
        return t

    def every(self, seconds: float, fn: Callable[..., object], *args: object, first: float = 0.0) -> threading.Thread:
        """Run fn(ctx, *args) again and again (Plugin API 82, #489): `first` seconds from now, then `seconds`
        after each run ended, until the plugin is switched off, updated or reloaded. In a thread of its own
        (run_in_thread: it never holds up other plugins' events), each run with a database session of its own,
        committed after it. A run that raises is rolled back and logged, and the next one still comes. Pass
        ids, not database rows. Call it from on_start, which runs again after a reload."""
        if not (math.isfinite(seconds) and seconds > 0) or not (math.isfinite(first) and first >= 0):
            raise ValueError("every() needs a time of more than 0 seconds (and first: 0 or more)")
        plugin = self.plugin

        def wait(ctx: Context, for_seconds: float) -> None:
            until = time.monotonic() + for_seconds
            while not ctx.should_stop() and (left := until - time.monotonic()) > 0:
                time.sleep(min(left, 1.0))  # short: stopping (a backup import waits for it) mustn't wait long

        def loop(ctx: Context) -> None:
            from app.db import SessionLocal

            wait(ctx, first)
            while not ctx.should_stop():
                try:  # the whole run: a session that won't open, roll back or close mustn't end the job
                    with SessionLocal() as db:
                        run = Context(plugin, db)
                        run._stop = ctx._stop
                        try:
                            fn(run, *args)
                            db.commit()
                        except Exception:
                            db.rollback()
                            raise
                except Exception:
                    ctx.log.exception("Failed in its every() job %s; it runs again", getattr(fn, "__name__", fn))
                wait(ctx, seconds)

        return self.run_in_thread(loop)

    def should_stop(self) -> bool:
        """True once the plugin was reloaded, updated or switched off: a thread should return."""
        return (self._stop or manager.stop_event(self.plugin)).is_set()

    _stop: threading.Event | None = None


class PluginManager:
    def __init__(self) -> None:
        self.plugins: dict[str, Plugin] = {}
        self.errors: dict[str, str] = {}  # file name -> error text
        self.paths: dict[str, Path] = {}  # plugin id -> the file it was loaded from
        self.categories: dict[str, list[str]] = {}  # plugin id -> categories_of(), worked out at load
        self.disabled: set[str] = set()
        self.moved: dict[str, dict] = {}  # built-in plugins someone used that moved to a repo of their own
        # exclusive job -> the plugin the owner switched on for it last (jobs_chosen): it wins if two are on
        self.chosen: dict[str, str] = {}
        self._blocked_key, self._blocked = None, {}
        # what enabled(), provider_of() and builtin_for() found, for the plugins, switches and jobs of
        # _blocked_key: they're asked for every book label (a long series' list asked thousands of times)
        self._found = (None, {})
        self._builtin_paths: dict[Path, bool] = {}  # is_builtin(): a path's parents are slow to walk
        self.base_url = "http://localhost:8080"  # updated from each request (see main.py)
        self._queue = queue.Queue()
        self._worker = None
        self._lock = threading.Lock()
        self._stops: dict[int, threading.Event] = {}  # id(plugin object) -> its threads' stop signal
        self._threads: set[threading.Thread] = set()  # the running ctx.run_in_thread() threads
        # held while a queued event or job runs, and bumped by drop_queued(): an import (app/backup.py)
        # waits for the one running, and the one taken from the queue meanwhile is dropped
        self.busy = threading.Lock()
        self._generation = 0
        self._load_lock = threading.RLock()  # load() empties and refills the dicts: see installed()

    def installed(self) -> dict[str, tuple[str, bool]]:
        """id -> (version, built in) of every loaded plugin, read while no load() is half done (a
        request in another thread may be reloading the plugins)."""
        with self._load_lock:
            return {pid: (p.version, self.is_builtin(pid)) for pid, p in self.plugins.items()}

    def stop_event(self, plugin: Plugin) -> threading.Event:
        """The signal the plugin's current threads (ctx.run_in_thread) watch."""
        with self._lock:
            return self._stops.setdefault(id(plugin), threading.Event())

    def stop_threads(self, plugin: Plugin) -> None:
        """Tell the plugin's threads to finish. Threads it starts later get a new signal."""
        with self._lock:
            event = self._stops.pop(id(plugin), None)
        if event:
            event.set()

    def stop_all_threads(self, timeout: float = 30.0) -> bool:
        """Tell every plugin's threads to finish and wait for them (an import is about to replace the
        database: their ids would point at other rows). False if one still runs after `timeout` s."""
        for p in list(self.plugins.values()):
            self.stop_threads(p)
        deadline = time.monotonic() + timeout
        for t in list(self._threads):
            if t is not threading.current_thread():
                t.join(max(0.0, deadline - time.monotonic()))
        return not any(t.is_alive() and t is not threading.current_thread() for t in list(self._threads))

    def drop_queued(self) -> None:
        """Forget the queued events and run_in_background() jobs: they hold ids of the database an
        import replaced. Call it holding `busy`."""
        with self._lock:
            self._generation += 1
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        _forget_translations()  # a plugin's i18n/<lang>.po counts while it's on
        if enabled:
            self.disabled.discard(plugin_id)
        else:
            self.disabled.add(plugin_id)
            if plugin_id in self.plugins:
                self.stop_threads(self.plugins[plugin_id])

    def load(self, folders: Iterable[Path | str] | None = None) -> None:
        with self._load_lock:
            self._load(folders)
        _forget_translations()

    def _load(self, folders: Iterable[Path | str] | None = None) -> None:
        for p in self.plugins.values():  # the old plugin objects are about to be replaced
            self.stop_threads(p)
        self.plugins.clear()
        self.errors.clear()
        self.paths.clear()
        self.categories.clear()
        folders = folders if folders is not None else [BUILTIN, config.PLUGINS_DIR]
        for given in folders:
            folder = Path(given)
            if not folder.is_dir():
                continue
            for entry in sorted(folder.iterdir()):
                if entry.name.startswith(("_", ".")):
                    continue
                if entry.is_dir() and (entry / "__init__.py").exists():
                    self._load_file(entry / "__init__.py")
                elif entry.suffix == ".py":
                    self._load_file(entry)
        log.info("Plugins loaded: %s", ", ".join(self.plugins) or "none")

    def _load_file(self, path: Path) -> None:
        stem = path.parent.name if path.name == "__init__.py" else path.stem
        package = path.parent.parent if path.name == "__init__.py" else path.parent
        try:
            if package == BUILTIN:
                # the app's own: imported under their real name (app.plugins.builtin.<name>), once, so a
                # plugin folder's modules and their state exist one time, also after Reload plugins
                mod_name = f"app.plugins.builtin.{stem}"
                module = importlib.import_module(mod_name)
            else:
                mod_name = f"mangavibe_plugin_{stem}"
                folder = [str(path.parent)] if path.name == "__init__.py" else None  # relative imports
                # a folder plugin's own modules (its core.py, api.py...) are loaded fresh too: left in
                # sys.modules, `from . import core` would keep the old code after a reload or update
                for name in [m for m in sys.modules if m.startswith(mod_name + ".")]:
                    del sys.modules[name]
                spec = importlib.util.spec_from_file_location(mod_name, path, submodule_search_locations=folder)
                if spec is None or spec.loader is None:
                    raise ImportError(f"Can't load {path}")
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)
            found = [
                v
                for v in vars(module).values()
                if isinstance(v, type) and issubclass(v, Plugin) and v is not Plugin and v.__module__ == mod_name
            ]
            for cls in found:
                p = cls()
                if not p.id:
                    raise ValueError(f"{cls.__name__} has no id")
                if p.id in self.plugins:
                    raise ValueError(f"duplicate plugin id '{p.id}'")
                self.plugins[p.id] = p
                self.paths[p.id] = path
                self.categories[p.id] = categories_of(p)
        except Exception as e:  # a broken plugin must never stop the app
            self.errors[path.name] = f"{type(e).__name__}: {e}"
            log.exception("Could not load plugin %s", path)

    def is_builtin(self, plugin_id: str) -> bool:
        """True for the plugins that come with the app (app/plugins/builtin/)."""
        path = self.paths.get(plugin_id)
        if path is None:
            return False
        found = self._builtin_paths.get(path)
        if found is None:
            found = self._builtin_paths[path] = BUILTIN in path.parents
        return found

    def categories_of(self, plugin: Plugin) -> list[str]:
        return self.categories.get(plugin.id) or categories_of(plugin)

    def enabled(self) -> list[Plugin]:
        """The plugins that run: switched on, and not blocked (see blocked)."""
        found = self._memo()
        if "enabled" not in found:
            blocked = self.blocked
            found["enabled"] = [p for pid, p in self.plugins.items() if pid not in self.disabled and pid not in blocked]
        return list(found["enabled"])

    # --- off for some libraries (#649) --------------------------------------
    def limitable(self) -> set[str]:
        """The plugins that can be off for some series (per_library_of), the switched-off ones too."""
        found = self._memo()
        if "limitable" not in found:
            found["limitable"] = {pid for pid, p in list(self.plugins.items()) if per_library_of(p)}
        return found["limitable"]

    def _off_conditions(self, db: Session) -> dict[str, ColumnElement[bool]]:
        """{plugin id: SQL on Series, true or false (never NULL) for the ones it's off for}, from every plugin's
        plugins_off(). Only installed plugins that can be limited."""
        from sqlalchemy import false, func, or_

        limitable = self.limitable()
        conds: dict[str, list[ColumnElement[bool]]] = {}
        for p in self.enabled():
            if not implements(p, "plugins_off"):
                continue
            try:
                for pid, cond in p.plugins_off(Context(p, db)).items():
                    if pid in limitable:
                        conds.setdefault(pid, []).append(cond)
            except Exception:
                log.exception("Plugin %s failed in plugins_off", p.id)
        return {pid: func.coalesce(or_(*found), false()) for pid, found in conds.items()}

    def off_for(self, db: Session, series_ids: Iterable[int | None]) -> dict[int, set[str]]:
        """{series id: the plugins that are off for it}, without the series they're all on for. A plugin that's
        switched off altogether counts too: the page keeps what it was told, and may get the plugin's markup later
        (addPluginUi in plugins.js). One query for any number of series, none while nothing is off."""
        from sqlalchemy import or_

        from app.models import Series

        ids = {i for i in series_ids if i is not None}
        conds = self._off_conditions(db) if ids else {}
        if not conds:
            return {}
        cols = [cond.label(f"off_{i}") for i, cond in enumerate(conds.values())]
        rows = db.query(Series.id, *cols).filter(Series.id.in_(ids), or_(*conds.values()))
        return {sid: {pid for pid, off in zip(conds, flags, strict=True) if off} for sid, *flags in rows}

    def enabled_for(self, db: Session, series_id: int | None) -> list[Plugin]:
        """The running plugins that are on for this series: what to loop over for anything about one series or
        book, instead of enabled()."""
        off = self.off_for(db, [series_id]).get(series_id or 0, set())
        return [p for p in self.enabled() if p.id not in off]

    def get_for(self, db: Session, plugin_id: str, series_id: int) -> Plugin | None:
        """A running plugin by id if it's on for this series, or None."""
        return next((p for p in self.enabled_for(db, series_id) if p.id == plugin_id), None)

    def plugin_series(self, db: Session, plugin_id: str) -> list[ColumnElement[bool]]:
        """SQL conditions on Series for the ones the plugin is on for (sdk.plugin_series)."""
        from sqlalchemy import not_

        cond = self._off_conditions(db).get(plugin_id)
        return [] if cond is None else [not_(cond)]

    def _with_hook(self, db: Session, hook: str, series_id: int | None) -> list[Plugin]:
        """The plugins to call `hook` on: only the ones on for the series, if it's about one. No query when none
        of them can be off."""
        found = [p for p in self.enabled() if implements(p, hook)]
        if series_id is None or not any(p.id in self.limitable() for p in found):
            return found
        off = self.off_for(db, [series_id]).get(series_id, set())
        return [p for p in found if p.id not in off]

    def _memo(self) -> dict:
        """A dict for what was worked out from the current plugins, switches and jobs (`blocked`'s key),
        emptied whenever they change. A thread still holding the old one only fills that one."""
        self.blocked  # noqa: B018 - works out the key again when something changed
        key = self._blocked_key
        if self._found[0] is not key:
            self._found = (key, {})
        return self._found[1]

    def switched_on(self) -> list[Plugin]:
        """The plugins switched on, including blocked ones."""
        return [p for pid, p in self.plugins.items() if pid not in self.disabled]

    # --- jobs (Plugin API 15, app/contracts) ---------------------------------
    @property
    def blocked(self) -> dict[str, str]:
        """id -> why a switched-on plugin doesn't run: a job or contract version this MangaVibe doesn't
        have, a need no running plugin meets, or another plugin doing its exclusive job. Worked out
        again whenever the plugins, the switches or the jobs change (tests change `disabled` directly)."""
        from app.contracts import JOBS

        key = (
            tuple((pid, id(p)) for pid, p in self.plugins.items()),
            frozenset(self.disabled),
            tuple(self.chosen.items()),
            tuple((k, j.versions) for k, j in JOBS.items()),
        )
        if key != self._blocked_key:
            self._blocked, self._blocked_key = self._work_out_blocked(), key
        return self._blocked

    def _work_out_blocked(self) -> dict[str, str]:
        from app.contracts import job_label

        on = self.switched_on()
        if not any(p.provides or p.requires for p in on):
            return {}  # no plugin uses jobs: nothing to do (the usual case before #204)
        blocked = {p.id: why for p in on if (why := job_problem(p))}
        # two plugins on for one exclusive job (Settings switches the other off, so only after a manual
        # change): the one the owner picked last, else one of the owner's own, else the first
        for job in {j for p in on for j in exclusive_jobs(p)}:
            doing = [p for p in on if p.id not in blocked and job in exclusive_jobs(p)]
            if len(doing) > 1:
                keep = self._winner(job, doing)
                for p in doing:
                    if p is not keep:
                        blocked[p.id] = f"{keep.name} does {job_label(job)} now"
        # needs: blocking one plugin can leave another without what it needs, so until nothing changes
        changed = True
        while changed:
            changed = False
            running = [p for p in on if p.id not in blocked]
            for p in running:
                for job, v in plugin_jobs(p, "requires").items():
                    if not any(
                        q is not p and q.id not in blocked and plugin_jobs(q, "provides").get(job) == v for q in running
                    ):
                        blocked[p.id] = f"Needs a plugin that does {job_label(job)} (v{v}): switch one on"
                        changed = True
                        break
        return blocked

    def _winner(self, job: str, doing: list[Plugin]) -> Plugin:
        chosen = next((p for p in doing if p.id == self.chosen.get(job)), None)
        return chosen or next((p for p in doing if not self.is_builtin(p.id)), doing[0])

    def provider_of(self, job: str) -> Plugin | None:
        """The running plugin doing this job, or None. For a shared job, the first of them."""
        found = self._memo()
        if ("provider", job) not in found:
            found[("provider", job)] = next((p for p in self.enabled() if job in plugin_jobs(p, "provides")), None)
        return found[("provider", job)]

    def builtin_for(self, job: str) -> Plugin | None:
        """The built-in plugin for this job, on or off: what the app falls back to when the plugin doing
        it fails (the hub's rule, issue #202). None if no built-in plugin does it. Of several (the top bar and
        the sidebar), the one on by default: the others are alternatives the owner picks."""
        memo = self._memo()
        if ("builtin", job) not in memo:
            found = [p for pid, p in self.plugins.items() if self.is_builtin(pid) and job in plugin_jobs(p, "provides")]
            memo[("builtin", job)] = next((p for p in found if p.enabled_by_default), found[0] if found else None)
        return memo[("builtin", job)]

    def doing(self, job: str) -> list[Plugin]:
        """Who to ask for this job, in order: the running plugin doing it, then the built-in one as the
        fallback (if that's another plugin)."""
        out = [p for p in (self.provider_of(job), self.builtin_for(job)) if p is not None]
        return list(dict.fromkeys(out))

    def providers_of(self, job: str) -> list[Plugin]:
        """Every running plugin doing this job."""
        return [p for p in self.enabled() if job in plugin_jobs(p, "provides")]

    def jobs_info(self) -> list[dict]:
        """The jobs, for Settings -> Plugins: which plugins can do each one and which do it now."""
        from app.contracts import JOBS

        running = {p.id for p in self.enabled()}
        out = []
        for key, job in JOBS.items():
            can = [pid for pid, p in self.plugins.items() if key in plugin_jobs(p, "provides")]
            out.append(
                {
                    "key": key,
                    "label": job.label,
                    "description": job.description,
                    "exclusive": job.exclusive,
                    "required": job.required,
                    "versions": list(job.versions),
                    "plugins": can,
                    "doing": [pid for pid in can if pid in running],
                }
            )
        return out

    def required_by(self, plugin: Plugin) -> list[str]:
        """The jobs the app needs that this running plugin is the only one doing: it can't be switched
        off until another plugin does them (Settings shows it as Required)."""
        from app.contracts import JOBS

        if not any(q is plugin for q in self.enabled()):
            return []
        return [
            job
            for job in plugin_jobs(plugin, "provides")
            if job in JOBS and JOBS[job].required and not any(q is not plugin for q in self.providers_of(job))
        ]

    def switch(self, db: Session, plugin_id: str, on: bool) -> dict:
        """Switch a plugin on or off, as Settings does, and save it. On: the other plugins doing one of
        its exclusive jobs are switched off (after their can_switch_off agrees). Off: refused while
        the plugin says so (can_switch_off), or while it's the only one doing a job the app needs.
        Raises SwitchRefused. Returns {"started": [...], "stopped": [...]}: the plugins that run, or
        stopped running, because of it (a plugin whose need is met now starts too), each started once."""
        from app.contracts import job_label
        from app.db import set_setting

        p = self.plugins.get(plugin_id)
        if p is None:
            raise KeyError(plugin_id)
        before = {q.id for q in self.enabled()}
        off = set()
        if on:
            for job in exclusive_jobs(p):
                for q in self.switched_on():
                    if q is not p and job in exclusive_jobs(q):
                        self._check_can_switch_off(db, q, f"{p.name} can't replace {q.name}")
                        off.add(q.id)
                self.chosen[job] = p.id
        elif plugin_id not in self.disabled:
            self._check_can_switch_off(db, p, None)
            for job in self.required_by(p):
                raise SwitchRefused(
                    f"{p.name} does {job_label(job)}, which MangaVibe needs. "
                    "Switch on another plugin that does it instead"
                )
        for qid in off:
            self.set_enabled(qid, False)
        self.set_enabled(plugin_id, on)
        set_setting(db, "plugins_disabled", sorted(self.disabled))
        set_setting(db, "jobs_chosen", self.chosen)
        db.commit()
        after = {q.id for q in self.enabled()}
        for qid in before - after:
            self.stop_threads(self.plugins[qid])
        started = [q for q in self.enabled() if q.id in after - before]
        for q in started:
            self.start(db, q)
        from app import library_notices

        library_notices.plugins_running(db, after)  # one that failed and is off now: its notification goes (#513)
        return {"started": [q.id for q in started], "stopped": sorted(before - after)}

    def _check_can_switch_off(self, db: Session, p: Plugin, prefix: str | None) -> None:
        if p.id in self.disabled or not implements(p, "can_switch_off"):
            return
        reason = p.can_switch_off(Context(p, db))
        if reason:
            raise SwitchRefused(f"{prefix}: {reason}" if prefix else reason)

    def providers(self) -> list[Plugin]:
        return [p for p in self.enabled() if p.is_provider]

    def reader_for(self, book_format: str) -> Plugin | None:
        """The enabled plugin that reads books of this format (its `reads`), or None. Plugin API 14."""
        return next((p for p in self.enabled() if book_format in (p.reads or ())), None)

    def get(self, plugin_id: str) -> Plugin | None:
        """An enabled plugin by id, or None."""
        p = self.plugins.get(plugin_id)
        return p if p is not None and plugin_id not in self.disabled and plugin_id not in self.blocked else None

    def load_switches(self, db: Session) -> None:
        """Which plugins are switched off (plugins_disabled). A plugin seen for the first time that
        isn't enabled_by_default starts off (plugins_known remembers which were seen)."""
        from app.db import get_setting, set_setting

        self.disabled = set(get_setting(db, "plugins_disabled", []) or [])
        _forget_translations()
        chosen = get_setting(db, "jobs_chosen", {}) or {}
        self.chosen = (
            {k: v for k, v in chosen.items() if isinstance(k, str) and isinstance(v, str)}
            if isinstance(chosen, dict)
            else {}
        )
        known = set(get_setting(db, "plugins_known", []) or [])
        self._forget_moved(db, known)
        new = [pid for pid in self.plugins if pid not in known]
        changed = False
        if new:
            self.disabled |= {pid for pid in new if not self.plugins[pid].enabled_by_default}
            # a new plugin for an exclusive job someone already does starts off: installing a replacement
            # never takes over by itself, the owner picks it. The known ones first, then the new built-in
            # ones (a fresh install gets the app's own), then the others
            taken = {j for p in self.switched_on() if p.id not in new for j in exclusive_jobs(p)}
            for pid in sorted(new, key=lambda i: not self.is_builtin(i)):
                if pid in self.disabled:
                    continue
                jobs = exclusive_jobs(self.plugins[pid])
                if any(j in taken for j in jobs):
                    self.disabled.add(pid)
                taken |= set(jobs)
            set_setting(db, "plugins_known", sorted(known | set(new)))
            changed = True
        changed |= self._new_defaults(db, known)
        changed |= self._settle_jobs()
        if changed:
            set_setting(db, "plugins_disabled", sorted(self.disabled))
            db.commit()
        self._remember_private(db)

    def private_tables(self, db: Session, warn: bool = False) -> dict[str, list[str]]:
        """{plugin id: [tables]} a backup empties unless included (Plugin API 74): the loaded plugins' `private`
        now, what plugins that are gone (removed, failed to load) said before, and the built-in ones'
        (BUILTIN_PRIVATE) while they aren't loaded. Every name is checked again (private_name_ok): a saved one
        could come from an imported backup."""
        from app.db import get_setting

        saved = get_setting(db, PRIVATE_KEY, {}) or {}
        out: dict[str, list[str]] = {pid: list(tables) for pid, tables in BUILTIN_PRIVATE.items()}
        for pid, tables in saved.items() if isinstance(saved, dict) else []:
            if isinstance(pid, str) and isinstance(tables, list):
                out[pid] = list(dict.fromkeys(out.get(pid, []) + [t for t in tables if private_name_ok(t)]))
        for pid, p in self.plugins.items():
            out[pid] = private_tables_of(p, warn)  # a loaded plugin says it now (none: nothing private any more)
        return {pid: tables for pid, tables in out.items() if tables}

    def _remember_private(self, db: Session) -> None:
        """Keep what private_tables() says, so a backup still empties a gone plugin's tables. Not committed
        here (the caller may hold work it hasn't finished): start(), which every caller of load_switches()
        runs next, commits it."""
        from app.db import get_setting, set_setting

        found = self.private_tables(db, warn=True)
        if found != (get_setting(db, PRIVATE_KEY, {}) or {}):
            set_setting(db, PRIVATE_KEY, found)

    def _new_defaults(self, db: Session, known: set[str]) -> bool:
        """A job whose built-in default changed (NEW_DEFAULTS): the new default takes it over, once
        (jobs_defaults_seen). Not on a fresh install (enabled_by_default already did it), not when the owner
        picked a plugin for the job, not from a plugin they installed. True if a switch changed."""
        from app.db import get_setting, set_setting

        seen = get_setting(db, "jobs_defaults_seen", {}) or {}
        seen = seen if isinstance(seen, dict) else {}
        changed = False
        for job, pid in NEW_DEFAULTS.items():
            if seen.get(job) == pid or pid not in self.plugins:
                continue
            seen[job] = pid
            set_setting(db, "jobs_defaults_seen", seen)
            db.commit()
            if not known or job in self.chosen:
                continue
            # the old default has a repo of its own now and would be installed from there (_forget_moved): being
            # the default isn't having been picked, so it's switched off instead
            for old in [p for p, m in self.moved.items() if m.get("job") == job]:
                self.disabled.add(old)
                del self.moved[old]
                changed = True
            if pid not in self.disabled:
                continue
            doing = [p for p in self.switched_on() if job in exclusive_jobs(p)]
            if any(not self.is_builtin(p.id) for p in doing):
                continue
            log.info("Plugin %s switched on: the new default for %s", pid, job)
            self.disabled -= {pid}
            self.disabled |= {p.id for p in doing}
            changed = True
        return changed

    def _settle_jobs(self) -> bool:
        """Two plugins switched on for one exclusive job (e.g. both on before they did that job): the
        other one is switched off, like Settings does. True if something changed."""
        changed = False
        for job in {j for p in self.switched_on() for j in exclusive_jobs(p)}:
            doing = [p for p in self.switched_on() if job in exclusive_jobs(p) and not job_problem(p)]
            if len(doing) > 1:
                keep = self._winner(job, doing)
                for p in doing:
                    if p is not keep:
                        log.info("Plugin %s switched off: %s does the job %s", p.id, keep.id, job)
                        self.disabled.add(p.id)
                        changed = True
        return changed

    def _forget_moved(self, db: Session, known: set[str]) -> None:
        """A built-in plugin that moved to its own repo (MOVED) is gone after the update. Forget it was
        seen and switch it off, so installing it later starts it off like any new plugin (old keys
        don't come back to life on their own); and remember to tell the owner where it went
        (plugins_moved, shown in Settings -> Plugins until it is installed again).

        One that moves by itself (a `version` in MOVED) keeps its switch instead: until it's installed it's in
        `moved` when it was on. That is worked out each time, not saved, so an install that failed is tried
        again and a restored backup from before the move moves too. Once it has loaded from the plugins folder
        (ARRIVED_KEY) it's a plugin like any other: deleting it doesn't bring it back."""
        from app.db import get_setting, set_setting

        by_itself = {pid for pid, m in MOVED.items() if "version" in m}
        arrived = set(get_setting(db, ARRIVED_KEY, []) or [])
        new = {pid for pid in by_itself if pid in self.plugins and not self.is_builtin(pid)} - arrived
        if new:
            arrived |= new
            set_setting(db, ARRIVED_KEY, sorted(arrived))
            db.commit()
        waiting = {pid for pid in by_itself & known if pid not in self.plugins} - self.disabled - arrived

        moved = set(get_setting(db, "plugins_moved", []) or []) - by_itself
        gone = {pid for pid in MOVED if pid in known and pid not in self.plugins} - by_itself
        if gone:
            moved |= {pid for pid in gone if pid not in self.disabled}  # only those someone used
            known -= gone
            self.disabled |= gone
            set_setting(db, "plugins_known", sorted(known))
            set_setting(db, "plugins_disabled", sorted(self.disabled))
        back = {pid for pid in moved if pid in self.plugins}
        if gone or back:
            set_setting(db, "plugins_moved", sorted(moved - back))
            db.commit()
        self.moved = {pid: MOVED[pid] for pid in sorted((moved - back) | waiting) if pid in MOVED}

    def series_conditions_for(self, db: Session, user: User | int, place: str | None = None) -> list:
        """What this person may see outside a request (a thread, a job, a digest; #479): every enabled
        plugin's series_filter(), asked as them with a request of nothing (background_request()): no
        cookies, no query, so a library unlocked only in a browser counts as locked. The person is always
        looked up again by id (find_user), so a User made by hand or kept from before has the account's
        rights of now; an id nobody has (any more) sees nothing. Errors are not caught, as in
        series_conditions()."""
        from sqlalchemy import false

        from app import users

        found = self.find_user(db, user.id if isinstance(user, users.User) else user)
        if found is None:
            return [false()]
        with users.acting_as(found):
            request = background_request(found)
            return [*self.series_conditions(db, request), *self.place_conditions(db, request, place)]

    def series_conditions(self, db: Session, request: Request) -> list:
        """Every enabled plugin's series_filter() for this request. Errors are not caught: a request
        whose filter fails fails too, instead of showing what a plugin hides."""
        return [
            cond
            for p in self.enabled()
            if implements(p, "series_filter")
            for cond in p.series_filter(Context(p, db), request)
        ]

    def place_conditions(self, db: Session, request: Request, place: str | None) -> list:
        """What one of PLACES leaves out besides: every enabled plugin's place_filter(). Not caught either, and a
        misspelt place is refused: it would show what the owner keeps out of it."""
        if place is None:
            return []
        if place not in PLACES:
            raise ValueError(f"{place!r} isn't a place: {', '.join(PLACES)}")
        return [
            cond
            for p in self.enabled()
            if implements(p, "place_filter")
            for cond in p.place_filter(Context(p, db), request, place)
        ]

    def attention_part(self, db: Session) -> tuple[str, ColumnElement | InstrumentedAttribute] | None:
        """What splits Needs attention in parts: the first enabled plugin with an attention_part(), its id and the
        expression, or None."""
        for p in self.enabled():
            if implements(p, "attention_part") and (found := p.attention_part(Context(p, db))) is not None:
                return p.id, found
        return None

    def find_user(self, db: Session, user_id: int) -> User | None:
        """Who user `user_id` is, from the first enabled plugin that knows (find_user()), else the
        owner for id 1 (the app without accounts), else None."""
        from app import users

        for p in self.enabled():
            if implements(p, "find_user"):
                return p.find_user(Context(p, db), user_id)
        return users.OWNER if user_id == users.OWNER.id else None

    def list_users(self, db: Session) -> list[User]:
        """Every account, from the plugin that keeps them: the first enabled one with find_user() or
        list_users() (the one find_user() asks). Only the owner when no plugin keeps accounts. Errors are
        not caught, and a plugin that answers find_user() but can't list its accounts (written before
        Plugin API 73) raises LookupError: work for "everyone" that silently reached only the owner
        would be worse."""
        from app import users

        for p in self.enabled():
            if implements(p, "list_users"):
                return list(p.list_users(Context(p, db)))
            if implements(p, "find_user"):
                raise LookupError(f"Plugin {p.id} keeps the accounts but can't list them (list_users)")
        return [users.OWNER]

    def book_neighbours(self, db: Session, book: Book, request: Request) -> dict | None:
        """The first enabled plugin's book_neighbours() answer for this book and request, else None."""
        for p in self._with_hook(db, "book_neighbours", book.series_id):
            try:
                found = p.book_neighbours(Context(p, db), book, request)
            except Exception:
                log.exception("Plugin %s failed in book_neighbours", p.id)
                continue
            if found:
                return found
        return None

    def reading_mode(self, db: Session, series: Series) -> tuple[str, str] | None:
        """(mode, why) from the first enabled plugin with a default for this series, else None."""
        for p in self._with_hook(db, "reading_mode", series.id):
            try:
                found = p.reading_mode(Context(p, db), series)
            except Exception:
                log.exception("Plugin %s failed in reading_mode", p.id)
                continue
            if found:
                return found
        return None

    def book_view(self, db: Session, series: Series) -> str | None:
        """The books view from the first enabled plugin with a known one for this series, else None."""
        from app.api.setting_rules import BOOK_VIEWS

        for p in self._with_hook(db, "book_view", series.id):
            try:
                found = p.book_view(Context(p, db), series)
            except Exception:
                log.exception("Plugin %s failed in book_view", p.id)
                continue
            if found in BOOK_VIEWS:
                return found
            if found is not None:
                log.warning("Plugin %s: book_view gave %r, not one of %s; left out", p.id, found, ", ".join(BOOK_VIEWS))
        return None

    def metadata_sources(self, db: Session, series: Series) -> list[str] | None:
        """The metadata sources the first enabled plugin with an answer gives the series ([]: none), else
        None: all of them."""
        return self._source_ids("metadata_sources", db, series)

    def metadata_order(self, db: Session, series: Series) -> list[str] | None:
        """The order of the series' metadata sources from the first enabled plugin with an answer, else None:
        the one in Settings → Metadata."""
        return self._source_ids("metadata_order", db, series)

    def _source_ids(self, hook: str, db: Session, series: Series) -> list[str] | None:
        for p in self._with_hook(db, hook, series.id):
            try:
                found = getattr(p, hook)(Context(p, db), series)
            except Exception:
                log.exception("Plugin %s failed in %s", p.id, hook)
                continue
            if found is None:
                continue
            if isinstance(found, list) and all(isinstance(pid, str) for pid in found):
                return found
            log.error("Plugin %s: %s gave %r, not a list of source ids; left out", p.id, hook, found)
        return None

    def start(self, db: Session, plugin: Plugin | None = None) -> None:
        """Run on_start for one plugin, or every enabled one, and commit what they did."""
        from app import library_notices

        for p in [plugin] if plugin else self.enabled():
            if implements(p, "on_start"):
                try:
                    p.on_start(Context(p, db))
                    db.commit()
                except Exception as e:
                    db.rollback()
                    log.exception("Plugin %s failed in on_start", p.id)
                    error = f"{type(e).__name__}: {e}"
                    activity.log(
                        "plugin.failed",
                        p.name or p.id,
                        target=("plugin", p.id),
                        details={"version": p.version, "error": error[:500]},
                    )
                    library_notices.plugin_failed(db, p.id, p.name or p.id, error)  # the admins (#513)
                    continue
            library_notices.plugin_started(db, p.id)  # one that failed before: its notification goes
        if plugin is None:  # all of them: one that failed and is off or gone now isn't news any more
            library_notices.plugins_running(db, {p.id for p in self.enabled()})

    def log_load_errors(self) -> None:
        """The plugin files that didn't load, in the activity log and the admins' notifications (at start, after
        Reload plugins; one that loads now has its notification taken back)."""
        from app import db as database, library_notices

        for name, error in list(self.errors.items()):
            activity.log("plugin.failed", name, details={"file": name, "error": error[:500]})
        with database.SessionLocal() as s:
            library_notices.plugin_load_errors(s, dict(self.errors))

    def forget_user(self, db: Session, user_id: int) -> None:
        """on_user_removed on every loaded plugin, switched off or blocked too (users.forget, #478). Each in
        a savepoint of its own: one that fails is logged and its half-done changes undone, and the account
        is still removed. A reload waits, so no plugin is missed while the list is filled again."""
        with self._load_lock:
            for p in list(self.plugins.values()):
                if not implements(p, "on_user_removed"):
                    continue
                try:
                    with db.begin_nested():
                        p.on_user_removed(Context(p, db), user_id)
                except Exception:
                    log.exception("Plugin %s failed in on_user_removed", p.id)

    def series_merged(self, db: Session, series: Series, into: Series) -> None:
        """on_series_merged on every loaded plugin, switched off or blocked too, each in a savepoint of its own
        (as forget_user): one that fails is logged and undone, and the series are still merged."""
        with self._load_lock:
            for p in list(self.plugins.values()):
                if not implements(p, "on_series_merged"):
                    continue
                try:
                    with db.begin_nested():
                        p.on_series_merged(Context(p, db), series, into)
                except Exception:
                    log.exception("Plugin %s failed in on_series_merged", p.id)

    def book_deleted(self, db: Session, book: Book, series: Series) -> None:
        """on_book_deleted on every loaded plugin, as series_merged()."""
        with self._load_lock:
            for p in list(self.plugins.values()):
                if not implements(p, "on_book_deleted"):
                    continue
                try:
                    with db.begin_nested():
                        p.on_book_deleted(Context(p, db), book, series)
                except Exception:
                    log.exception("Plugin %s failed in on_book_deleted", p.id)

    def run_hook(self, db: Session, hook: str, *args: object) -> None:
        """Call a hook on every enabled plugin; errors are logged, not raised. One about a series or a book (the
        first argument) only on the plugins that are on for it, except on_series_deleted: a plugin cleans up
        what it saved, also where it's off now."""
        from app.models import Book, Series

        about = args[0] if args and hook != "on_series_deleted" else None
        series_id = about.series_id if isinstance(about, Book) else about.id if isinstance(about, Series) else None
        for p in self._with_hook(db, hook, series_id):
            try:
                getattr(p, hook)(Context(p, db), *args)
            except Exception:
                log.exception("Plugin %s failed in %s", p.id, hook)

    # --- background worker for reading events and run_in_background() ------
    def emit(self, event: str, *args: object) -> None:
        """Queue an event: (book_id) for book events, (series_id, old, new) for status, and one dict for
        on_activity, on_page_read, on_books_added, on_bookmark_changed and on_scan_finished (each its own copy:
        a new dict event goes in _run_event's list too). The worker loads fresh rows. Costs nothing when no
        plugin listens."""
        if any(implements(p, event) for p in self.enabled()):
            self._put(("event", event, args))

    def submit(self, plugin: Plugin, fn: Callable[..., object], args: tuple) -> None:
        self._put(("job", plugin, fn, args))

    def _put(self, item: tuple) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, daemon=True, name="plugin-events")
                self._worker.start()
            generation = self._generation
        self._queue.put((generation, item))

    def wait_idle(self) -> None:
        """Block until every queued event and job has run (used by tests)."""
        self._queue.join()

    def _work(self) -> None:
        while True:
            generation, item = self._queue.get()
            try:
                with self.busy:
                    if generation != self._generation:
                        continue  # queued before an import: its ids now mean other rows
                    if item[0] == "event":
                        self._run_event(item[1], item[2])
                    else:
                        self._run_job(*item[1:])
            except Exception:
                log.exception("Plugin worker failed")
            finally:
                self._queue.task_done()

    @staticmethod
    def _event_series(db: Session, event: str, args: tuple) -> list[int | None]:
        """The series an event is about ([]: none, like a whole scan or an activity entry)."""
        from app.models import Book, Series

        if event == "on_books_added":
            return [b["series"] for b in args[0]["books"]]
        if event in ("on_page_read", "on_bookmark_changed"):
            return [args[0]["series_id"]]
        if event == "on_scan_finished":
            if folder := args[0].get("folder"):
                return [db.query(Series.id).filter(Series.folder_path == folder).limit(1).scalar()]
            return [args[0].get("series_id")]
        if event == "on_series_status_changed":
            return [args[0]]
        if event in ("on_book_started", "on_book_completed"):
            return [db.query(Book.series_id).filter(Book.id == args[0]).scalar()]
        return []

    def _run_event(self, event: str, args: tuple) -> None:
        from app.db import SessionLocal
        from app.models import Book, Series

        with SessionLocal() as db:
            off = self.off_for(db, self._event_series(db, event, args))
        for p in self.enabled():
            if not implements(p, event):
                continue
            books = None  # on_books_added: only the ones of the series it's on for
            if event == "on_books_added":
                books = [b for b in args[0]["books"] if p.id not in off.get(b["series"], ())]
                if not books:
                    continue
            elif any(p.id in ids for ids in off.values()):  # about one series, and the plugin is off for it
                continue
            with SessionLocal() as db:
                if event in (
                    "on_activity",
                    "on_page_read",
                    "on_books_added",
                    "on_bookmark_changed",
                    "on_scan_finished",
                ):
                    # a copy each: one plugin can't change another's
                    hook_args = ({**args[0], **({"books": books} if books is not None else {})},)
                elif event == "on_series_status_changed":
                    series_id, old, new = args
                    series = db.get(Series, series_id)
                    if series is None:
                        return
                    hook_args = (series, old, new)
                else:
                    book = db.get(Book, args[0])
                    if book is None:
                        return
                    hook_args = (book, db.get(Series, book.series_id))
                try:
                    getattr(p, event)(Context(p, db), *hook_args)
                    db.commit()
                except Exception:
                    db.rollback()
                    log.exception("Plugin %s failed in %s", p.id, event)

    def _run_job(self, plugin: Plugin, fn: Callable[..., object], args: tuple) -> None:
        from app.db import SessionLocal

        with SessionLocal() as db:
            try:
                fn(Context(plugin, db), *args)
                db.commit()
            except Exception:
                db.rollback()
                log.exception("Plugin %s failed in a background job", plugin.id)


class SwitchRefused(Exception):
    """A plugin can't be switched on or off now; the message says why (shown to the owner)."""


# the plugins' private tables a backup empties ({plugin id: [tables]}), remembered for a plugin that's gone
PRIVATE_KEY = "backup_private_tables"
_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


# the built-in plugins' private tables, before a start remembered them (e.g. the first start after an
# update, with the plugin failing to load): a backup leaves them out all the same
BUILTIN_PRIVATE = {"activity-log": ["activity"]}


def private_name_ok(name: object) -> bool:
    """A table a backup may empty: a plain name, never one of the app's own (series, progress...) or SQLite's
    (SQLite's names are case-insensitive, so neither is this)."""
    from app.models import Base

    if not isinstance(name, str) or not _TABLE_NAME.match(name) or name.lower().startswith("sqlite_"):
        return False
    return name.lower() not in {t.lower() for t in (*Base.metadata.tables, "schema_version")}


def private_tables_of(plugin: Plugin, warn: bool = False) -> list[str]:
    """The tables a plugin's `private` names that a backup may empty (private_name_ok); the others are left
    out, with a warning when `warn` (once, as the plugins load)."""
    spec = plugin.private
    if not isinstance(spec, Private):
        return []
    out = []
    for name in spec.tables if isinstance(spec.tables, (list, tuple)) else []:
        if private_name_ok(name):
            out.append(name)
        elif warn:
            log.warning("Plugin %s: private table %r left out (not a name of its own tables)", plugin.id, name)
    return out


def plugin_jobs(plugin: Plugin, attr: str) -> dict[str, int]:
    """The plugin's provides or requires as {job: version}, {} when they're set up wrong (it's
    blocked for that, see PluginManager.blocked)."""
    from app.contracts import jobs_of

    try:
        return jobs_of(getattr(plugin, attr, None))
    except ValueError:
        return {}


def exclusive_jobs(plugin: Plugin) -> list[str]:
    """The exclusive jobs this plugin does (app/contracts)."""
    from app.contracts import JOBS

    return [k for k in plugin_jobs(plugin, "provides") if k in JOBS and JOBS[k].exclusive]


def job_problem(plugin: Plugin) -> str:
    """Why this plugin can't run in this MangaVibe, whatever else is on: a job or contract version it
    doesn't have. "" when there's none."""
    from app.contracts import JOBS, job_label, read_jobs

    provides, wrong_provides = read_jobs(plugin.provides)
    requires, wrong_requires = read_jobs(plugin.requires)
    if wrong := wrong_provides or wrong_requires:
        return f"Its jobs are set up wrong: {wrong}"
    for what, jobs in (("does", provides), ("needs", requires)):
        for key, v in jobs.items():
            job = JOBS.get(key)
            if job is None:
                return f"Made for another MangaVibe: it {what} “{key}”, which this version doesn't have"
            if v not in job.versions:
                newer = "a newer" if v > max(job.versions) else "an older"
                have = ", ".join(f"v{x}" for x in job.versions)
                return f"Made for {newer} MangaVibe: it {what} {job_label(key)} v{v}; this version has {have}"
    return ""


def action_result(result: ActionResult) -> dict[str, str]:
    """What an action returned -> the JSON the web app expects."""
    if isinstance(result, OpenUrl):
        return {"message": result.message, "open_url": result.url}
    return {"message": str(result or "Done")}


_job_failed: set = set()  # (plugin id, hook) already logged, so a broken plugin doesn't fill the log

# the ASGI scope key of background_request(): series_filter() is asked for someone outside a request
BACKGROUND = "mangavibe.background"


def background_request(user: User | None = None) -> Request:
    """A request of nothing, for asking request-shaped hooks about someone outside a request (Plugin API
    72): GET /, no cookies, headers or query, no client (request.client is None);
    request.scope.get(BACKGROUND) is True. request.app is the app, and the scope carries the person under
    users.SCOPE_KEY, as a request that came with a key does."""
    from starlette.requests import Request

    from app import users
    from app.main import app

    scope = {
        "app": app,
        users.SCOPE_KEY: user or users.current(),
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "client": None,
        "server": None,
        BACKGROUND: True,
    }
    return Request(scope)


def ask_job[T](job: str, hook: str, *args: object, fallback: Callable[..., T]) -> T:
    """What the plugin doing `job` answers to `hook(*args)` (a server job like scanner:parser, #210). One
    that fails is logged (once) and the built-in one is asked instead; `fallback(*args)` when nobody
    answers: the plugins aren't loaded yet (a script, a test), or the job isn't required and is off."""
    return job_asker(job, hook, fallback)(*args)


def job_asker[T](job: str, hook: str, fallback: Callable[..., T]) -> Callable[..., T]:
    """ask_job() for many things at once (the label of every book of a series): who does the job is looked up
    once. For one answer to the page, not to keep: the owner may give the job to another plugin."""
    from app.contracts import JOBS

    found = manager.doing(job)
    if not JOBS[job].required and manager.provider_of(job) is None:
        found = []  # switched off: the app's plain way

    def ask(*args: object) -> T:
        for p in found:
            try:
                return getattr(p, hook)(*args)
            except Exception:
                if (p.id, hook) not in _job_failed:
                    _job_failed.add((p.id, hook))
                    log.exception("Plugin %s failed in %s", p.id, hook)
        return fallback(*args)

    return ask


manager = PluginManager()
