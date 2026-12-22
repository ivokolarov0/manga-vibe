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


def plugin_pages(page):
    return {p["key"]: p for p in json.loads(found(r"window\.MV_PLUGIN_PAGES = (.*?);\s", page).group(1))}


def settings_keys(page):
    return [p["key"] for p in json.loads(found(r"window\.MV_SETTINGS_PAGES = (.*?);\s", page).group(1))]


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


@pytest.fixture
def built_in(mine, monkeypatch):
    """A plugin with a page that counts as built in (none of the app's own has one now)."""
    from app.plugins import manager

    mine("pages-built", '[Page("built", "Built", category="reading")]', {"page:built": "<section class='b'></section>"})
    real = manager.is_builtin
    monkeypatch.setattr(manager, "is_builtin", lambda pid: pid == "pages-built" or real(pid))


def test_its_page_is_outside_settings_and_goes_with_it(client, mine):
    mine("pages-one", '[Page("one", "One", category="reading")]', {"page:one": "<section class='one'></section>"})
    page = client.get("/").text
    assert plugin_pages(page)["one"]["plugin"] == "pages-one"
    assert 'data-page="one" x-show="page === \'one\'"' in page
    assert "section === 'one'" not in page and "one" not in settings_keys(page)
    # the frame: the view, its component, the message for an address no plugin has
    assert 'x-data="pluginPages()"' in page and "$store.app.view === 'p'" in page
    assert 'class="page-missing"' in page and "This page isn&#x27;t available" in page
    assert client.put("/api/plugins/pages-one", json={"enabled": False}).status_code == 200
    page = client.get("/").text
    assert "one" not in plugin_pages(page) and 'data-page="one"' not in page
    client.put("/api/plugins/pages-one", json={"enabled": True})
    ui = client.get("/api/plugins/pages-one/ui").json()  # switched on again without reloading
    assert [p["key"] for p in ui["pages"]] == ["one"]
    assert 'data-page="one"' in ui["html"]["pages"] and "class='one'" in ui["html"]["pages"]
    assert not any(k.startswith("page:") for k in ui["html"])


def test_a_plugin_of_ones_own(client, built_in, mine, caplog):
    mine(
        "pages-own",
        '[Page("pages-feed", "My feed", icon="star", category="reading"), '
        'Page("pages-plain", "Plain"), Page("Bad Key", "Bad"), Page("pages-bare", "No markup"), '
        'Page("pages-odd", None, icon=3, category=["reading"]), '
        'Page("pages-feed", "Twice"), Page("built", "Taken")]',
        {
            "page:pages-feed": '<section x-data class="my-feed"><h2>Feed</h2></section>',
            "page:pages-plain": ('<section class="my-plain"></section>', 10),
            "page:pages-odd": "<section class='my-odd'></section>",
            "page:Bad Key": "<section>bad</section>",
            "page:pages-stray": "<section>not listed</section>",
            "page:built": "<section class='not-mine'></section>",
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
    assert pages["built"]["plugin"] == "pages-built"  # the first plugin with a key keeps it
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
    assert "pages-feed" not in plugin_pages(safe) and "built" in plugin_pages(safe)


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
    mine("pages-alone", '[Page("pages-alone", "Alone")]', {"page:pages-alone": "<section></section>"})
    assert client.put("/api/plugins/pages-alone", json={"enabled": False}).json()["reload"] is False
    assert client.put("/api/plugins/pages-alone", json={"enabled": True}).json()["reload"] is False
    # uninstalling the owner: the other's page shows after a reload
    r = client.post(f"/api/plugins/{owner}/uninstall")
    assert r.status_code == 200, r.text
    assert r.json()["reload"] is True
    assert plugin_pages(client.get("/").text)["pages-shared"]["plugin"] == other


def test_safe_mode_owners_are_the_built_in_ones(client, built_in, mine):
    """In safe mode the page has only the built-in plugins: a plugin of one's own with the same key (drawn
    nowhere there) doesn't take a built-in page away from GET /ui?safe=1."""
    from app.plugins import manager

    mine("a-pages-safe", '[Page("built", "Mine")]', {"page:built": "<section class='mine-built'></section>"})
    # the full page has the first one, the safe one the built-in plugin's
    assert plugin_pages(client.get("/").text)["built"]["plugin"] == "a-pages-safe"
    assert [p["key"] for p in client.get("/api/plugins/pages-built/ui?safe=1").json()["pages"]] == ["built"]
    built = manager.get("pages-built")
    assert built is not None
    assert web.ui_of(built, safe=True)["pages"][0]["plugin"] == "pages-built"
