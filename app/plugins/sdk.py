"""The public SDK for plugins (Plugin API 22, issue #209): what a plugin may import from MangaVibe besides
`app.plugins` itself (Plugin, Context...), `app.plugins.web`, `app.plugins.query` and `app.users`.

The built-in plugins use only these (tests/contracts/test_sdk.py checks it), so a replacement can always
do what the built-in one does. Where the app keeps these things inside may change; the names here don't,
except by the deprecation rule in docs/PLUGINS.md (The SDK): a name taken out first warns for one
minor version of the Plugin API.

    from app.plugins.sdk import Series, Book, get_setting, display_title
"""

# The database rows a plugin may read. Change library files only through the app (ctx, the scanner), and a
# series' metadata with ctx.edit_metadata (Plugin API 75: the owner's locks, the activity log); rows a plugin
# owns are its own (PluginSeriesData through ctx.set_series_data, settings).
from app.models import (
    Book,
    Library,
    Link,
    PluginSeriesData,
    Series,
    SeriesExternalId,
    SeriesMeta,
    SeriesTag,
    Shelf,
    Tag,
)

# Each person's reading of a series (done, started, done_main) and how many books it has (total, main),
# kept by the database itself; read only (Plugin API 58, the Reading stats plugin)
from app.models import SeriesRead, SeriesTotal

# Each person's place in a book (user_id, book_id, page, completed); read only (Plugin API 59, Collections'
# reading lists)
from app.models import Progress

# Each person's bookmarks (user_id, book_id, page, note, page_count, created_at); read only (Plugin API 78, #485;
# on_bookmark_changed tells when one changes)
from app.models import Bookmark

# Each person's own about a series (user_id, series_id, reading_status, favorite); read only (Plugin API 63,
# the Release calendar: the series anyone follows). Series.favorite / reading_status are the current person's.
from app.models import SeriesState

# A database session of its own (with SessionLocal() as db) and the FastAPI dependency for one; settings
# (ctx.settings is the plugin's own; these read and write any key, e.g. a job's data, jobs:<job>)
from app.db import SessionLocal, get_db, get_setting, set_setting

# whether a table is there yet, e.g. a plugin's own before it first ran (on_user_removed; Plugin API 71)
from app.db import has_table

# times in a table of the plugin's own: a DateTime column keeps no time zone, so store UTC without one (Plugin API
# 93): stored_now(), and stored_time(datetime or ISO text, e.g. an event's "at")
from app.times import stored_now, stored_time

# Password hashing (scrypt) and the throttle against guessing
from app.passwords import MAX_TRIES, Throttle, TooManyTries, check_password, hash_password

# What a `middleware` that keeps some series from someone is made of, and whether a request's Host can only be
# this server, for what anyone may do without a login (Plugin API 91)
from app.guards import ItemGuard, own_host

# A cookie that lets someone in (a login, an unlocked library): Secure over HTTPS, under a name of its own there
# (Plugin API 91): set_login_cookie(request, response, name, value or None), get_login_cookie(request, name)
from app.login_cookies import get_login_cookie, set_login_cookie

# Reading direction: the modes a series or library can have (ctx.reading_direction() works one out)
from app.direction import MODES as READING_MODES

# How a series page can show its books (Plugin API 124): what your book_view() may give
from app.api.setting_rules import BOOK_VIEWS

# The parser's numbers: sort names the way the scanner does (Vol 2 before Vol 10); what a file name says
# (the scanner:parser job's answer, #210)
from app.scanner.parser import Parsed, natural_key

# Book formats (Book.format): the ones the app reads; text books (light novels) a plugin's reader reads
from app.scanner.archives import SUPPORTED as BOOK_FORMATS, TEXT_BOOK, TEXT_EPUB

# Titles and numbers the way the app shows them
from app.api.common import book_label, chapter_gaps, display_title, numberings, poster_version, title_lang

# How long the copy here is: volumes or chapters, books and pages (Plugin API 121)
from app.api.common import series_lengths

# For a plugin's own API (router): a row or 404, and the series the person asking may see
from app.api.common import get_or_404

# APIRouter(route_class=Route): a route's return annotation is a type, not a response model (Plugin API 69)
from app.api.common import Route

# someone's progress in a book, only ever forward: an import's (Plugin API 62, #405)
from app.api.common import raise_progress

# tell plugins about reading changed by your plugin: status_of(db, series) before, then
# emit_reading_events(db, series, old_status, started=[book ids], completed=[book ids]) after the commit
# (Plugin API 62; like the reader does: only the owner's reading reaches them)
from app.api.common import emit_reading_events, status_of

# a copy of the running database in /data/backups (before-import-<date>.db), before a big change (Plugin API 62)
from app.backup import safety_copy
from app.api.filters import visible_series

# the same for someone outside a request (a thread, a job): visible_series_for(db, user or user id), with no
# library unlocked (Plugin API 72, #479)
from app.api.filters import visible_series_for

# one series or book by id for a plugin's own API (Plugin API 80, #487): get_visible_or_404(db, request, Series |
# Book, id, missing=False, hidden=False) gives it if the person asking may see it, else the 404 of one that isn't
# there (a locked library's series aren't given away; gone and hidden ones only when asked);
# hidden_from(db, request, [series ids]) says whether any of them is hidden
from app.api.filters import get_visible_or_404, hidden_from

# the reading statuses a person can pick for a series (besides "unread", worked out from progress)
from app.api.common import READING_STATUSES

# The app's settings (Settings, GET /api/settings): every one with its default, and the ones each person has of
# their own (theme, reader...); the rest are the admins' (Plugin API 68)
from app.api.system import DEFAULT_SETTINGS, PERSONAL_SETTINGS

# Files a plugin adds to a library folder (e.g. downloaded chapters; Plugin API 68): scan_folder(library_id,
# folder) shows them at once, raising ScanBusy while a full scan runs (it picks them up); read_only_mount(folder)
# is True for a folder mounted read-only, where nothing can be written. With Library.root_files on (Plugin API 106,
# #628) a book file directly in the library folder is a series too: scan_folder() takes its path
from app.scanner.walker import Busy as ScanBusy, scan_folder
from app.scanner.deleting import read_only_mount

# read one series' files again, as its Rescan button does (Plugin API 79, #486): rescan_series(series_id) waits
# for it (every file opened: seconds to minutes; from a thread of the plugin's own, never a hook) and gives
# {removed, books, errors}; a full scan pauses for it, ScanBusy when the series being read takes too long (about
# a minute), KeyError for a series that isn't there, FileNotFoundError while its library folder isn't there (not
# mounted). scan_library() (below) scans folders in the background
from app.scanner.walker import rescan_series

# For metadata plugins: throttled HTTP with retries (also ctx.http), text clean-up, editions, the ids
from app.metadata import editions, http
from app.metadata.service import ID_FIELDS, ID_SITES  # ID_FIELDS: the old id columns (deprecated, API 42)
from app.metadata.text import clean_html, has_script, normalize_title

# what ctx.auto_match raises when no provider answered (Plugin API 77, #484); AllProvidersRefused, one of those,
# when none is down but none wanted to search (http.SearchRefused): later is no better (Plugin API 108)
from app.metadata.service import AllProvidersDown, AllProvidersRefused

# search the series that were never matched, in the background, as after a scan (only with "Find metadata
# automatically" on): after your commit, when your metadata_sources() gives other sources now (Plugin API 107)
from app.metadata.worker import enqueue_unmatched

# metadata plugins in the order they're tried: sources_in_order(db, plugins, own=None), `own` a list of ids that goes
# before the order of Settings → Metadata, as metadata_order() gives it (Plugin API 112)
from app.metadata.service import in_order as sources_in_order

# what a folder name is searched as: (query, year), the metadata:matcher job's answer (Plugin API 68)
from app.metadata.matcher import clean_query

# Series.authors' writers and artists, each name once with its roles: [{"name", "roles"}] (Plugin API 58), and
# the roles, in lower case, of who drew it (Plugin API 105)
from app.metadata.creators import ART_ROLES, creators

# a series' content rating (Plugin API 60, #404): RATINGS (safe, suggestive, mature), effective() the one that
# counts as SQL on Series, allowed(limit), strictest(...), refresh(db, series)
from app.metadata import rating as content_rating

# posters (Plugin API 76, #483): ctx.set_poster(series, data) raises PosterError for a picture it can't take
# (MAX_UPLOAD bytes at most)
from app.posters import MAX_UPLOAD as MAX_POSTER_BYTES, PosterError

# the libraries' own pictures (Plugin API 104, #608), the ones backups take along: encode() an upload, save() it for
# a library with `lock` held, commit and clean(); path_of() is its file
from app import library_pictures

# the app in other languages (Plugin API 27, issue #263): N_() marks a text (e.g. a Settings page's label)
# that's translated where it's shown; t() / tn() translate into the language of the page being drawn
from app.i18n import N_, t, tn

# N_() for a text with a plural form: Nn_("{n} new series", "{n} new series") is the pair, e.g. a notification's
# title for ctx.notify, whose values["n"] picks the form (Plugin API 85, #513)
from app.i18n import Nn_

# types only, after the SDK's names (they're its documentation)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session

    from app.users import User


# The app itself (Plugin API 68): asked when called, since the app loads the plugins while it starts
def app_version() -> str:
    """The running MangaVibe's version, e.g. "1.12.0"; "dev" when it runs from a checkout."""
    from app import updater

    return updater.current().get("version") or "dev"


def all_users(db: "Session") -> "list[User]":
    """Every account as a users.User (id, name, can_manage): the accounts plugin's, [] before its first account
    is made; only the owner without accounts (Plugin API 73, #480). For work done for each person, e.g. with
    visible_series_for(db, user)."""
    from app.plugins import manager

    return manager.list_users(db)


def personal_setting(db: "Session", user_id: int, key: str, default: object = None) -> object:
    """Someone's own copy of a setting, outside a request too, e.g. a digest in their language (Plugin API 83,
    #490). One of the app's own (PERSONAL_SETTINGS: theme, reader...) by the app's rules: theirs, else the
    shared one, else its default. One of the app's that isn't personal (DEFAULT_SETTINGS): the shared one,
    everyone's. Any other key: theirs (users.personal_key_for), else `default`."""
    from app import users
    from app.api.system import personal_setting as app_personal
    from app.db import get_setting

    if key in PERSONAL_SETTINGS:
        with users.acting_as(users.User(int(user_id))):
            return app_personal(db, key)
    if key in DEFAULT_SETTINGS:
        return get_setting(db, key, DEFAULT_SETTINGS[key])
    return get_setting(db, users.personal_key_for(user_id, key), default)


# the first part of a settings key that's the app's own, never a plugin id's
_RESERVED = ("plugin", "plugin-personal", "user", "jobs")


def set_personal_setting(db: "Session", user_id: int, key: str, value: object) -> None:
    """Save someone's own copy of a setting of the plugin's (None removes it). Only a key "<plugin id>:<what>"
    (never one of the app's: those go through Settings, which checks them), else ValueError. For a secret
    (a token), ctx.user_settings: a backup leaves those out. Not committed. Plugin API 83."""
    from app import users
    from app.db import set_setting
    from app.models import Setting

    head, sep, rest = key.partition(":")
    if not sep or not head or not rest or head in _RESERVED or key in DEFAULT_SETTINGS:
        raise ValueError(f"{key!r}: a plugin's own key is \"<plugin id>:<what>\" (the app's go through Settings)")
    full = users.personal_key_for(user_id, key)
    if value is None:
        row = db.get(Setting, full)
        if row is not None:
            db.delete(row)
            db.flush()  # read again in this session, it's gone
        return
    set_setting(db, full, value)


def plugin_series(db: "Session", plugin_id: str) -> "list[ColumnElement[bool]]":
    """SQL conditions on Series for the ones the plugin may use: not those of the libraries it's switched off for
    (Settings → Libraries, Plugin API 113, #649); [] while it's on for all of them. For every query of your own (a
    row, a page, a job), next to what the person may see: .filter(*visible_series(db, request),
    *plugin_series(db, "my-plugin")). Say per_library = True once they all have it."""
    from app.plugins import manager

    return manager.plugin_series(db, plugin_id)


def plugin_works_on(db: "Session", plugin_id: str, series_id: int) -> bool:
    """Whether the plugin is on for this one series' library (Plugin API 113, #649), e.g. in a job that queued it
    a while ago or a route of your own. For many series, plugin_series()."""
    from app.plugins import manager

    return plugin_id not in manager.off_for(db, [series_id]).get(series_id, ())


def scan_library(library_id: int | None = None) -> None:
    """Scan every library folder (None) or one (a Library's id) in the background, like Settings → Scan (Plugin
    API 79, #486): new and changed files are read, missing ones hidden. Raises ScanBusy while a scan runs, KeyError
    for a Library that isn't there; on_scan_finished says when it's done."""
    from app.db import SessionLocal
    from app.models import Library
    from app.scanner import walker

    if library_id is not None:
        with SessionLocal() as db:
            if db.get(Library, library_id) is None:
                raise KeyError(library_id)
    if not walker.start_scan_in_background(library_id):
        raise walker.Busy("A library scan is running")


def asgi_app() -> "FastAPI":
    """The app as an ASGI application, to send it a request of its own (e.g. the MCP server calls the app's API
    as the person asking, through every plugin's middleware)."""
    from app.main import app

    return app


__all__ = [
    "Book",
    "Library",
    "Link",
    "PluginSeriesData",
    "Series",
    "SeriesExternalId",
    "SeriesMeta",
    "SeriesTag",
    "Shelf",
    "Tag",
    "SeriesRead",
    "SeriesTotal",
    "creators",
    "ART_ROLES",
    "Progress",
    "Bookmark",
    "SeriesState",
    "content_rating",
    "SessionLocal",
    "get_db",
    "get_setting",
    "set_setting",
    "has_table",
    "MAX_TRIES",
    "Throttle",
    "TooManyTries",
    "check_password",
    "hash_password",
    "ItemGuard",
    "own_host",
    "get_login_cookie",
    "set_login_cookie",
    "READING_MODES",
    "BOOK_VIEWS",
    "Parsed",
    "natural_key",
    "normalize_title",
    "BOOK_FORMATS",
    "TEXT_BOOK",
    "TEXT_EPUB",
    "book_label",
    "chapter_gaps",
    "display_title",
    "numberings",
    "poster_version",
    "series_lengths",
    "title_lang",
    "get_or_404",
    "Route",
    "visible_series",
    "visible_series_for",
    "get_visible_or_404",
    "hidden_from",
    "plugin_series",
    "plugin_works_on",
    "raise_progress",
    "safety_copy",
    "emit_reading_events",
    "status_of",
    "editions",
    "http",
    "ID_FIELDS",
    "ID_SITES",
    "clean_html",
    "has_script",
    "PosterError",
    "MAX_POSTER_BYTES",
    "library_pictures",
    "N_",
    "t",
    "tn",
    "Nn_",
    "READING_STATUSES",
    "DEFAULT_SETTINGS",
    "PERSONAL_SETTINGS",
    "ScanBusy",
    "scan_folder",
    "scan_library",
    "rescan_series",
    "read_only_mount",
    "clean_query",
    "AllProvidersDown",
    "AllProvidersRefused",
    "enqueue_unmatched",
    "sources_in_order",
    "app_version",
    "all_users",
    "personal_setting",
    "set_personal_setting",
    "asgi_app",
    "stored_now",
    "stored_time",
]
