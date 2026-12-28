"""What plugins add to the web app: an API of their own and UI in the page (Plugin API 7).

- `Plugin.router` (a FastAPI APIRouter) answers /api/plugins/<id>/api/<its paths>. Only while the
  plugin is on; a switched-off plugin's API answers 404. Handlers get the plugin's `ctx` with
  `ctx: Context = Depends(plugin_ctx)` (its database session is `ctx.db`; commit what you change).
- `Plugin.html` puts markup into the page's slots (SLOTS below): `{{ slot("<name>") }}` in the page's
  templates, `<!-- slot:<name> -->` in a plugin's own markup (a slot it holds for others).
  It's Alpine.js markup like the rest of the page, so it can use `$store.app` and the helpers on
  `window.MangaVibe` (plugins.js).
- `Plugin.js` is served at /plugins/<id>.js and runs after the app's own scripts. It registers its stores and
  components in `MangaVibe.onStart(fn)`. One file per plugin: a mistake in one doesn't stop the
  others or the app.

The page is put together from Jinja templates (app/web/templates/, page.html first) with the
switched-on plugins when it loads (issue #213). Switching one on or off later adds or takes out its
markup in place (plugins.js, from GET /api/plugins/<id>/ui); no reload.
"""

import html as html_lib
import json
import logging
import re
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import (
    BaseLoader,
    Environment,
    FileSystemLoader,
    StrictUndefined,
    TemplateNotFound,
    pass_context,
    select_autoescape,
)
from jinja2.runtime import Context as TemplateContext
from markupsafe import Markup
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import branding, config, i18n
from app.db import SessionLocal
from app.i18n import N_  # written as N_( so `python -m app.i18n` finds the texts
from app.plugins import SERIES_SLOTS, Context, Page, Plugin, manager, per_library_of, plugin_jobs

type SourceInfo = tuple[str, str | None, Callable[[], bool] | None]  # what a jinja loader's get_source() gives
type Attention = list[tuple[Plugin, dict]]  # [(plugin, its Needs attention list)]

log = logging.getLogger("mangavibe.plugins")

# the page's templates: page.html, and the shell, views, Settings sections, sheets and dialogs it includes
TEMPLATES_DIR = config.WEB_DIR / "templates"


def plugin_templates(plugin_id: str) -> Path | None:
    """A folder plugin's templates/ folder (next to its __init__.py), or None."""
    path = manager.paths.get(plugin_id)
    folder = path.parent / "templates" if path is not None and path.name == "__init__.py" else None
    return folder if folder is not None and folder.is_dir() else None


class PageLoader(BaseLoader):
    """The page's templates (TEMPLATES_DIR), and plugins' own: "@<plugin id>/<path>" is <path> in that
    plugin's templates/ folder (Plugin API 17), e.g. "@cards/views/card.html". A plugin's template can
    extend another plugin's, e.g. the built-in card: {% extends "@cards/views/card.html" %}."""

    def __init__(self, folder: Path) -> None:
        self.core = FileSystemLoader(folder)

    def get_source(self, environment: Environment, template: str) -> SourceInfo:
        if not template.startswith("@"):
            return self.core.get_source(environment, template)
        plugin_id, _, rest = template[1:].partition("/")
        folder = plugin_templates(plugin_id)
        if folder is None or not rest:
            raise TemplateNotFound(template)
        return FileSystemLoader(folder).get_source(environment, rest)


# Compiled once and kept; auto_reload looks at the files' times, so an edited template shows on the next
# load (cheap, and what you want while working on the page). Autoescape: text a template puts in is
# escaped unless marked safe (plugin markup is, by slot()). StrictUndefined: a misspelt name is an
# error, not an empty place (a test renders the page)
templates = Environment(
    loader=PageLoader(TEMPLATES_DIR),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    auto_reload=True,
)


def _markup(text: str, values: dict) -> Markup:
    """A translated text for a template: escaped, with its {name} placeholders filled; a value that's markup
    (e.g. '<code>…</code>'|safe) goes in as it is, anything else escaped."""
    return Markup(i18n.fill(str(html_lib.escape(text, quote=True)), {k: Markup.escape(v) for k, v in values.items()}))


def _t(msgid: str, **values: object) -> Markup:
    return _markup(i18n.catalog(i18n.current()).gettext(msgid), values)


def _tn(singular: str, plural: str, n: int, **values: object) -> Markup:
    return _markup(i18n.catalog(i18n.current()).ngettext(singular, plural, n), {"n": n, **values})


# t(text) and tn(singular, plural, n) in every template: the text in the page's language (app/i18n.py, #263).
# t(text, name=markup|safe) puts markup (e.g. a <code>) into a {name} of the sentence
templates.globals.update(t=_t, tn=_tn)


def _brand() -> dict[str, Any]:
    with SessionLocal() as db:
        return branding.state(db)


# brand() in every template: the server's name, logo and favicon (app/branding.py state(), #603); in the page
# it's $store.app.brand. A nav draws them with brand_mark() of ui/macros.html
templates.globals.update(brand=_brand)


def _look(safe: bool) -> dict[str, Any]:
    from app.api.look import page_look  # it needs system.py, which needs this module

    with SessionLocal() as db:
        return page_look(db, safe)


# look(safe) in page.html: the person's theme, colours, corners and font for the first paint (#604)
templates.globals.update(look=_look)

# The views a plugin can replace (Plugin API 17): name -> the job, its template in the plugin's
# templates/ folder, the slots it must keep (other plugins put things there) and what they're for.
VIEWS = {
    "card": {
        "job": "view:card",
        "template": "views/card.html",
        "layouts": ("library", "continue"),
        "slots": {"card-badges": "badges on the cards"},
    },
    "library": {
        "job": "view:library",
        "template": "views/library.html",
        "slots": {
            "library-tools": "buttons in the ⋯ menu",
            "library-filters": "buttons with the filters on",
            "select-menu": "entries in multi-select's ⋯ menu",
            "library-end": "the library's dialogs",
            "card-badges": "badges on the cards",
        },
    },
    "continue": {
        "job": "view:continue",
        "template": "views/continue.html",
        "slots": {"continue-top": "what goes above Continue reading", "card-badges": "badges on the cards"},
    },
    # Plugin API 30 (issue #291): the Home page's rows
    "home": {
        "job": "view:home",
        "template": "views/home.html",
        "slots": {"home-end": "what goes after Home's rows", "card-badges": "badges on the cards"},
    },
    "series": {
        "job": "view:series",
        "template": "views/series.html",
        "slots": {
            "series-actions": "buttons next to Continue",
            "series-menu": "entries in the ⋯ menu",
            "series-panels": "panels on the series page",
            "series-end": "wide panels and dialogs",
            "book-row": "labels and buttons on the books",
        },
    },
    # Plugin API 20 (issue #208): the dialogs, the top bar and Settings' sections
    "edit": {
        "job": "dialog:edit",
        "template": "views/edit.html",
        "slots": {"series-edit": "fields in the Edit dialog (e.g. a series' library)"},
    },
    "fix-match": {"job": "dialog:fix-match", "template": "views/fix-match.html", "slots": {}},
    # parts: what the page gives the view and it must keep, else the built-in one is drawn (Settings, and
    # with it Settings -> Plugins, always one tap away)
    "nav": {
        "job": "view:nav",
        "template": "views/nav.html",
        "slots": {"topbar": "buttons in the top bar (e.g. the account menu)"},
        "parts": {"settings_link": "the Settings button"},
        "menu": True,  # given nav_items() too: the person's menu (#606, Plugin API 103), see part_functions()
        # given too, but leaving it out is only a warning: the notifications bell and its panel (Plugin API 86)
        "optional_parts": {"notifications_bell": "the notifications bell"},
    },
    # optional: nothing is drawn while no plugin does the job (the section and its menu entry are gone)
    "settings-library": {
        "job": "settings:library",
        "template": "views/settings-library.html",
        "optional": True,
        "slots": {"folder-row": "what plugins show for each folder (e.g. its library)"},
    },
    "settings-display": {
        "job": "settings:display",
        "template": "views/settings-display.html",
        "optional": True,
        "slots": {},
    },
    "settings-reader": {
        "job": "settings:reader",
        "template": "views/settings-reader.html",
        "optional": True,
        "slots": {},
    },
    "settings-metadata": {
        "job": "settings:metadata",
        "template": "views/settings-metadata.html",
        "optional": True,
        "slots": {},
    },
    "settings-updates": {
        "job": "settings:updates",
        "template": "views/settings-updates.html",
        "optional": True,
        "slots": {},
    },
}
# the jobs the page draws: switching a plugin that does one of them reloads the page (settings.js)
PAGE_JOBS = {spec["job"] for spec in VIEWS.values()}

# where plugin markup can go: slot name -> where it is in the page
SLOTS = {
    "topbar": "the top bar, before the Settings button (e.g. the account menu)",
    "home-top": "above the library grid, Continue reading and Home (e.g. the library tabs)",
    "home-end": "the Home page, after its rows",
    # drawn by nav_items() (nav_menu), where each plugin's is an entry the person can move and hide (#606)
    "nav-items": "the menu, after Library and Continue (e.g. the libraries); a nav may leave it out",
    "library-tools": 'the library page\'s ⋯ menu, a row each (class="tool")',
    "library-filters": "the row of filters on, after Clear all (shown while filters are on)",
    "select-menu": "the ⋯ menu of the library's multi-select (can use bulk() and selCount)",
    "library-end": "the end of the library page: its dialogs (can use bulk() and selCount)",
    "series-edit": "the series Edit dialog's fields, saved with Save (events edit-open/-changed/-save)",
    "series-actions": "the series page's Continue button and dropdowns, after them (can use s: the series)",
    "series-menu": "the series page's ⋯ menu (admins), before Delete (can use s and menuOpen)",
    "series-panels": "the series page's side column of panels, after Plugin tools (can use s)",
    "series-end": "the end of the series page, after the Books panel: wide panels and dialogs (s, books)",
    "book-row": "each book in the series page's Books list, before its buttons (can use b: the book, s)",
    "card-badges": "each series card's poster in the library, Continue and Home (can use s: the card's series)",
    "continue-top": "the Continue reading page, above its grid",
    "settings": "Settings' pages: a plugin's own (MangaVibe.settingsPage), shown with section === '<key>'",
    "folder-row": "each folder in Settings → Library folders (can use l: the folder)",
    "attention-tabs": "above Needs attention's lists: tabs for its parts (attention_part(); part, pickPart(key), "
    "partCount(key))",
    "attention-note": "under the explanation of a Needs attention list",
    "plugin-page": "a plugin's page in Settings, after its On switch (can use plugin: its entry in GET /api/plugins)",
    "sheets": "the end of the page, for sheets and dialogs of the plugin's own",
    # filled from plugins' html["page:<key>"] (their `pages`, Plugin API 66), each page in a box of its own
    # shown while it's open: a plugin doesn't put markup here itself
    "pages": "plugins' own pages (#/p/<key>): their html['page:<key>'], shown with page === '<key>'",
    # slots in plugins' own markup (a plugin's markup can hold a slot that others fill)
    "account-row": "each account in Settings → Accounts (accounts plugin; can use a: the account)",
}


def with_ui(plugin: Plugin) -> bool:
    return bool(plugin.js or plugin.html)


def page_plugins(safe: bool = False) -> list[Plugin]:
    """The plugins whose markup, scripts and styles the page gets. Safe mode (/?safe=1, Plugin API 15):
    only the built-in ones, so a broken plugin of the owner's own can be switched off. On the server
    every plugin keeps running."""
    return [p for p in manager.enabled() if not safe or manager.is_builtin(p.id)]


def render_index(safe: bool = False, template: str = "page.html") -> str:
    """The app's page (templates/page.html) with the switched-on plugins' markup in its slots and their
    scripts. Safe mode: only the built-in plugins'."""
    plugins = page_plugins(safe)
    # the built-in view plugins' scripts are always loaded, on or off: their view is the fallback, and a
    # plugin's view may extend theirs and use their components (e.g. seriesPage())
    found = list(plugins)
    for base in fallback_scripts():
        if not any(base is p for p in found):
            found.append(base)
    scripts = "\n".join(f'<script src="{script_url(p.id)}"></script>' for p in found if p.js)
    lists = attention_lists_of(plugins)
    menu, nav_entries = nav_menu(plugins)
    return templates.get_template(template).render(
        slot=slot_function(plugins),
        menu=menu,
        nav_entries=nav_entries,
        safe=safe,
        view=view,
        plugin_scripts=Markup(scripts),
        settings_pages=settings_pages(plugins),
        settings_categories=settings_categories(),
        attention_views=attention_views(lists),
        plugin_pages=plugin_pages(plugins),
        attention_lists=[
            {"key": spec["key"], "label": i18n.t(spec["label"]), "help": i18n.t(spec["help"]), "alert": spec["alert"]}
            for _, spec in lists
        ],
        lang=i18n.current(),
        i18n={**i18n.catalog(i18n.current()).to_json(), "languages": i18n.languages()},
    )


def nav_menu(plugins: list[Plugin]) -> tuple[dict, list[dict]]:
    """The person's menu (app/api/menu.py state(), #606) and its entries in their order, for nav_items(): the
    app's own, what each plugin has in the nav-items slot, and their links. An entry's `rank` is its place in the
    default order, for menu.js (arrangeMenu)."""
    from app.api import menu

    with SessionLocal() as db:
        found = menu.state(db)
    entries: list[dict] = [
        {"id": "home", "name": i18n.t("Home"), "href": "#/", "icon": "home"},
        {"id": "library", "name": i18n.t("Library"), "href": "#/library", "icon": "library"},
        {"id": "continue", "name": i18n.t("Continue"), "href": "#/continue", "icon": "play"},
        *({"id": f"plugin:{box[0]}", "plugin_box": box} for box in slot_boxes("nav-items", plugins)),
        *({**link, "link": True} for link in found["links"]),
        {"id": "settings", "name": i18n.t("Settings")},
    ]
    for rank, e in enumerate(entries):
        e.update(rank=rank, hidden=e["id"] in found["hidden"], shown=found["names"].get(e["id"]))
        e.setdefault("link", False)
        e["box"], e["early"] = None, False
        if "plugin_box" in e:
            pid, markup, order = e["plugin_box"]
            more = f' data-rank="{rank}"' + (" hidden" if e["hidden"] else "")
            e["box"] = Markup(ui_box(pid, markup, order, more))
    by_id = {e["id"]: e for e in entries}
    arranged = [by_id[i] for i in menu.arranged(list(by_id), found["order"])]
    # the first three a bar shows (groups are for a column): the tabs on phones keep them (TABS_ROOM in menu.js, #635)
    in_bar = [e for e in arranged if not e["hidden"] and "nav-section" not in (e["box"] or "")]
    for e in in_bar[:3]:
        e["early"] = e["id"] == "settings"
    return found, arranged


def attention_lists_of(plugins: Iterable[Plugin]) -> Attention:
    """[(plugin, list)]: the Needs attention lists of these plugins (the attention:list job, #219)."""
    from app.api.attention import JOB, attention_lists

    return attention_lists([p for p in plugins if JOB in plugin_jobs(p, "provides")])


def attention_views(lists: Attention) -> Callable[[TemplateContext], Markup]:
    """attention_views() for Settings' attention frame: each list's rows, drawn by its plugin's template
    (templates/attention/<view>.html) or the plain one, shown while that list is open. A template that
    fails is logged and the plain one is drawn."""

    @pass_context
    def draw(ctx: TemplateContext) -> Markup:
        out = []
        for p, spec in lists:
            plain = "settings/attention-plain.html"
            name = f"@{p.id}/attention/{spec['view']}.html" if spec.get("view") else plain
            try:
                markup = templates.get_template(name).render(ctx.get_all())
            except Exception:
                log.exception("Plugin %s: its %s list's template failed", p.id, spec["key"])
                markup = templates.get_template(plain).render(ctx.get_all())
            # the key is a plain name (app/api/attention.py LIST_KEY_RE): safe in the attribute
            out.append(f"<template x-if=\"a && kind === '{spec['key']}'\">\n{markup}</template>")
        return Markup("\n".join(out))

    return draw


# Settings' categories (issue #436): #/settings is an overview with a card for each, its sections as links.
# A settings page says which one it's in (its `category`); one that doesn't, or names one that isn't here,
# goes under Plugins. Everyone sees a category they have a page in (the personal ones); the rest is admins'
SETTINGS_CATEGORIES = [
    {
        "key": "preferences",
        "label": N_("Preferences"),
        "icon": "palette",
        "description": N_("How MangaVibe looks and reads"),
    },
    {
        "key": "reading",
        "label": N_("My reading"),
        "icon": "book-open",
        "description": N_("Your collections, lists and reading, and where it comes from"),
    },
    {
        "key": "library",
        "label": N_("Library"),
        "icon": "library",
        "description": N_("Folders, libraries, metadata and what needs a look"),
    },
    {
        "key": "server",
        "label": N_("Server"),
        "icon": "settings",
        "description": N_("Accounts, activity, updates and backups"),
    },
    {"key": "plugins", "label": N_("Plugins"), "icon": "blocks", "description": N_("Add, update and set up plugins")},
]
SETTINGS_CATEGORY_KEYS = {c["key"] for c in SETTINGS_CATEGORIES}

# Settings' own pages, the core's: Plugins (how a broken plugin is switched off) and Backup (export and
# import, app/backup.py): both work whatever the plugins do
CORE_SETTINGS_PAGES = [
    {"key": "plugins", "label": N_("Plugins"), "icon": "blocks", "order": 50, "category": "plugins"},
    {"key": "backup", "label": N_("Backup"), "icon": "upload", "order": 70, "category": "server"},
]


def reserved_settings_key(key: object) -> bool:
    """Whether a page key is one of Settings' own addresses (#/settings/<key>), so a page with it could never
    open: the overview, a category's place on it, a plugin's page, Needs attention (Plugin API 65) and the old
    addresses of its lists (att-…, they go to its tabs). Or not a key at all."""
    return (
        not isinstance(key, str)
        or not key
        or key in ("overview", "attention")
        or key.startswith(("category-", "plugin-", "att-"))
    )


def settings_categories() -> list[dict]:
    """Settings' categories, in their order, with the labels in the page's language (#263)."""
    return [{**c, "label": i18n.t(c["label"]), "description": i18n.t(c["description"])} for c in SETTINGS_CATEGORIES]


def settings_pages(plugins: Iterable[Plugin]) -> list[dict]:
    """Settings' pages: the running plugins' `settings_pages` and the core's, by their order (Plugin API
    20). Each: key (the section, #/settings/<key>), label, icon, order, plugin, personal (everyone sees it,
    not only admins), android (only on Android phones), category (SETTINGS_CATEGORIES, Plugin API 64;
    "plugins" when it has none). The labels in the page's language (#263)."""
    out = [dict(p) for p in CORE_SETTINGS_PAGES]
    for plugin in plugins:
        for page in getattr(plugin, "settings_pages", None) or []:
            if reserved_settings_key(page.get("key")):
                log.warning(
                    "Plugin %s: its Settings page %r is left out: that key is one of Settings' own "
                    "addresses (overview, category-…, plugin-…, attention, att-…)",
                    plugin.id,
                    page.get("key"),
                )
                continue
            out.append({"order": 100, "personal": False, "android": False, **page, "plugin": plugin.id})
    for page in out:
        page["label"] = i18n.t(str(page.get("label", "")))
        category = page.get("category")  # anything else (a typo, a list) is Plugins, never a broken page
        if not isinstance(category, str) or category not in SETTINGS_CATEGORY_KEYS:
            page["category"] = "plugins"
    return sorted(out, key=lambda x: x["order"])


# --- pages of a plugin's own, outside Settings (Plugin API 66, issue #434) -----------------------

PAGE_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


def page_key_ok(key: object) -> bool:
    """A plugin page's key: PAGE_KEY_RE, and none of Settings' own addresses (reserved_settings_key): its old
    #/settings/<key> address goes to #/p/<key>, which mustn't take Needs attention or a category away."""
    return isinstance(key, str) and PAGE_KEY_RE.fullmatch(key) is not None and not reserved_settings_key(key)


def own_pages(plugin: Plugin, warn: bool = False) -> list[Page]:
    """The plugin's `pages` that can be drawn: a good key (page_key_ok), named once, with markup in its
    html["page:<key>"]. With `warn`, what's wrong with the others is logged."""
    out: list[Page] = []
    keys: set[str] = set()
    for page in getattr(plugin, "pages", None) or []:
        key = getattr(page, "key", None)
        if not isinstance(key, str) or not page_key_ok(key) or key in keys:
            if warn:
                log.warning(
                    "Plugin %s: its page %r is left out: a key is lower-case letters, digits and hyphens, "
                    "starting with a letter, named once, and not one of Settings' own (attention, "
                    "category-…, plugin-…, att-…)",
                    plugin.id,
                    key,
                )
            continue
        if not slot_entry(plugin.html.get(f"page:{key}"))[0]:
            if warn:
                log.warning(
                    'Plugin %s: its page %r is left out: it has no markup (html["page:%s"])', plugin.id, key, key
                )
            continue
        keys.add(key)
        out.append(page)
    return out


def page_owners(plugins: Iterable[Plugin], warn: bool = False) -> dict[str, Plugin]:
    """key -> the plugin whose page it is: the first of these plugins that has it."""
    owners: dict[str, Plugin] = {}
    for p in plugins:
        for page in own_pages(p, warn):
            if page.key not in owners:
                owners[page.key] = p
            elif warn:
                log.warning(
                    "Plugin %s: its page %r is left out: %s has a page with that key",
                    p.id,
                    page.key,
                    owners[page.key].id,
                )
    return owners


def page_info(plugin: Plugin, page: Page) -> dict:
    """A page for the browser (MV_PLUGIN_PAGES, GET /api/plugins/<id>/ui): key, label (in the page's
    language), icon, category ("" or one of SETTINGS_CATEGORIES: its row on Settings' overview), plugin."""
    # whatever a plugin put there (a list, None…) never breaks the page: anything else is no category, and
    # the label and icon are text
    category = getattr(page, "category", "")
    category = category if isinstance(category, str) and category in SETTINGS_CATEGORY_KEYS else ""
    label, icon = getattr(page, "label", ""), getattr(page, "icon", "")
    return {
        "key": page.key,
        "label": i18n.t(label if isinstance(label, str) and label else page.key),
        "icon": icon if isinstance(icon, str) else "",
        "category": category,
        "plugin": plugin.id,
    }


def contested_pages(ids: Iterable[str]) -> bool:
    """Whether a page of one of these plugins (switched on or off just now) has a key another running plugin
    has too. Who has it then depends on the order (page_owners), so the page loads again (settings.js) instead of
    adding or taking out markup in place."""
    keys = {page.key for i in ids if (p := manager.plugins.get(i)) is not None for page in own_pages(p)}
    return bool(keys) and any(page.key in keys for p in manager.enabled() if p.id not in ids for page in own_pages(p))


def plugin_pages(plugins: list[Plugin]) -> list[dict]:
    """The running plugins' own pages (page_info), each key once (the first plugin's)."""
    owners = page_owners(plugins, warn=True)
    return [page_info(p, page) for p in plugins for page in own_pages(p) if owners.get(page.key) is p]


def pages_markup(plugin: Plugin, owners: dict[str, Plugin]) -> str:
    """The plugin's pages for the "pages" slot: each page's html["page:<key>"] in a box shown while it's open
    (`page` is pluginPages()'s, plugins.js). Only the pages `owners` gives it (page_owners)."""
    # the key is checked (PAGE_KEY_RE): safe in the attributes
    return "\n".join(
        f'<div class="plugin-page" data-page="{page.key}" x-show="page === \'{page.key}\'">\n'
        f"{slot_entry(plugin.html[f'page:{page.key}'])[0].strip()}\n</div>"
        for page in own_pages(plugin)
        if owners.get(page.key) is plugin
    )


def slot_html(plugin: Plugin, owners: dict[str, Plugin] | None = None) -> dict[str, str | tuple[str, int]]:
    """The plugin's markup by slot: its html (not the page:<key> entries, nor "pages" given straight) and,
    in "pages", its pages' (pages_markup; `owners` defaults to the plugin's own)."""
    out: dict[str, str | tuple[str, int]] = {
        slot: slot_part(plugin, slot) for slot in plugin.html if slot in SLOTS and slot != "pages"
    }
    markup = pages_markup(plugin, owners if owners is not None else page_owners([plugin]))
    if markup:
        out["pages"] = markup
    return out


def slot_part(plugin: Plugin, slot: str) -> tuple[str, int]:
    """The plugin's markup for a slot and its order. In one about a series (SERIES_SLOTS) it's only there for the
    series the plugin is on for (#649): made when that's so, not just hidden, so its components don't start."""
    markup, order = slot_entry(plugin.html[slot])
    if markup and slot in SERIES_SLOTS and per_library_of(plugin):
        on = html_lib.escape(f"MangaVibe.worksOn({json.dumps(plugin.id)}, s)")
        markup = f'<template x-if="{on}"><div class="plugin-part">\n{markup.strip()}\n</div></template>'
    return markup, order


def slot_function(plugins: list[Plugin], used: set[str] | None = None) -> Callable[[str], Markup]:
    """slot("<name>") for the templates: the slot with these plugins' markup in it. A name that isn't
    in SLOTS is an error, so a typo in a template fails the page (and its test) instead of leaving a
    slot nobody fills. `used` collects the names asked for (a view's missing slots)."""

    def slot(name: str) -> Markup:
        if name not in SLOTS:
            raise ValueError(f"No slot {name!r}: add it to SLOTS in app/plugins/web.py")
        if used is not None:
            used.add(name)
        return Markup(slot_markup(name, plugins))

    return slot


# --- views a plugin can replace (Plugin API 17, issue #205) -------------------------------------


def base_views() -> list[Plugin]:
    """The built-in plugins that draw the views, on or off: the fallback, and what other views extend.
    Their scripts are always in the page (and served: /plugins/<id>.js)."""
    found = [manager.builtin_for(spec["job"]) for spec in VIEWS.values()]
    return [p for i, p in enumerate(found) if p is not None and not any(p is q for q in found[:i])]


def fallback_scripts() -> list[Plugin]:
    """The built-in plugins whose scripts are in the page on or off: the view plugins (base_views) and the
    image reader (#211), the fallback when the plugin doing reader:images fails."""
    found = base_views()
    reader = manager.builtin_for("reader:images")
    return found + [reader] if reader is not None and not any(reader is p for p in found) else found


def view_plugins(name: str, safe: bool = False) -> list[Plugin]:
    """Who draws view `name`, in order: the running plugin doing its job (not in safe mode, unless it's
    built in), then the built-in one as the fallback. An optional view (a Settings section) nobody does
    isn't drawn at all."""
    spec = VIEWS[name]
    if spec.get("optional") and manager.provider_of(spec["job"]) is None:
        return []
    return [p for p in manager.doing(spec["job"]) if not safe or manager.is_builtin(p.id)]


def part_functions(spec: dict, used: set[str], entries: list[dict]) -> dict[str, Callable[..., Any]]:
    """The parts the page gives a view (e.g. settings_link()), each noting in `used` that it was drawn. A nav also
    gets nav_items(): the person's menu (`entries`: nav_menu()'s), Settings in it unless settings=False."""
    macros = templates.get_template("ui/macros.html").module

    def part(name: str) -> Callable[..., Any]:
        def draw(*args: Any, **kwargs: Any) -> Any:  # e.g. settings_link(nav=True)
            used.add(name)
            return getattr(macros, f"{name}_markup")(*args, **kwargs)

        return draw

    def nav_items(settings: bool = True) -> Any:
        if settings:
            used.add("settings_link")
        return part("nav_items")([e for e in entries if settings or e["id"] != "settings"])

    out = {name: part(name) for name in [*spec.get("parts", {}), *spec.get("optional_parts", {})]}
    return {**out, "nav_items": nav_items} if spec.get("menu") else out


def draw_view(plugin: Plugin, spec: dict, context: dict) -> tuple[Markup, set[str], set[str]]:
    """The view's markup from this plugin, and the slots and parts it drew. Raises what the template does."""
    slots: set[str] = set()
    parts: set[str] = set()
    page_slot = context["slot"]

    def slot(name: str) -> Markup:  # the page's slots, noting which this view keeps
        slots.add(name)
        return page_slot(name)

    markup = templates.get_template(f"@{plugin.id}/{spec['template']}").render(
        {**context, "slot": slot, **part_functions(spec, parts, context.get("nav_entries") or [])}
    )
    return Markup(markup), slots, parts


@pass_context
def view(ctx: TemplateContext, name: str, **values: object) -> Markup:
    """{{ view("card", layout="library") }} in the page's templates: the view's markup from the plugin
    doing its job (its templates/views/<name>.html), rendered with the page's context and `values`. A
    template that's missing or fails, or leaves out a part it must keep (the top bar's Settings button),
    is logged and the built-in plugin's is used instead, so a broken view never breaks the page. Standing in
    while it's switched off, that one's CSS isn't in /custom.css, so its markup brings it."""
    spec = VIEWS[name]
    tried = []
    safe = ctx.get("safe", False)
    for p in view_plugins(name, safe):
        try:
            markup, _, parts = draw_view(p, spec, {**ctx.get_all(), **values})
            missing = set(spec.get("parts", {})) - parts
            if missing:
                raise ValueError(f"it leaves out {', '.join(sorted(missing))}, which it must keep")
            if p.css and not any(p is q for q in page_plugins(safe)):
                return Markup('<link rel="stylesheet" href="/plugins/{}.css">\n').format(p.id) + markup
            return markup
        except Exception:  # a plugin's template: whatever it does wrong, the page still draws
            tried.append(p.id)
            log.exception("Plugin %s: its %s view failed", p.id, name)
    if not tried:
        return Markup("")  # an optional view nobody does
    raise RuntimeError(f"No plugin could draw the {name} view (tried {', '.join(tried)})")


LOG_AGAIN = 3600  # seconds before the same failure is logged again
# (plugin id, what failed, the error's kind, the file and line that raised it) -> time.monotonic() when logged
_logged: dict[tuple[str, str, str, str, int], float] = {}


def log_failure(plugin: Plugin, what: str, e: Exception) -> None:
    """Log a plugin's failure with its traceback, the same one at most once in LOG_AGAIN seconds: for what
    the Plugins page asks again every few seconds. The same one is the same kind from the same line; its
    text may differ each time ("retry in 41s")."""
    file, line = "", 0
    if frames := traceback.extract_tb(e.__traceback__):
        file, line = frames[-1].filename, frames[-1].lineno or 0
    key, now = (plugin.id, what, type(e).__name__, file, line), time.monotonic()
    if key not in _logged or now - _logged[key] >= LOG_AGAIN:
        _logged[key] = now
        log.error("Plugin %s: %s failed", plugin.id, what, exc_info=e)


def view_warnings(plugin: Plugin) -> list[str]:
    """What's wrong with the views this plugin draws, for Settings -> Plugins: a template that's
    missing or doesn't render, or a slot it leaves out (other plugins' markup there won't show)."""
    out: list[str] = []
    jobs = plugin_jobs(plugin, "provides")
    for name, spec in VIEWS.items():
        if spec["job"] not in jobs:
            continue
        used: set[str] = set()
        parts: set[str] = set()
        try:
            for layout in spec.get("layouts", (None,)):
                _, slots, drawn = draw_view(
                    plugin,
                    spec,
                    {"slot": slot_function([]), "safe": False, "view": view, "layout": layout, "settings_pages": []},
                )
                used |= slots
                parts |= drawn
        except TemplateNotFound:
            out.append(f"Its {name} view has no templates/{spec['template']}: the built-in one is used")
            continue
        except Exception as e:  # noqa: BLE001 - a plugin's template: whatever it does wrong is its warning
            log_failure(plugin, f"its {name} view", e)
            out.append(f"Its {name} view fails ({type(e).__name__}, see the server's log): the built-in one is used")
            continue
        for part, what in spec.get("parts", {}).items():
            if part not in parts:
                out.append(
                    f"Its {name} view leaves out {part}() ({what}), which it must keep: the built-in one is used"
                )
        for part, what in spec.get("optional_parts", {}).items():
            if part not in parts:
                out.append(
                    f"Its {name} view leaves out {part}() ({what}), so nobody can see or read their notifications"
                )
        for slot, what in spec["slots"].items():
            if slot not in used:
                who = [p.name for p in manager.enabled() if slot in p.html]
                out.append(
                    f"Its {name} view leaves out the {slot} slot, so {what}"
                    + (f" ({', '.join(who)})" if who else "")
                    + " won't show"
                )
    return out


def slot_markup(slot: str, plugins: list[Plugin], nested: bool = True) -> str:
    """One slot with the plugins' markup in it, each in a box of its own so it can be taken out
    (plugins.js), in their order. The slot stays in the page (display: contents), so a plugin switched on
    later can be added to it. A plugin's markup can hold slots for others (e.g. account-row): with
    `nested`, those are filled too (one level)."""
    parts = [ui_box(*box) for box in slot_boxes(slot, plugins, nested)]
    return f'<div class="plugin-slot" data-slot="{slot}">{"".join(parts)}</div>'


def slot_boxes(slot: str, plugins: list[Plugin], nested: bool = True) -> list[tuple[str, str, int]]:
    """What goes in a slot, in order: [(plugin id, its markup, its order)] (slot_markup)."""
    if slot == "pages":  # the plugins' own pages (Plugin API 66)
        owners = page_owners(plugins)
        entries = [(p.id, pages_markup(p, owners), DEFAULT_ORDER) for p in plugins]
    else:
        entries = [(p.id, *slot_part(p, slot)) for p in plugins if slot in p.html]
    return [
        (pid, fill_slots(m, plugins) if nested else m, order)
        for pid, m, order in sorted(entries, key=lambda e: e[2])
        if m
    ]


def fill_slots(markup: str, plugins: list[Plugin]) -> str:
    """Put the plugins' markup into the slots of a plugin's own markup: `<!-- slot:<name> -->` there
    (the page's templates use slot() instead). The markup put in isn't searched again."""
    for slot in SLOTS:
        if f"<!-- slot:{slot} -->" in markup:
            markup = markup.replace(f"<!-- slot:{slot} -->", slot_markup(slot, plugins, nested=False))
    return markup


def ui_box(plugin_id: str, markup: str, order: int, more: str = "") -> str:
    """`more`: attributes of the box's own, as markup."""
    return (
        f'\n<div class="plugin-ui" data-plugin="{html_lib.escape(plugin_id)}" data-order="{order}"{more}>'
        f"\n{markup.strip()}\n</div>"
    )


DEFAULT_ORDER = 50


def slot_entry(value: str | tuple[str, int] | None) -> tuple[str, int]:
    """A plugin's html for a slot: "<markup>", or ("<markup>", order) to choose where it goes among the
    other plugins' (lower first; DEFAULT_ORDER when not given). The same order keeps the plugins' order."""
    if isinstance(value, (tuple, list)):
        markup, order = value
        return markup or "", int(order)
    return value or "", DEFAULT_ORDER


def script_url(plugin_id: str) -> str:
    return html_lib.escape(f"/plugins/{quote(plugin_id)}.js")


def ui_of(plugin: Plugin, safe: bool = False) -> dict:
    """What a plugin adds to the page, for switching it on without reloading (plugins.js). safe: the page is in
    safe mode (/?safe=1), drawn with only the built-in plugins (page_plugins)."""
    others = [p for p in manager.enabled() if p is not plugin]
    # its pages, unless a plugin before it in the page has one with the same key: the same owners as the
    # page load gives (switching one of two such plugins on or off reloads the page: contested_pages)
    running = page_plugins(safe)
    if not any(p is plugin for p in running):
        running.append(plugin)
    owners = page_owners(running)
    slots = {slot: slot_entry(value) for slot, value in slot_html(plugin, owners).items()}
    return {
        "html": {slot: fill_slots(markup, others) for slot, (markup, _) in slots.items() if markup},
        "order": {slot: order for slot, (markup, order) in slots.items() if markup},
        "pages": [page_info(plugin, page) for page in own_pages(plugin) if owners.get(page.key) is plugin],
        "js": f"/plugins/{quote(plugin.id)}.js" if plugin.js else None,
        "css": f"/plugins/{quote(plugin.id)}.css" if plugin.css else None,
    }


def plugin_ctx(request: Request) -> Iterator[Context]:
    """FastAPI dependency for a plugin's own routes: its `ctx`, with a database session."""
    with SessionLocal() as db:
        yield Context(request.scope["mangavibe.plugin"], db)


class PluginMiddleware:
    """Puts the switched-on plugins' `middleware` in front of every request (e.g. the libraries
    plugin's password check). The chain is rebuilt only when that set of plugins changes, so switching
    one off takes effect at once and costs nothing per request otherwise."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._key: tuple[int, ...] = ()
        self._chain = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        found = sorted(
            ((p, p.middleware) for p in manager.enabled() if p.middleware is not None),
            key=lambda pm: pm[0].middleware_order,
        )  # e.g. accounts (0) first: who is asking
        key = tuple(id(p) for p, _ in found)
        if key != self._key:
            chain = self.app
            for _, middleware in reversed(found):
                chain = middleware(chain)
            self._key, self._chain = key, chain
        await self._chain(scope, receive, send)


class PluginApi:
    """Mounted at /api/plugins/{plugin_id}/api: hands the request to that plugin's router.
    Looked up on every request, so "Reload plugins" and switching one off take effect at once."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        plugin = manager.get(scope.get("path_params", {}).get("plugin_id", ""))
        if plugin is None or plugin.router is None:
            response = JSONResponse({"detail": "No such plugin, or it is switched off"}, status_code=404)
            return await response(scope, receive, send)
        scope["mangavibe.plugin"] = plugin
        await plugin.router(scope, receive, send)
