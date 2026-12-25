"""The reader's own keyboard shortcuts (#610): the setting reader_keys, and js/keys.js, which says what a key does."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import users
from app.api.setting_rules import MAX_KEYS, READER_ACTIONS
from app.api.system import personal_setting
from app.db import SessionLocal

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "web" / "static" / "js"
KEYS = JS / "keys.js"
HOST = (JS / "reader.js").read_text(encoding="utf-8")
IMAGES = (ROOT / "app" / "plugins" / "builtin" / "image_reader" / "image_reader.js").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def default_keys(client):
    yield
    client.put("/api/settings", json={"reader_keys": {}})


def test_saved_as_each_persons_own(client):
    assert client.get("/api/settings").json()["reader_keys"] == {}
    mine = {"fullscreen": ["x", "Enter", "X"], "bookmark": [], "screen_up": ["Shift+Space", "+"]}
    r = client.put("/api/settings", json={"reader_keys": mine})
    assert r.status_code == 200
    saved = {"fullscreen": ["X", "Enter"], "bookmark": [], "screen_up": ["Shift+Space", "+"]}
    assert r.json()["reader_keys"] == client.get("/api/settings").json()["reader_keys"] == saved
    with SessionLocal() as db:
        assert users.personal_key_for(4243, "reader_keys") == "user:4243:reader_keys"
        assert personal_setting(db, "reader_keys") == saved


@pytest.mark.parametrize(
    "bad",
    [
        {"fly": ["F"]},
        {"next": "N"},
        {"next": [1]},
        {"next": [""]},
        {"next": [" "]},
        {"next": ["Escape"]},
        {"next": ["Shift+Tab"]},
        {"next": ["F5"]},
        {"next": ["Control+F"]},
        {"next": ["x" * 60]},
        {"next": [str(n) for n in range(MAX_KEYS + 1)]},
        ["F"],
    ],
)
def test_refused(client, bad):
    r = client.put("/api/settings", json={"reader_keys": bad})
    assert r.status_code == 400 and r.json()["detail"].startswith("Keyboard shortcuts:")


def test_the_server_knows_the_pages_actions():
    assert tuple(re.findall(r'\{ key: "(\w+)", label', KEYS.read_text(encoding="utf-8"))) == READER_ACTIONS


def test_every_action_is_done_by_the_host_or_the_image_reader():
    host = HOST[HOST.index("const KEY_ACTIONS = {") :].split("\n};", 1)[0]
    images = IMAGES[IMAGES.index("const KEY_SCROLL") : IMAGES.index("/* the wheel over the host's own bars")]
    for action in READER_ACTIONS:
        in_host = re.search(rf"^  {action}[:(]", host, re.M)
        in_images = f'case "{action}"' in images or re.search(rf"\b{action}: -?0", images)
        assert bool(in_host) != bool(in_images), action


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_what_a_key_does():
    script = Path(__file__).with_name("reader_keys.js")
    r = subprocess.run(["node", str(script), str(KEYS)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
