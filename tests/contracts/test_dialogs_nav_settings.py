"""Plugin API 20 (issue #208): the Edit and Fix match dialogs, the top bar and Settings' sections as
plugins. A top bar without the Settings button gets the built-in one instead; a Settings section whose
plugin is off is gone, menu entry and all; Settings -> Plugins can't be replaced.
"""

import json
import shutil
from pathlib import Path

import pytest

from tests.conftest import TMP, found

PLUGINS_DIR = TMP / "data" / "plugins"
BUILTIN = Path(__file__).resolve().parents[2] / "app" / "plugins" / "builtin"


def settings_menu(page):
    return [p["key"] for p in json.loads(found(r"window\.MV_SETTINGS_PAGES = (.*?);\s", page).group(1))]


def info(client, pid):
    return next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == pid)


def test_the_built_in_ones(client):
    page = client.get("/").text
    assert 'id="settings-link"' in page and 'data-slot="topbar"' in page  # the top bar, with Settings
    assert 'x-data="editSeries()"' in page and 'data-slot="series-edit"' in page
    assert 'x-data="fixMatch()"' in page and ':src="ownCover"' in page  # with the series' own cover to compare
    for section in ("library", "display", "reader", "app", "metadata", "plugins", "updates", "backup"):
        assert f"section === '{section}'" in page, section
    assert settings_menu(page) == ["library", "display", "app", "reader", "metadata", "plugins", "updates", "backup"]
    for pid in ("nav-sidebar", "edit-dialog", "fix-match-dialog", "settings-display", "settings-updates"):
        assert info(client, pid)["warnings"] == [], pid


def test_a_section_switched_off_is_gone(client):
    r = client.put("/api/plugins/settings-updates", json={"enabled": False})
    assert r.status_code == 200, r.text  # not a job the app needs
    try:
        page = client.get("/").text
        assert "section === 'updates'" not in page and "updates" not in settings_menu(page)
        assert "section === 'plugins'" in page  # the core's
    finally:
        client.put("/api/plugins/settings-updates", json={"enabled": True})


CODE = """
from app.plugins import Plugin

class Mine(Plugin):
    id = "{pid}"
    name = "Mine"
    category = "appearance"
    provides = {provides}
    settings_pages = {pages}
"""


@pytest.fixture
def mine(client, tmp_path):
    """mine(pid, provides, template_name, template, pages): a plugin of the test's own, switched on."""
    made = []

    def install(pid, provides, name, template, pages=()):
        folder = tmp_path / pid.replace("-", "_")
        (folder / "templates" / "views").mkdir(parents=True)
        code = CODE.format(pid=pid, provides=provides, pages=list(pages))
        (folder / "__init__.py").write_text(code, encoding="utf-8")
        (folder / "templates" / "views" / name).write_text(template, encoding="utf-8")
        shutil.copytree(folder, PLUGINS_DIR / folder.name)
        client.post("/api/plugins/reload")
        r = client.put(f"/api/plugins/{pid}", json={"enabled": True})
        made.append((folder.name, r.json().get("stopped", [])))
        return r

    yield install
    for name, stopped in made:
        for builtin in stopped:
            client.put(f"/api/plugins/{builtin}", json={"enabled": True})
        shutil.rmtree(PLUGINS_DIR / name)
    client.post("/api/plugins/reload")


def test_a_top_bar_without_settings_gets_the_built_in_one(client, mine, caplog):
    mine("my-nav", {"view:nav": 1}, "nav.html", '<header class="my-nav" x-data>{{ slot("topbar") }}</header>')
    page = client.get("/").text
    assert "my-nav" not in page and 'id="settings-link"' in page  # the built-in one
    # with its look, which /custom.css doesn't have while it's switched off
    link = '<link rel="stylesheet" href="/plugins/nav-sidebar.css">'
    assert page.count(link) == 1 and "with-sidebar" in client.get("/plugins/nav-sidebar.css").text
    assert "with-sidebar" not in client.get("/custom.css").text
    assert "leaves out settings_link" in caplog.text
    assert any("settings_link()" in w for w in info(client, "my-nav")["warnings"])


def test_a_top_bar_of_its_own(client, mine):
    mine(
        "my-nav",
        {"view:nav": 1},
        "nav.html",
        '<header class="my-nav" x-data>{{ slot("topbar") }}{{ notifications_bell() }}{{ settings_link() }}</header>',
    )
    page = client.get("/").text
    assert 'class="my-nav"' in page and 'id="settings-link"' in page and 'x-data="notifBell()"' in page
    assert "/plugins/nav-sidebar.css" not in page
    assert info(client, "my-nav")["warnings"] == []
    # safe mode: the sidebar, switched off, with its look
    safe = client.get("/?safe=1").text
    assert 'class="sidebar"' in safe and safe.count("/plugins/nav-sidebar.css") == 1
    client.get("/")


def test_a_top_bar_without_the_bell_is_still_drawn(client, mine):
    """notifications_bell() (Plugin API 86) is optional: a nav from before it still draws, with a warning."""
    mine(
        "my-nav",
        {"view:nav": 1},
        "nav.html",
        '<header class="my-nav" x-data>{{ slot("topbar") }}{{ settings_link() }}</header>',
    )
    page = client.get("/").text
    assert 'class="my-nav"' in page and "notifBell()" not in page
    warnings = info(client, "my-nav")["warnings"]
    assert len(warnings) == 1 and "notifications_bell()" in warnings[0]


def test_the_built_in_nav_has_the_bell(client):
    page = client.get("/").text  # the sidebar
    assert page.count('x-data="notifBell()"') == 1 and 'href="#i-bell"' in page


def test_the_notifications_page(client):
    """#/notifications has them all, with the panel's tabs and buttons; the panel's "View all" goes there."""
    page = client.get("/").text
    assert page.count('x-data="notifPage()"') == 1 and "$store.app.view === 'notifications'" in page
    assert 'class="notif-all" href="#/notifications"' in page
    assert page.count('class="notif-head"') == 2  # one inbox markup for both (ui/macros.html notif_inbox)


def test_the_sidebar(client, mine):
    """The app's navigation since the redesign (#303): on at first and the fallback, drawing the sidebar with
    Settings as an entry and the libraries in it. Picking another one (the Top bar plugin) switches it off."""
    from app.plugins import manager

    assert info(client, "nav-sidebar")["enabled"] is True
    assert getattr(manager.builtin_for("view:nav"), "id", None) == "nav-sidebar"
    page = client.get("/").text
    assert 'class="sidebar"' in page and 'class="with-sidebar"' in page
    assert page.count('id="settings-link"') == 1 and 'class="nav-label">Settings' in page
    assert 'data-slot="topbar"' in page
    # the libraries in the column (the nav-items slot), as well as their tabs (for phones)
    assert 'data-slot="nav-items"' in page and 'class="nav-section nav-libraries"' in page
    assert 'class="tabs shelf-tabs"' in page
    assert info(client, "nav-sidebar")["warnings"] == []
    r = mine("my-nav", {"view:nav": 1}, "nav.html", "<header x-data>{{ settings_link() }}</header>")
    assert r.status_code == 200, r.text
    assert "nav-sidebar" in r.json()["stopped"]
    nav_job = next(j for j in client.get("/api/plugins").json()["jobs"] if j["key"] == "view:nav")
    assert set(nav_job["plugins"]) >= {"my-nav", "nav-sidebar"} and nav_job["exclusive"]  # one "pick one" group
    page = client.get("/").text
    assert 'class="sidebar"' not in page and 'id="settings-link"' in page
    assert "nav-libraries" not in page  # it leaves the nav-items slot out
    assert getattr(manager.builtin_for("view:nav"), "id", None) == "nav-sidebar"  # still the fallback


def test_the_sidebar_takes_over_once_on_the_update(monkeypatch):
    """NEW_DEFAULTS: an install from before the redesign, where the top bar did the job nobody picked, gets
    the sidebar once; not when the owner picked the top bar, nor over a plugin they installed, nor twice. The
    top bar has a repo of its own now (MOVED): it's only installed for someone who picked it."""
    from sqlalchemy.orm import Session

    import app.db
    from app.plugins import MOVED, Plugin, PluginManager, manager

    class TopBar(Plugin):
        id = "nav"
        name = "Top bar"
        provides = {"view:nav": 1}

    class FakeDb(Session):  # settings in a dict (get_setting and set_setting are swapped below), no database
        def __init__(self, **settings):
            self.settings = settings

        def commit(self):
            pass

    def run(disabled, chosen=None, seen=None, mine=False):
        db = FakeDb(
            plugins_disabled=disabled,
            jobs_chosen=chosen or {},
            plugins_known=sorted(m.plugins),
            jobs_defaults_seen=seen or {},
        )
        m.disabled, m.chosen = set(disabled), dict(chosen or {})
        with monkeypatch.context() as mp:
            mp.setattr(m, "is_builtin", lambda pid: not (mine and pid == "nav"))
            changed = m._new_defaults(db, {*m.plugins, "nav"})
        return changed, m.disabled, db.settings["jobs_defaults_seen"]

    m = PluginManager()
    m.plugins, m.paths = {**manager.plugins, "nav": TopBar()}, dict(manager.paths)
    monkeypatch.setattr(app.db, "get_setting", lambda db, key, default=None: db.settings.get(key, default))
    monkeypatch.setattr(app.db, "set_setting", lambda db, key, value: db.settings.__setitem__(key, value))
    changed, off, seen = run(["nav-sidebar"])
    assert changed and "nav" in off and "nav-sidebar" not in off and seen == {"view:nav": "nav-sidebar"}
    changed, off, _ = run(["nav-sidebar"], seen={"view:nav": "nav-sidebar"})  # only once
    assert not changed and "nav-sidebar" in off
    changed, off, _ = run(["nav-sidebar"], chosen={"view:nav": "nav"})  # the owner picked the top bar
    assert not changed and "nav-sidebar" in off
    changed, off, _ = run(["nav-sidebar"], mine=True)  # a top bar the owner installed
    assert not changed and "nav-sidebar" in off
    # not built in any more, and waiting to be installed: only for someone who picked it
    del m.plugins["nav"]
    for disabled in (["nav-sidebar"], []):  # the sidebar known already, or new with this update
        m.moved = {"nav": MOVED["nav"]}
        changed, off, _ = run(disabled)
        assert changed and "nav" in off and "nav-sidebar" not in off and m.moved == {}
    m.moved = {"nav": MOVED["nav"]}
    changed, off, _ = run(["nav-sidebar"], chosen={"view:nav": "nav"})
    assert not changed and "nav" not in off and "nav" in m.moved
    m.moved = {"nav": MOVED["nav"]}
    changed, off, _ = run([], seen={"view:nav": "nav-sidebar"})  # decided on an earlier update
    assert not changed and "nav" in m.moved


def test_a_settings_section_of_its_own(client, mine):
    r = mine(
        "my-display",
        {"settings:display": 1},
        "settings-display.html",
        "<section x-show=\"section === 'display'\"><h2>My display</h2></section>",
        pages=[{"key": "display", "label": "Looks", "icon": "palette", "order": 20, "personal": True}],
    )
    assert "settings-display" in r.json()["stopped"]
    page = client.get("/").text
    assert "My display" in page and settings_menu(page).count("display") == 1


def settings_pages_of(page):
    return {p["key"]: p for p in json.loads(found(r"window\.MV_SETTINGS_PAGES = (.*?);\s", page).group(1))}


def test_settings_categories(client):
    """#/settings is an overview of the categories (issue #436): each page says which one it's in."""
    page = client.get("/").text
    cats = json.loads(found(r"window\.MV_SETTINGS_CATEGORIES = (.*?);\s", page).group(1))
    assert [c["key"] for c in cats] == ["preferences", "reading", "library", "server", "plugins"]
    assert all(c["label"] and c["description"] and c["icon"] for c in cats)
    pages = settings_pages_of(page)
    assert {k: p["category"] for k, p in pages.items()} == {
        "library": "library",
        "display": "preferences",
        "app": "preferences",
        "reader": "preferences",
        "metadata": "library",
        "plugins": "plugins",
        "updates": "server",
        "backup": "server",
    }
    # the overview's cards, and the breadcrumbs on a section's page
    assert 'class="settings-overview"' in page and 'x-for="c in categories"' in page
    assert 'class="settings-crumbs" aria-label="Breadcrumbs"' in page and 'aria-current="page"' in page
    assert "settings-nav" not in page  # no side menu any more
    # the plugins' pages in the browser say theirs too
    for script, category in (
        ("accounts/accounts.js", "server"),
        ("offline_reading/offline.js", "preferences"),
        ("libraries/libraries.js", "library"),
    ):
        text = (BUILTIN / script).read_text(encoding="utf-8")
        assert f'category: "{category}"' in text, script


def test_a_settings_page_without_a_category_is_under_plugins(client, mine):
    mine(
        "my-categories",
        {},
        "x.html",
        "",
        pages=[
            {"key": "mine", "label": "Mine", "icon": "star"},
            {"key": "mine2", "label": "Mine 2", "icon": "star", "category": "nonsense"},
            {"key": "mine4", "label": "Mine 4", "icon": "star", "category": ["reading"]},
            {"key": "mine3", "label": "Mine 3", "icon": "star", "category": "reading", "personal": True},
        ],
    )
    pages = settings_pages_of(client.get("/").text)
    assert pages["mine"]["category"] == "plugins" and pages["mine2"]["category"] == "plugins"
    assert pages["mine3"]["category"] == "reading" and pages["mine4"]["category"] == "plugins"


def test_a_settings_page_with_one_of_settings_own_addresses_is_left_out(client, mine, caplog):
    """#/settings/overview, category-…, plugin-…, attention, att-… are Settings' own: such a page could never open."""
    reserved = {"overview", "category-x", "plugin-x", "attention", "att-x"}
    mine("my-reserved", {}, "x.html", "", pages=[{"key": k, "label": k, "icon": "star"} for k in (*reserved, "fine")])
    pages = settings_pages_of(client.get("/").text)
    assert "fine" in pages and not reserved & set(pages)
    assert "one of Settings' own" in caplog.text


def test_settings_plugins_cant_be_replaced(client, mine):
    mine("my-plugins", {"settings:plugins": 1}, "x.html", "")
    assert "doesn't have" in info(client, "my-plugins")["blocked"]  # no such job: Plugins is the core's
