"""Uninstalling a plugin the owner added (Settings -> Plugins -> a plugin's page, #426)."""

from tests.test_plugin_updates import PKG, PLUGINS, gh, ghz, info, pkg_files, plugin_file, source_zip  # noqa: F401


def _setting(key, default=None):
    from app.db import SessionLocal, get_setting

    with SessionLocal() as db:
        return get_setting(db, key, default)


def _plugin(client, plugin_id) -> dict | None:
    """The plugin's row in /api/plugins, or None when it isn't listed."""
    return next((p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == plugin_id), None)


def test_uninstall_a_file_plugin(client, gh):
    from app.plugins import manager

    client.post("/api/plugins/hello/updates/check")
    gh.files["v1.1.0"] = plugin_file("1.1.0")
    client.post("/api/plugins/hello/updates/install")  # leaves hello-1.0.0.py in plugins/.backup
    assert (PLUGINS / ".backup" / "hello-1.0.0.py").exists()
    (PLUGINS / ".backup" / "hello-world-2.0.py").write_text(plugin_file("2.0", plugin_id="world"))  # not its own
    assert info(client)["removable"] and info(client)["enabled"]
    assert "hello" in _setting("plugins_known", [])
    # a file it can't get again (ctx.data_dir, Plugin API 81): kept for when it's installed again
    from app import config
    from app.db import SessionLocal
    from app.plugins import Context

    with SessionLocal() as db:
        saved = Context(manager.plugins["hello"], db).data_dir / "model.bin"
    assert saved.parent == config.PLUGIN_DATA_DIR / "hello"
    assert config.CACHE_DIR not in saved.parents  # emptying the cache never takes it
    saved.write_bytes(b"weights")

    r = client.post("/api/plugins/hello/uninstall")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Hello uninstalled"
    assert "hello" not in {p["id"] for p in r.json()["plugins"]} and "hello" not in manager.plugins
    assert not (PLUGINS / "hello.py").exists() and not list((PLUGINS / "__pycache__").glob("hello.*.pyc"))
    assert not (PLUGINS / ".backup" / "hello-1.0.0.py").exists()
    assert (PLUGINS / ".backup" / "hello-world-2.0.py").exists()
    (PLUGINS / ".backup" / "hello-world-2.0.py").unlink()
    assert not list((PLUGINS / ".staging").glob("hello*"))
    # forgotten: installed again, it starts like a new plugin
    assert "hello" not in _setting("plugins_known", []) and "hello" not in _setting("plugins_disabled", [])
    assert "hello" not in _setting("plugin_updates", {})
    assert saved.read_bytes() == b"weights"  # its own files stay, like its settings
    import shutil

    shutil.rmtree(saved.parent)
    manager.wait_idle()
    logged = client.get("/api/plugins/activity-log/api/entries").json()["entries"]
    assert any(
        e["kind"] == "plugin.uninstalled" and e["summary"] == "Hello" and e["details"] == {"version": "1.1.0"}
        for e in logged
    )

    assert client.post("/api/plugins/hello/uninstall").status_code == 404


def test_uninstall_a_folder_plugin(client, ghz):
    client.post("/api/plugins/hellopkg/updates/check")
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    client.post("/api/plugins/hellopkg/updates/install")
    assert (PLUGINS / ".backup" / f"{PKG}-1.0.0").is_dir()
    r = client.post("/api/plugins/hellopkg/uninstall")
    assert r.status_code == 200, r.text
    assert not (PLUGINS / PKG).exists() and not (PLUGINS / ".backup" / f"{PKG}-1.0.0").exists()
    assert _plugin(client, "hellopkg") is None


def test_built_in_and_shared_plugins_stay(client, gh):
    from app.plugins import Plugin, manager

    builtin = _plugin(client, "anilist")
    assert builtin is not None and builtin["removable"] is False
    assert client.post("/api/plugins/anilist/uninstall").status_code == 400
    assert _plugin(client, "anilist") is not None

    # a file holding two plugins: deleting it would take the other one too
    class Other(Plugin):
        id = "hello-other"

    manager.plugins["hello-other"] = Other()
    manager.paths["hello-other"] = manager.paths["hello"]
    try:
        assert info(client)["removable"] is False
        assert client.post("/api/plugins/hello/uninstall").status_code == 400
        assert (PLUGINS / "hello.py").exists()
    finally:
        del manager.plugins["hello-other"], manager.paths["hello-other"]


def test_a_plugin_that_wont_switch_off_stays(client, gh, monkeypatch):
    from app.plugins import manager

    monkeypatch.setattr(
        type(manager.plugins["hello"]), "can_switch_off", lambda self, ctx: "Busy right now", raising=False
    )
    r = client.post("/api/plugins/hello/uninstall")
    assert r.status_code == 409 and "Busy right now" in r.text
    assert (PLUGINS / "hello.py").exists() and info(client)["enabled"]
