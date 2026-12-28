"""Auto-scroll in vertical mode (#399): its settings, and MangaVibe.reader.autoScroll() (Plugin API 55)
passed from the page script through the reader host to the image reader."""

from pathlib import Path

from app.plugins import API_VERSION

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "web" / "static" / "js"
APP = (JS / "plugins.js").read_text(encoding="utf-8")
HOST = (JS / "reader.js").read_text(encoding="utf-8")
IMAGES = (ROOT / "app" / "plugins" / "builtin" / "image_reader" / "image_reader.js").read_text(encoding="utf-8")


def test_settings(client):
    s = client.get("/api/settings").json()
    assert s["reader_scroll_speed"] == 5 and s["reader_scroll_touch"] == "resume"
    try:
        for v in (1, "10", 7):
            assert client.put("/api/settings", json={"reader_scroll_speed": v}).json()["reader_scroll_speed"] == int(v)
        for bad in (0, 11, "fast", True, None, 2.5):
            assert client.put("/api/settings", json={"reader_scroll_speed": bad}).status_code == 400, bad
        saved = client.put("/api/settings", json={"reader_scroll_touch": "pause"}).json()
        assert saved["reader_scroll_touch"] == "pause"
        assert client.put("/api/settings", json={"reader_scroll_touch": "stop"}).status_code == 400
    finally:
        client.put("/api/settings", json={"reader_scroll_speed": 5, "reader_scroll_touch": "resume"})


def test_script_api():
    assert API_VERSION >= 55
    assert "autoScroll: (on = true, speed = null) => Reader.autoScroll(on, speed)" in APP
    assert 'imgCall("autoScroll", !!on, speed)' in HOST
    assert "pan, autoScroll," in HOST
    registered = IMAGES[IMAGES.index('MangaVibe.registerReader("image-reader"') :]
    assert "autoScroll: setAutoScroll" in registered


def test_speed_steps_match():
    # the server's steps (1-10) and the reader's speeds in px per second
    from app.api.setting_rules import SCROLL_SPEEDS

    speeds = IMAGES[IMAGES.index("const SPEEDS = [") :].split("]", 1)[0]
    assert len(speeds.split(",")) == len(SCROLL_SPEEDS) == 10
