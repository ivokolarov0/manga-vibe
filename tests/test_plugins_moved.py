"""A built-in plugin that moved to its own repo is installed from there by itself after the update, for whoever had
it on (MOVED in app/plugins/__init__.py, install_moved() in app/plugin_sources.py)."""

import shutil

import pytest

from app import plugin_sources
from app.db import SessionLocal, get_setting, set_setting
from app.plugins import ARRIVED_KEY, MOVED, manager
from tests.test_plugin_sources import PLUGINS, src, zipball  # noqa: F401 - src is a fixture

PID = "srcfolder"
KEYS = ("plugins_known", "plugins_disabled", "plugins_moved", ARRIVED_KEY)
CODE = """from app.plugins import Plugin, SettingDef

class P(Plugin):
    id = 'srcfolder'
    name = 'Folder one'
    version = '1.0.0'
    permissions = ['Reads the library']
    settings_fields = [SettingDef('size', 'Size', default='small')]
"""


@pytest.fixture
def moved(src, monkeypatch):
    """srcfolder as a plugin that was built in: seen before, on, with a setting saved, and gone from the app."""
    src.zips["someone/srcfolder"] = zipball("top", {"srcfolder/__init__.py": CODE})
    monkeypatch.setitem(
        MOVED,
        PID,
        {
            "name": "Folder one",
            "url": "https://github.com/someone/srcfolder",
            "repo": "someone/srcfolder",
            "folder": "srcfolder",
            "version": "v1.0.0",
        },
    )
    with SessionLocal() as db:
        before = {k: get_setting(db, k, []) for k in KEYS}
        set_setting(db, "plugins_known", sorted({*before["plugins_known"], PID}))
        set_setting(db, f"plugin:{PID}", {"size": "big"})
        db.commit()
        manager.load_switches(db)
    yield src
    shutil.rmtree(PLUGINS / PID, ignore_errors=True)
    plugin_sources.move_errors.clear()
    with SessionLocal() as db:
        for k, v in before.items():
            set_setting(db, k, v)
        set_setting(db, f"plugin:{PID}", {})
        db.commit()
        manager.load()
        manager.load_switches(db)
        manager.start(db)


def _install():
    with SessionLocal() as db:
        return plugin_sources.install_moved(db)


def _restart():
    with SessionLocal() as db:
        manager.load()
        manager.load_switches(db)
        manager.start(db)


def _info(client):
    return client.get("/api/plugins").json()


def test_it_is_installed_and_stays_on(client, moved):
    [listed] = _info(client)["moved"]
    assert (listed["id"], listed["version"]) == (PID, "v1.0.0") and "error" not in listed
    assert _install() == [PID]
    # the release the app names, not whatever is newest, and nobody was asked for its permissions
    urls = [u for u, _ in moved.requests]
    assert any(u.endswith("/zipball/v1.0.0") for u in urls) and not any("releases/latest" in u for u in urls)
    info = _info(client)
    p = next(p for p in info["plugins"] if p["id"] == PID)
    assert p["enabled"] and not p["builtin"] and p["removable"]
    assert next(s["value"] for s in p["settings"] if s["key"] == "size") == "big"
    assert info["moved"] == [] and _install() == []


def test_one_that_was_off_is_left_alone(client, moved):
    with SessionLocal() as db:
        set_setting(db, "plugins_disabled", sorted({*manager.disabled, PID}))
        db.commit()
        manager.load_switches(db)
    assert _info(client)["moved"] == [] and _install() == []
    assert not (PLUGINS / PID).exists()


def test_a_new_install_gets_nothing(client, moved):
    with SessionLocal() as db:
        set_setting(db, "plugins_known", [x for x in get_setting(db, "plugins_known", []) if x != PID])
        db.commit()
        manager.load_switches(db)
    assert _install() == []


def test_a_failure_is_shown_and_tried_again(client, moved):
    good = moved.zips["someone/srcfolder"]
    moved.zips["someone/srcfolder"] = b"not a zip"
    assert _install() == []
    [listed] = _info(client)["moved"]
    assert "zip" in listed["error"]
    _restart()  # still waiting after a restart, and still on
    assert PID in plugin_sources.moving() and PID not in manager.disabled
    moved.zips["someone/srcfolder"] = good
    assert _install() == [PID]
    assert _info(client)["moved"] == [] and not plugin_sources.move_errors


def test_uninstalled_it_stays_away(client, moved):
    assert _install() == [PID]
    assert client.post(f"/api/plugins/{PID}/uninstall").status_code == 200
    _restart()
    assert _info(client)["moved"] == [] and _install() == []


def test_deleted_by_hand_it_stays_away(client, moved):
    assert _install() == [PID]
    shutil.rmtree(PLUGINS / PID)
    _restart()
    assert _info(client)["moved"] == [] and _install() == []


def test_every_move_can_be_downloaded():
    """What MOVED says about the ones that move by themselves is what plugins.json lists."""
    import json
    from pathlib import Path

    raw = json.loads((Path(__file__).parent.parent / "plugins.json").read_text(encoding="utf-8"))
    listed = {p["id"]: p for p in raw["plugins"]}
    for pid, m in MOVED.items():
        if "version" in m:
            assert (listed[pid]["repo"], listed[pid]["folder"]) == (m["repo"], m["folder"])
            assert m["version"].startswith("v") and m["url"] == f"https://github.com/{m['repo']}"
            assert pid not in manager.plugins or not manager.is_builtin(pid)
