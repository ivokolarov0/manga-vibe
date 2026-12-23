"""Plugin screenshots (#510): the part a plugin adds outlined, on Get more and on the plugin's page."""

import io
import shutil

import pytest
from PIL import Image

from app import plugin_screenshots as ps
from tests.conftest import TMP
from tests.test_plugin_sources import OFFICIAL, Fake

PLUGINS = TMP / "data" / "plugins"


def png(color: str = "red") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 6), color).save(buf, "PNG")
    return buf.getvalue()


def webp() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 6), "blue").save(buf, "WEBP")
    return buf.getvalue()


def test_clean_keeps_only_valid_screenshots():
    raw = [
        {"image": "shots/a.png", "caption": " Adds a button ", "highlight": [{"x": 62, "y": 18, "w": 20, "h": 6}]},
        {"image": "../secret.png"},  # out of the repo or folder
        {"image": ".hidden/a.png"},
        {"image": "/abs.png"},
        {"image": "shots\\a.png"},
        {"image": "shots/a.gif"},  # PNG or WebP only
        {
            "image": "b.WEBP",
            "highlight": [
                {"x": 90, "y": -5, "w": 50, "h": 20},
                {"x": 1, "y": 1, "w": 0, "h": 5},
                {"x": True, "y": 1, "w": 1, "h": 1},
                {"x": "1"},
                "junk",
            ],
        },
        "junk",
    ]
    assert ps.clean(raw) == [
        {"image": "shots/a.png", "caption": "Adds a button", "highlight": [{"x": 62, "y": 18, "w": 20, "h": 6}]},
        # kept inside the picture; empty, boolean or text rectangles are left out
        {"image": "b.WEBP", "caption": "", "highlight": [{"x": 90, "y": 0, "w": 10, "h": 20}]},
    ]
    assert len(ps.clean([{"image": f"{n}.png"} for n in range(10)])) == ps.MAX_SHOTS
    assert ps.clean(None) == ps.clean("shots/a.png") == []


def test_clean_takes_the_plugin_class_s_screenshots():
    from app.plugins import Screenshot

    shots = ps.clean([Screenshot("a.png", "One", [{"x": 1, "y": 2, "w": 3, "h": 4}]), {"image": "b.png"}])
    assert [s["image"] for s in shots] == ["a.png", "b.png"] and shots[0]["highlight"] == [
        {"x": 1, "y": 2, "w": 3, "h": 4}
    ]


def test_kind_reads_the_first_bytes():
    assert ps.kind(png()) == "image/png" and ps.kind(webp()) == "image/webp"
    assert ps.kind(b"<svg/>") == ps.kind(b"GIF89a....") == ""


# ---------------- Get more: from the plugin's repo at its newest release ----------------


@pytest.fixture()
def shots_src(client):
    from app import plugin_sources, plugin_updates
    from app.db import SessionLocal, set_setting

    import httpx

    fake = Fake()
    fake.indexes[OFFICIAL]["plugins"][0]["screenshots"] = [
        {"image": "shots/one.png", "caption": "The button", "highlight": [{"x": 10, "y": 10, "w": 20, "h": 5}]},
        {"image": "shots/two.webp", "caption": "Its dialog"},
        {"image": "shots/fake.png"},  # not a picture
        {"image": "shots/missing.png"},
        {"image": "shots/big.png"},
    ]
    pictures = {
        "shots/one.png": png(),
        "shots/two.webp": webp(),
        "shots/fake.png": b"<html>not a picture</html>",
        "shots/big.png": png() + b"\0" * ps.MAX_IMAGE,
    }

    def answer(req: httpx.Request) -> httpx.Response:
        if req.url.host == "raw.githubusercontent.com" and "/shots/" in req.url.path:
            _, owner, name, tag, rest = req.url.path.split("/", 4)
            fake.requests.append((str(req.url), None))
            data = pictures.get(rest)
            ok = f"{owner}/{name}" == "someone/srchello" and tag == "v1.2.0" and data is not None
            return httpx.Response(200, content=data) if ok else httpx.Response(404, text="nope")
        return fake(req)

    old = plugin_updates.transport, plugin_sources.transport
    plugin_updates.transport = plugin_sources.transport = httpx.MockTransport(answer)
    plugin_sources._cache.clear()
    ps.forget()
    with SessionLocal() as db:
        set_setting(db, "plugin_sources", [])
        set_setting(db, "plugin_github_token", "")
        db.commit()
    yield fake
    plugin_updates.transport, plugin_sources.transport = old
    plugin_sources._cache.clear()
    ps.forget()


def shot(client, n, plugin="srchello", source=OFFICIAL):
    return client.get("/api/plugins/available/screenshot", params={"source": source, "plugin": plugin, "n": n})


def test_a_source_entry_lists_its_screenshots(client, shots_src):
    r = client.get("/api/plugins/available").json()
    e = next(p for p in r["plugins"] if p["id"] == "srchello")
    assert [s["image"] for s in e["screenshots"]] == [
        "shots/one.png", "shots/two.webp", "shots/fake.png", "shots/missing.png", "shots/big.png"
    ]  # fmt: skip
    assert e["screenshots"][0] == {
        "image": "shots/one.png", "caption": "The button", "highlight": [{"x": 10, "y": 10, "w": 20, "h": 5}]
    }  # fmt: skip
    assert next(p for p in r["plugins"] if p["id"] == "srcfolder")["screenshots"] == []


def test_a_source_says_when_it_was_read(client, shots_src, monkeypatch):
    """The page puts it in the pictures' addresses, so Refresh shows a new release's pictures with its
    outlines, not the ones the browser has (#573)."""
    from app import plugin_sources

    def read_at(url: str) -> int:
        return next(p for p in client.get(url).json()["plugins"] if p["id"] == "srchello")["read_at"]

    first = read_at("/api/plugins/available")
    assert read_at("/api/plugins/available") == first  # kept: the same pictures
    monkeypatch.setattr(plugin_sources.time, "time", lambda: first / 1000 + 5)
    assert read_at("/api/plugins/available?refresh=1") > first


def test_a_source_screenshot_comes_from_the_release_tag(client, shots_src):
    r = shot(client, 0)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png()
    assert shot(client, 1).headers["content-type"] == "image/webp"
    # kept: asked from GitHub once, the release's tag too
    asked = len(shots_src.requests)
    assert shot(client, 0).status_code == 200 and len(shots_src.requests) == asked
    pics = [u for u, _ in shots_src.requests if "/shots/" in u]
    assert pics == [
        "https://raw.githubusercontent.com/someone/srchello/v1.2.0/shots/one.png",
        "https://raw.githubusercontent.com/someone/srchello/v1.2.0/shots/two.webp",
    ]
    assert sum(u.endswith("/releases/latest") for u, _ in shots_src.requests) == 1


def test_bad_source_screenshots_are_refused(client, shots_src):
    assert "PNG or WebP" in shot(client, 2).json()["detail"]
    assert shot(client, 3).status_code == 404
    assert "too big" in shot(client, 4).json()["detail"]
    assert shot(client, 5).status_code == 404  # there are 5
    assert shot(client, 0, plugin="srcfolder").status_code == 404  # it has none
    assert shot(client, 0, source="https://example.com/x.json").status_code == 404  # not a listed source


# ---------------- an installed plugin's page: from its folder ----------------

FOLDER_PLUGIN = """from app.plugins import Plugin, Screenshot


class P(Plugin):
    id = "shotty"
    name = "Shotty"
    screenshots = [
        Screenshot("shots/page.png", "Adds a row", [{"x": 5, "y": 50, "w": 90, "h": 10}]),
        Screenshot("shots/fake.png"),
        Screenshot("shots/missing.png"),
        Screenshot("../outside.png"),
    ]
"""


@pytest.fixture()
def shotty(client):
    folder = PLUGINS / "shotty"
    (folder / "shots").mkdir(parents=True, exist_ok=True)
    (folder / "__init__.py").write_text(FOLDER_PLUGIN)
    (folder / "shots" / "page.png").write_bytes(png("green"))
    (folder / "shots" / "fake.png").write_bytes(b"GIF89a")
    (PLUGINS / "outside.png").write_bytes(png())
    (PLUGINS / "lonely.py").write_text(FOLDER_PLUGIN.replace("shotty", "lonely").replace("Shotty", "Lonely"))
    client.post("/api/plugins/reload")
    yield
    shutil.rmtree(folder, ignore_errors=True)
    (PLUGINS / "outside.png").unlink(missing_ok=True)
    (PLUGINS / "lonely.py").unlink(missing_ok=True)
    client.post("/api/plugins/reload")


def test_an_installed_folder_plugin_shows_its_own_screenshots(client, shotty):
    p = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "shotty")
    assert p["screenshots"] == [
        {"caption": "Adds a row", "highlight": [{"x": 5, "y": 50, "w": 90, "h": 10}]},
        {"caption": "", "highlight": []},
        {"caption": "", "highlight": []},
    ]  # the one outside its folder is left out
    r = client.get("/api/plugins/shotty/screenshots/0")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png("green")
    assert "PNG or WebP" in client.get("/api/plugins/shotty/screenshots/1").json()["detail"]
    assert client.get("/api/plugins/shotty/screenshots/2").status_code == 404
    assert client.get("/api/plugins/shotty/screenshots/3").status_code == 404
    assert client.get("/api/plugins/nobody/screenshots/0").status_code == 404


def test_a_single_file_plugin_s_screenshots_come_from_its_source(client, shotty):
    """It has no folder for pictures: the page shows its plugins.json entry's instead."""
    p = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "lonely")
    assert p["screenshots"] == []
    assert client.get("/api/plugins/lonely/screenshots/0").status_code == 404
