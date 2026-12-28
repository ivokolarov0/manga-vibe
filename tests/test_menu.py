"""The menu each person arranges (issue #606, app/api/menu.py): order, hidden entries, names, links and the first
page; and how the page draws it (nav_menu() in app/plugins/web.py, arrangeMenu() in menu.js)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import activity, users
from app.api import menu
from app.db import SessionLocal, get_setting, set_setting
from app.plugins import Plugin, web
from tests.conftest import found

ROOT = Path(__file__).parent.parent
MENU_JS = ROOT / "app" / "web" / "static" / "js" / "menu.js"
KID = users.User(7, "kid", False)


@pytest.fixture(autouse=True)
def no_menu(client):
    yield
    with SessionLocal() as db:
        for key in (menu.LAYOUT, menu.LINKS, menu.LINKS_ALL):
            set_setting(db, key, {} if key == menu.LAYOUT else [])
        set_setting(db, menu.START, "home")
        users.forget(db, KID.id)
        db.commit()


def put(client, **body):
    r = client.put("/api/menu", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def link(client, url="https://jellyfin.example.com/web", name="Jellyfin", **more):
    return client.post("/api/menu/links", json={"name": name, "url": url, **more})


def drawn(page):
    """[(id, hidden, name)] of the entries in the page, in order; a plugin's has no name in the markup."""
    menu_markup = page[page.index("data-menu") : page.index('id="nav-more-btn"')]
    out = []
    for m in re.finditer(r'<div class="(?:nav-item|plugin-ui)" data-(nav-id|plugin)="([^"]+)"([^>]*)>', menu_markup):
        rest = menu_markup[m.end() :]
        name = found(r'class="nav-label">([^<]*)<', rest)[1] if m[1] == "nav-id" else ""
        out.append((m[2] if m[1] == "nav-id" else f"plugin:{m[2]}", m[3].endswith(" hidden"), name))
    return out


def test_as_it_is_at_first(client):
    r = client.get("/api/menu").json()
    assert (r["order"], r["hidden"], r["names"], r["links"], r["start"]) == ([], [], {}, [], "home")
    entries = drawn(client.get("/").text)
    assert [i for i, _, _ in entries] == ["home", "library", "continue", "plugin:libraries", "settings"]
    assert not any(hidden for _, hidden, _ in entries)


def test_the_page_comes_arranged(client):
    """Drawn by the server in the person's order, so nothing jumps while the page starts."""
    put(client, order=["continue", "plugin:libraries", "home", "library", "settings"], hidden=["library"])
    put(client, names={"home": "Start <b>", "settings": "Options"})  # what isn't sent stays
    page = client.get("/").text
    assert drawn(page) == [
        ("continue", False, "Continue"),
        ("plugin:libraries", False, ""),
        ("home", False, "Start &lt;b&gt;"),
        ("library", True, "Library"),
        ("settings", False, "Options"),
    ]
    mine = json.loads(found(r"window\.MV_MENU = (.*?);  //", page)[1])
    assert mine["names"]["home"] == "Start <b>" and "Start <b>" not in page


def test_home_and_settings_are_never_hidden(client):
    assert put(client, hidden=["home", "settings", "continue"])["hidden"] == ["continue"]
    assert [i for i, hidden, _ in drawn(client.get("/").text) if hidden] == ["continue"]


CASES = [
    (["home", "library", "new", "settings"], ["library", "home", "settings"]),  # over Settings while that's last
    (["home", "library", "new", "settings"], ["settings", "library", "home"]),  # else at the end
    (["home", "library", "settings"], ["gone", "library", "settings", "also-gone"]),
    (["home", "library", "settings"], []),
]


def test_a_new_entry_is_at_the_end():
    assert [menu.arranged(*c) for c in CASES] == [
        ["library", "home", "new", "settings"],
        ["settings", "library", "home", "new"],
        ["library", "home", "settings"],
        ["home", "library", "settings"],
    ]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_and_the_server_agree_on_the_order(tmp_path):
    order = found(
        r"^function menuOrder\(.*?^}\n", MENU_JS.read_text(encoding="utf-8").replace("\r\n", "\n"), re.S | re.M
    )
    script = tmp_path / "order.js"
    code = f"{order[0]}\nconsole.log(JSON.stringify({json.dumps(CASES)}.map((c) => menuOrder(...c))));"
    script.write_text(code, encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [menu.arranged(*c) for c in CASES]


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        " JavaScript:alert(1)",
        "java\nscript:alert(1)",
        "data:text/html,x",
        "ftp://example.com",
        "//example.com",
        "/library",
        "example.com",
        "https://",
        "http://a b",
        "http://a\\b",
        "http://[::1",
        "http://a:port",
        "",
        "https://example.com/" + "x" * 2000,
    ],
)
def test_only_web_addresses(client, url):
    r = link(client, url)
    assert r.status_code == 400, r.text
    assert client.get("/api/menu").json()["links"] == []


@pytest.mark.parametrize(
    "url", ["http://192.168.1.5:8096", "https://example.com/a?b=c&d=%20#/e", "HTTP://NAS/", "http://[::1]:80/"]
)
def test_links(client, url):
    r = link(client, url, name='  A "b"  <i>', icon="play")
    assert r.status_code == 200, r.text
    one = r.json()["links"][0]
    assert (one["url"], one["name"], one["icon"], one["everyone"]) == (url, 'A "b" <i>', "play", False)
    page = client.get("/").text
    entries = drawn(page)
    assert entries[-2][0] == one["id"] and entries[-1][0] == "settings" and "<i>" not in entries[-2][2]
    a = found(r"data-link[^>]*>\s*(<a [^>]*>)", page)[1]
    assert 'target="_blank" rel="noopener noreferrer"' in a and url.replace("&", "&amp;") in a


def test_change_and_remove_a_link(client):
    lid = link(client).json()["links"][0]["id"]
    r = client.patch(f"/api/menu/links/{lid}", json={"name": "Films"})
    assert r.json()["links"][0]["name"] == "Films" and r.json()["links"][0]["url"].startswith("https://jellyfin")
    assert client.patch(f"/api/menu/links/{lid}", json={"url": "javascript:x"}).status_code == 400
    assert client.patch(f"/api/menu/links/{lid}", json={"icon": "no-such"}).status_code == 400
    put(client, order=["plugin:off", lid], hidden=[lid, "plugin:off"], names={lid: "X", "plugin:off": "Y"})
    r = client.delete(f"/api/menu/links/{lid}").json()  # nothing of it stays; a plugin that's off keeps its place
    assert (r["links"], r["order"], r["hidden"]) == ([], ["plugin:off"], ["plugin:off"])
    assert r["names"] == {"plugin:off": "Y"}
    put(client, start="library", hidden=[])
    with SessionLocal() as db:
        assert get_setting(db, menu.LAYOUT)["order"] == ["plugin:off"]  # nor in what's saved
    assert client.delete(f"/api/menu/links/{lid}").status_code == 404


def test_the_library_tabs_are_there_when_the_menu_hides_the_libraries():
    """They're hidden only while the sidebar's column really shows the libraries."""
    css = (ROOT / "app" / "plugins" / "builtin" / "libraries" / "libraries.css").read_text(encoding="utf-8")
    assert ":has(#bottomnav.sidebar .plugin-ui:not([hidden]) > .nav-libraries) .shelf-tabs" in css


def test_limits(client):
    assert link(client, name=" ").status_code == 400 and link(client, name="x" * 41).status_code == 400
    assert client.put("/api/menu", json={"names": {"home": "x" * 41}}).status_code == 400
    assert put(client, names={"home": "  "})["names"] == {}  # an empty name: the original one
    for _ in range(menu.MAX_LINKS):
        assert link(client).status_code == 200
    assert link(client).status_code == 400


def test_the_first_page(client):
    for good in ("library", "continue", "p/reading-stats", "home"):
        assert put(client, start=good)["start"] == good
    for bad in ("settings", "p/", "p/A", "read/1", "https://example.com", "#/library", "library\n"):
        assert client.put("/api/menu", json={"start": bad}).status_code == 400, bad


def test_each_person_has_their_own(client):
    """Nobody starts with the owner's, unlike other personal settings: a name or a link could tell too much."""
    put(client, order=["library", "home"], names={"home": "Secret"}, start="library")
    link(client, name="Mine")
    link(client, name="Ours", everyone=True)
    with SessionLocal() as db:
        with users.acting_as(KID):
            theirs = menu.state(db)
            assert theirs["order"] == [] and theirs["names"] == {} and theirs["start"] == "home"
            assert [(x["name"], x["everyone"]) for x in theirs["links"]] == [("Ours", True)]
            shared = theirs["links"][0]["id"]
            menu.put_menu(menu.MenuBody(hidden=[shared], start="continue"), db)  # hidden for themselves
            assert menu.state(db)["hidden"] == [shared]
            for refused in (
                lambda: menu.add_link(menu.NewLink(name="x", url="http://x", everyone=True), db),
                lambda: menu.change_link(shared, menu.LinkPatch(name="x"), db),
                lambda: menu.delete_link(shared, db),
            ):
                with pytest.raises(menu.HTTPException) as e:
                    refused()
                assert e.value.status_code == 403
        assert menu.state(db)["hidden"] == [] and menu.state(db)["start"] == "library"


def test_nothing_before_logging_in(client):
    """The page is served before the login too, as nobody (user 0): no names, no links, not even everyone's."""
    link(client, name="Private NAS", everyone=True)
    with users.acting_as(users.User(0, "", False)):
        page = web.render_index()
    assert "Private NAS" not in page and "jellyfin.example.com/web" not in page
    assert "Private NAS" in client.get("/").text


def test_everyones_links_are_in_the_activity_log(client, monkeypatch):
    logged = []
    monkeypatch.setattr(activity, "log", lambda *a, **k: logged.append((a, k)))
    link(client, name="Mine")
    assert logged == []
    link(client, name="Ours", everyone=True)
    assert logged[0][0] == ("setting.changed", menu.LINKS_ALL) and "Ours" in logged[0][1]["details"]["new"]


def test_odd_things_in_the_settings_are_passed_over(client):
    bad = {"id": "link-1", "name": "x", "url": "javascript:x", "icon": "play"}
    with SessionLocal() as db:
        for odd in ("x", 3, None, [1, {"id": 2}, bad], {"order": "x", "hidden": [1, "home"], "names": [1]}):
            for key in (menu.LAYOUT, menu.LINKS, menu.LINKS_ALL, menu.START):
                set_setting(db, key, odd)
            db.commit()
            state = client.get("/api/menu").json()
            assert (state["order"], state["hidden"], state["names"], state["links"]) == ([], [], {}, [])
            assert state["start"] == "home" and client.get("/").status_code == 200
        assert get_setting(db, menu.LINKS) is not None


def test_a_plugins_entry_is_one_entry(client, monkeypatch):
    one = Plugin()
    one.id = "my-entry"
    one.html = {"nav-items": ('<a href="#/p/x"><span class="nav-label">X</span></a>', 10)}
    pages = web.page_plugins()
    monkeypatch.setattr(web, "page_plugins", lambda safe=False: [*pages, one])
    assert [i for i, _, _ in drawn(web.render_index())][3:] == ["plugin:my-entry", "plugin:libraries", "settings"]
    put(client, order=["plugin:my-entry"], hidden=["plugin:libraries"])
    entries = drawn(web.render_index())
    assert entries[0][0] == "plugin:my-entry" and ("plugin:libraries", True, "") in entries


def test_a_nav_with_settings_elsewhere():
    """The Top bar has Settings as a button of its own: nav_items(settings=False)."""
    used: set[str] = set()
    _, entries = web.nav_menu(web.page_plugins())
    nav_items = web.part_functions(web.VIEWS["nav"], used, entries)["nav_items"]
    assert 'data-nav-id="settings"' not in nav_items(settings=False) and "settings_link" not in used
    assert 'data-nav-id="settings"' in nav_items() and "settings_link" in used


def test_the_burger_says_what_needs_attention(client):
    """Settings is behind it on phones with the bar at the top (#635), so its count shows on the burger."""
    page = client.get("/").text
    button = found(r'<button type="button" id="nav-more-btn".*?</button>', page, re.S)[0]
    assert "More, {n} need attention" in button and 'class="nav-count"' in button
    assert "#i-menu" in button and 'id="i-menu"' in page


REST = [  # (entries, burger, room) -> what's behind the bar's last button
    ((["home", "library", "continue", "settings"], True, 5), ["settings"]),
    ((["home", "settings", "library", "continue", "x"], True, 5), ["continue", "x"]),  # Settings where they put it
    ((["home", "library", "continue"], True, 5), []),  # no button
    ((["home", "library", "continue", "x", "settings"], False, 5), []),
    ((["home", "library", "continue", "x", "y", "settings"], False, 5), ["x", "y"]),  # never Settings
    ((["home", "library", "continue", "x", "y", "z"], False, 5), ["y", "z"]),  # Settings elsewhere (the Top bar's)
]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_what_goes_behind_the_burger_and_more(tmp_path):
    js = MENU_JS.read_text(encoding="utf-8").replace("\r\n", "\n")
    room = found(r"^const TABS_ROOM = \d+;", js, re.M)[0]
    rest = found(r"^function menuRest\(.*?^}\n", js, re.S | re.M)[0]
    script = tmp_path / "rest.js"
    cases = json.dumps([case for case, _ in REST])
    script.write_text(f"{room}\n{rest}\nconsole.log(JSON.stringify({cases}.map((c) => menuRest(...c))));", "utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [wanted for _, wanted in REST]


def test_settings_among_the_first_three_is_drawn_at_once(client):
    """Else the tabs on phones hide it until the script has arranged them, and they jump (#635)."""

    def early():
        box = found(r'<div class="nav-item" data-nav-id="settings"[^>]*>', client.get("/").text)
        return "data-early" in box[0]

    assert not early()
    put(client, order=["home", "plugin:libraries", "library", "settings", "continue"])  # a group isn't in the bar
    assert early()
    put(client, order=["home", "library", "continue", "settings"])
    assert not early()
    put(client, hidden=["library"])
    assert early()


def test_phones_are_as_narrow_in_the_script_as_in_the_css():
    """The script decides that the first three stay in the tabs, layout.css lays them out: at the same width."""
    width = found(r'const PHONE = matchMedia\("\((width < \d+px)\)"\)', MENU_JS.read_text(encoding="utf-8"))[1]
    css = (ROOT / "app" / "web" / "static" / "css" / "layout.css").read_text(encoding="utf-8")
    rule = found(r'@media \((width < \d+px)\) \{\s*\[data-nav="top"\] #bottomnav:has\(\[data-menu\]\)', css)
    assert rule[1] == width


def test_the_icons_are_in_the_page(client):
    page = client.get("/").text
    for icon in menu.ICONS:
        assert f'id="i-{icon}"' in page, icon
