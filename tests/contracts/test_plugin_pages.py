"""Plugin API 66 (issue #434): a plugin's own pages, outside Settings, at #/p/<key>. Plugin.pages lists them
(Page(key, label, icon, category)), their markup is html["page:<key>"]: the page gets each in the "pages"
slot, in a box shown while it's open, and MV_PLUGIN_PAGES says which there are (the router, the "this page
isn't available" message, Settings' rows that open them).
"""

import json
import shutil

import pytest

from app.plugins import Page, web
from tests.conftest import TMP, found

PLUGINS_DIR = TMP / "data" / "plugins"
MOVED = {
    "new-books": "new-books",
    "collections": "collections",
    "stats": "reading-stats",
    "releases": "release-calendar",
    "want": "want-to-read",
}


def plugin_pages(page):
    return {p["key"]: p for p in json.loads(found(r"window\.MV_PLUGIN_PAGES = (.*?);\s", page).group(1))}


def settings_keys(page):
    return [p["key"] for p in json.loads(found(r"window\.MV_SETTINGS_PAGES = (.*?);\s", page).group(1))]


def test_the_built_in_pages_left_settings(client):
    """New books, Collections, Reading stats, Releases and Want to read are pages of their own now, listed in
    Settings' My reading; Settings has no page of theirs any more."""
    page = client.get("/").text
    pages = plugin_pages(page)
    for key, pid in MOVED.items():
        assert pages[key]["plugin"] == pid and pages[key]["category"] == "reading" and pages[key]["label"], key
        assert f'data-page="{key}" x-show="page === \'{key}\'"' in page, key
        assert f"section === '{key}'" not in page, key
        assert key not in settings_keys(page)
    # the frame: the view, its component, the message for an address no plugin has
    assert 'x-data="pluginPages()"' in page and "$store.app.view === 'p'" in page
    assert 'class="page-missing"' in page and "This page isn&#x27;t available" in page
    # Home's See all and the Sidebar's entries go to the new addresses
    from app.plugins import manager

    see_all = {
        s.key: s.see_all for pid in ("new-books", "release-calendar") for s in manager.plugins[pid].home_sections
    }
    assert see_all == {"new": "#/p/new-books", "coming": "#/p/releases"}
    for key in ("new-books", "collections", "stats"):
        assert f'href="#/p/{key}"' in page and f"MangaVibe.page() === '{key}'" in page, key
    assert "#/settings/new-books" not in page and "#/settings/stats" not in page


def test_switched_off_its_page_is_gone(client):
    r = client.put("/api/plugins/new-books", json={"enabled": False})
    assert r.status_code == 200, r.text
    try:
        page = client.get("/").text
        assert "new-books" not in plugin_pages(page) and 'data-page="new-books"' not in page
    finally:
        client.put("/api/plugins/new-books", json={"enabled": True})
    ui = client.get("/api/plugins/new-books/ui").json()  # switched on again without reloading
    assert [p["key"] for p in ui["pages"]] == ["new-books"]
    assert 'data-page="new-books"' in ui["html"]["pages"] and "newBooksPage" in ui["html"]["pages"]
    assert not any(k.startswith("page:") for k in ui["html"])


CODE = """
from app.plugins import Page, Plugin

class Mine(Plugin):
    id = "{pid}"
    name = "Mine"
    category = "other"
    pages = {pages}
    html = {html}
"""


@pytest.fixture
def mine(client, tmp_path):
    """mine(pid, pages, html): a plugin of the test's own, switched on."""
    made = []

    def install(pid, pages, html):
        folder = tmp_path / pid.replace("-", "_")
        folder.mkdir()
        (folder / "__init__.py").write_text(CODE.format(pid=pid, pages=pages, html=repr(html)), encoding="utf-8")
        shutil.copytree(folder, PLUGINS_DIR / folder.name)
        made.append(folder.name)
        client.post("/api/plugins/reload")
        r = client.put(f"/api/plugins/{pid}", json={"enabled": True})
        assert r.status_code == 200, r.text

    yield install
    for name in made:
        shutil.rmtree(PLUGINS_DIR / name, ignore_errors=True)  # a test may have uninstalled it
    client.post("/api/plugins/reload")


def test_a_plugin_of_ones_own(client, mine, caplog):
    mine(
        "pages-own",
        '[Page("pages-feed", "My feed", icon="star", category="reading"), '
        'Page("pages-plain", "Plain"), Page("Bad Key", "Bad"), Page("pages-bare", "No markup"), '
        'Page("pages-odd", None, icon=3, category=["reading"]), '
        'Page("pages-feed", "Twice"), Page("new-books", "Taken")]',
        {
            "page:pages-feed": '<section x-data class="my-feed"><h2>Feed</h2></section>',
            "page:pages-plain": ('<section class="my-plain"></section>', 10),
            "page:pages-odd": "<section class='my-odd'></section>",
            "page:Bad Key": "<section>bad</section>",
            "page:pages-stray": "<section>not listed</section>",
            "page:new-books": "<section class='not-mine'></section>",
            "pages": "<p class='straight-in'></p>",
        },
    )
    page = client.get("/").text
    pages = plugin_pages(page)
    assert pages["pages-feed"] == {
        "key": "pages-feed",
        "label": "My feed",
        "icon": "star",
        "category": "reading",
        "plugin": "pages-own",
    }
    assert pages["pages-plain"]["category"] == "" and pages["pages-plain"]["icon"] == ""
    # a label, icon or category that isn't text doesn't break the page: the key, no icon, no category
    assert pages["pages-odd"] == {
        "key": "pages-odd",
        "label": "pages-odd",
        "icon": "",
        "category": "",
        "plugin": "pages-own",
    }
    assert pages["new-books"]["plugin"] == "new-books"  # the first plugin with a key keeps it
    for key in ("Bad Key", "pages-bare", "pages-stray"):
        assert key not in pages
    assert 'class="my-feed"' in page and 'class="my-plain"' in page
    for left_out in ("not listed", "not-mine", "straight-in", ">bad<"):
        assert left_out not in page, left_out
    assert page.count('data-page="pages-feed"') == 1
    assert "pages-own" in caplog.text and "Bad Key" in caplog.text

    # switched on later (GET /ui): the same, and a key another running plugin has stays theirs
    ui = client.get("/api/plugins/pages-own/ui").json()
    assert [p["key"] for p in ui["pages"]] == ["pages-feed", "pages-plain", "pages-odd"]
    assert "my-feed" in ui["html"]["pages"] and "not-mine" not in ui["html"]["pages"]

    # safe mode: only the built-in plugins' pages
    safe = client.get("/?safe=1").text
    assert "pages-feed" not in plugin_pages(safe) and "new-books" in plugin_pages(safe)


def test_page_keys():
    for key in ("a", "new-books", "x2", "a" * 40, "attentions", "plugins"):
        assert web.page_key_ok(key), key
    # Settings' own addresses (#/settings/<key> would go to the plugin's page) and anything not a plain name
    for key in (
        "",
        "New",
        "2x",
        "-a",
        "a/b",
        "a b",
        "a" * 41,
        "a'b",
        "a_b",
        "notes\n",
        None,
        3,
        "attention",
        "overview",
        "category-reading",
        "plugin-new-books",
        "att-gaps",
    ):
        assert not web.page_key_ok(key), key
    assert Page("k", "Label").category == "" and Page("k", "Label").icon == ""


def test_two_plugins_with_one_key_reload_the_page(client, mine):
    """Who has a key both want is worked out when the page loads (the first one): switching either on or off
    loads the page again, and GET /ui gives the same owner as the page."""
    mine("pages-first", '[Page("pages-shared", "First")]', {"page:pages-shared": "<section class='first'></section>"})
    mine(
        "pages-second",
        '[Page("pages-shared", "Second"), Page("pages-solo", "Solo")]',
        {"page:pages-shared": "<section class='second'></section>", "page:pages-solo": "<section></section>"},
    )
    owner = plugin_pages(client.get("/").text)["pages-shared"]["plugin"]
    other = "pages-second" if owner == "pages-first" else "pages-first"
    assert [p["key"] for p in client.get(f"/api/plugins/{owner}/ui").json()["pages"]] == ["pages-shared"]
    assert "pages-shared" not in [p["key"] for p in client.get(f"/api/plugins/{other}/ui").json()["pages"]]
    r = client.put(f"/api/plugins/{owner}", json={"enabled": False}).json()
    assert r["reload"] is True
    assert plugin_pages(client.get("/").text)["pages-shared"]["plugin"] == other
    assert client.put(f"/api/plugins/{owner}", json={"enabled": True}).json()["reload"] is True
    # a plugin whose pages nobody else has switches in place
    assert client.put("/api/plugins/want-to-read", json={"enabled": False}).json()["reload"] is False
    assert client.put("/api/plugins/want-to-read", json={"enabled": True}).json()["reload"] is False
    # uninstalling the owner: the other's page shows after a reload
    r = client.post(f"/api/plugins/{owner}/uninstall")
    assert r.status_code == 200, r.text
    assert r.json()["reload"] is True
    assert plugin_pages(client.get("/").text)["pages-shared"]["plugin"] == other


def test_safe_mode_owners_are_the_built_in_ones(client, mine):
    """In safe mode the page has only the built-in plugins: a plugin of one's own with the same key (drawn
    nowhere there) doesn't take a built-in page away from GET /ui?safe=1."""
    from app.plugins import manager

    mine("pages-safe", '[Page("stats", "Mine")]', {"page:stats": "<section class='mine-stats'></section>"})
    # whichever comes first in the full page, the safe one is the built-in plugin's
    owner = plugin_pages(client.get("/").text)["stats"]["plugin"]
    assert owner in ("reading-stats", "pages-safe")
    assert [p["key"] for p in client.get("/api/plugins/reading-stats/ui?safe=1").json()["pages"]] == ["stats"]
    stats = manager.get("reading-stats")
    assert stats is not None
    assert web.ui_of(stats, safe=True)["pages"][0]["plugin"] == "reading-stats"
