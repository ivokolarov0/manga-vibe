"""What each of the app's settings can be: one rule per key of DEFAULT_SETTINGS (app/api/system.py), which
PUT /api/settings runs before it saves anything (#552). A rule gives back the value to save, or raises
SettingError with a text for people that says which setting it's about.

The choices here are the ones Settings offers (SETTING_ROWS in settings-parts.js; tests/test_setting_rules.py
compares them): a new choice goes in both. Values saved before there was a rule aren't touched."""

import math
import re
from collections.abc import Callable
from typing import Any

from app import i18n
from app.i18n import t

type Rule = Callable[[str, Any], Any]  # (setting, value) -> the value to save


class SettingError(ValueError):
    """The value isn't one the setting can have; the text is shown to the person."""


# --- the kinds of settings ----------------------------------------------------------------------


def number(v: Any) -> float | None:
    """v as a number (int when whole), "5" too; None when it isn't one: true, text, NaN, Infinity (which
    JSON bodies may carry)."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        n = float(v)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(n):
        return None
    return int(n) if n.is_integer() else n


def on_off(setting: str, v: Any) -> bool:
    if not isinstance(v, bool):
        raise SettingError(t("{setting}: true or false", setting=setting))
    return v


def one_of(*choices: str | int) -> Rule:
    """One of these. Those that are numbers can also be sent as text ("80", as a dropdown has them)."""

    def rule(setting: str, v: Any) -> str | int:
        n = number(v)
        for c in choices:
            if (isinstance(c, str) and v == c) or (isinstance(c, int) and n == c):
                return c
        raise SettingError(t("{setting}: one of {values}", setting=setting, values=", ".join(map(str, choices))))

    return rule


def whole(lo: int, hi: int) -> Rule:
    """A whole number within these."""

    def rule(setting: str, v: Any) -> int:
        n = number(v)
        if not isinstance(n, int) or not lo <= n <= hi:
            raise SettingError(t("{setting}: a whole number from {min} to {max}", setting=setting, min=lo, max=hi))
        return n

    return rule


# --- settings with a rule of their own ----------------------------------------------------------

# "Hide controls after" (reader_autohide): 0 is never, else at least half a second (shorter would hide the
# bars before they can be used) and at most an hour
AUTOHIDE_MIN, AUTOHIDE_MAX = 0.5, 3600


def _autohide(setting: str, v: Any) -> float:
    n = number(v)
    if n is None or not (n == 0 or AUTOHIDE_MIN <= n <= AUTOHIDE_MAX):
        raise SettingError(
            t("Hide controls after: 0 (never) or {min} to {max} seconds", min=AUTOHIDE_MIN, max=AUTOHIDE_MAX)
        )
    return n


def _language(setting: str, v: Any) -> str:
    """The browser's, or one there is now (the language plugins' and the owner's own .po files)."""
    return str(one_of("auto", *i18n.languages())(setting, v))


COLOR = re.compile(r"#[0-9a-f]{6}", re.I)


def _accent_color(setting: str, v: Any) -> str:
    """The look's own, or a colour as #rrggbb: nothing else, since it ends up in the page's styles."""
    if v == "default":
        return "default"
    if not isinstance(v, str) or not COLOR.fullmatch(v):
        raise SettingError(t("{setting}: default, or a colour like {example}", setting=setting, example="#ff7a45"))
    return v.lower()


def _home_layout(setting: str, v: Any) -> dict:
    from app.api.home import clean_layout  # it needs system.py, which needs this module

    if not isinstance(v, dict):
        raise SettingError(t("Home page rows: the lists of row ids order and hidden"))
    return clean_layout(v)


def _metadata_order(setting: str, v: Any) -> list[str]:
    if not isinstance(v, list) or len(v) > 100 or any(not isinstance(x, str) or not 0 < len(x) <= 64 for x in v):
        raise SettingError(t("Metadata sources' order: a list of plugin ids"))
    return list(dict.fromkeys(v))  # each once


def _search_replace(setting: str, v: Any) -> list[dict]:
    from app.metadata import names

    try:
        return names.clean_rules(v)
    except names.RuleError as e:
        raise SettingError(str(e)) from None


# the reader's keyboard shortcuts (#610): what a key can do, ACTIONS in app/web/static/js/keys.js
READER_ACTIONS = (
    "next",
    "previous",
    "down",
    "up",
    "screen_down",
    "screen_up",
    "first",
    "last",
    "fullscreen",
    "bookmark",
    "pages",
    "next_book",
    "previous_book",
    "controls",
    "auto_scroll",
    "faster",
    "slower",
)
MAX_KEYS = 8  # for one action
# as the browser names it (KeyboardEvent.key): one sign, or a name (ArrowRight), those also with Shift
_KEY = re.compile(r"(?:Shift\+)?[A-Za-z][A-Za-z0-9]{1,29}|\S")
_RESERVED_KEYS = {"Escape", "Tab", "F5", "F11", "F12", "Shift", "Control", "Alt", "Meta"}


def _reader_key(k: Any) -> str:
    if not isinstance(k, str) or not _KEY.fullmatch(k) or k.removeprefix("Shift+") in _RESERVED_KEYS:
        raise SettingError(t("Keyboard shortcuts: {key} can't be picked", key=str(k)[:40]))
    return k.upper() if len(k) == 1 and len(k.upper()) == 1 else k  # a letter is its capital


def _reader_keys(setting: str, v: Any) -> dict[str, list[str]]:
    """{action: [keys]}: only the actions the person changed, so the others follow the app's defaults. An empty
    list: no key does it."""
    if not isinstance(v, dict) or any(a not in READER_ACTIONS or not isinstance(keys, list) for a, keys in v.items()):
        raise SettingError(t("Keyboard shortcuts: a list of keys for each action"))
    if any(len(keys) > MAX_KEYS for keys in v.values()):
        raise SettingError(t("Keyboard shortcuts: at most {n} keys for one action", n=MAX_KEYS))
    return {a: list(dict.fromkeys(_reader_key(k) for k in keys)) for a, keys in v.items()}


# --- the table ----------------------------------------------------------------------------------

# The "per page" choices: they divide evenly by 2, 4, 5, 8 and 10 columns (120 also by 3, 6 and 12), so
# the last row of a page is full at most widths. Sizes saved before (30, 60) map to the next one up.
PAGE_SIZES = (40, 80, 120)
# a series page's books: covers, rows, books on a bookcase (#337), or every page of them as a small picture
BOOK_VIEWS = ("grid", "list", "shelf", "pages")
SCROLL_SPEEDS = range(1, 11)  # auto-scroll's speed steps (#399), image_reader.js SPEEDS
# Settings -> Display -> Bookshelf (#351): how the Shelf view stands its books, whole numbers within these
# (js/bookcase.js has the same): the turn in degrees (0 covers out ... 90 spines out), a book's height in
# px, how much of a cover the book before it hides in %, how high the eye is above the row in px; and
# the wood
SHELF_LIMITS = {"shelf_turn": (0, 90), "shelf_height": (160, 520), "shelf_overlap": (0, 55), "shelf_eye": (0, 420)}
SHELF_WOODS = ("oak", "walnut", "birch", "white")
# where the ribbon of the volume being read shows: on the face that shows more at the turn, or always the
# spine, or always the cover (both at once looked bad on a turned book)
SHELF_RIBBONS = ("auto", "spine", "cover")

RULES: dict[str, Rule] = {
    "language": _language,
    "title_language": one_of("english", "romaji", "native"),
    "theme": one_of("dark", "light", "auto"),
    "look": one_of("default", "black", "paper", "contrast"),
    "accent_color": _accent_color,
    "corners": one_of("square", "soft", "round"),
    "ui_font": one_of("default", "system", "readable"),
    "card_size": one_of("small", "medium", "large"),
    "grid_columns": one_of("auto", 4, 5, 6, 8, 10, 12),
    "page_width": one_of("contained", "full"),
    "page_width_series": on_off,
    "card_width": one_of("auto", 120, 140, 160, 180, 200, 240, 280, 320),
    "card_title": on_off,
    "card_line": one_of("status", "author", "year", "score", "none"),
    "card_pages": on_off,
    "card_unread": on_off,
    "card_progress": on_off,
    "card_marks": on_off,
    "card_favorite": on_off,
    "card_incomplete": on_off,
    "nav_position": one_of("bottom", "top"),
    "library_listing": one_of("lazy", "paged"),
    "library_page_size": one_of(*PAGE_SIZES),
    "library_view": one_of("grid", "list"),
    "series_book_view": one_of("grid", "list", "shelf"),  # "pages" is picked for a library or a series
    **{k: whole(lo, hi) for k, (lo, hi) in SHELF_LIMITS.items()},
    "shelf_wood": one_of(*SHELF_WOODS),
    "shelf_ribbon": one_of(*SHELF_RIBBONS),
    "home_layout": _home_layout,
    "reader_mode": one_of("paged", "vertical"),
    "reader_fit": one_of("screen", "width", "height", "original"),
    "reader_spread": one_of("off", "auto", "on"),
    "auto_fullscreen": on_off,
    "preload": one_of(2, 3, 4, 5, 8),
    "reader_autohide": _autohide,
    "reader_top_bar": one_of("hide", "always", "room"),
    "reader_drawer_side": one_of("right", "left"),
    "reader_tap_layout": one_of("default", "one-handed", "off"),
    # where the reader's thin progress line goes (#363): along that edge of the screen, or nowhere
    "reader_progress": one_of("bottom", "top", "left", "right", "hidden"),
    "reader_volume_keys": on_off,
    "overlay_opacity": one_of(100, 75, 50, 25, 0),
    "overlay_outline": one_of("off", "thin", "thick"),
    "reader_brightness": one_of(100, 85, 70, 55, 40),
    "reader_contrast": one_of(75, 100, 125, 150),
    "reader_colors": one_of("normal", "dark", "warm", "dark-warm"),
    "reader_crop": one_of("off", "on"),
    "reader_wide": one_of("whole", "split", "turn"),
    "reader_split_order": one_of("right", "left", "auto"),
    "reader_scroll_speed": one_of(*SCROLL_SPEEDS),
    "reader_scroll_touch": one_of("resume", "pause"),
    "reader_keys": _reader_keys,
    "auto_match": on_off,
    "match_threshold": whole(0, 100),
    "metadata_order": _metadata_order,
    "search_replace": _search_replace,
    "include_adult": on_off,
    "auto_update": on_off,
}


def checked(values: dict[str, Any]) -> dict[str, Any]:
    """The settings as they're saved; SettingError for the first that has a value it can't have."""
    return {k: RULES[k](k, v) for k, v in values.items()}
