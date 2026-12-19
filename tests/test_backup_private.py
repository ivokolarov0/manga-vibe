"""Plugins' private tables in a backup (Plugin API 74, #481): left out, empty, unless the admin includes them."""

import io
import json
import sqlite3
import zipfile

from sqlalchemy import Column, Integer, MetaData, String, Table

from app.db import SessionLocal, get_setting, set_setting
from app.plugins import PRIVATE_KEY, Context, Plugin, Private, manager, private_tables_of

notes = Table("private_test_notes", MetaData(), Column("id", Integer, primary_key=True), Column("text", String))


class Diary(Plugin):
    id = "diary-test"
    name = "Diary"
    # "progress" is the app's own and "x; DROP" no table name: both left out. Another case than the table
    # was made with: SQLite's names are case-insensitive
    private = Private(["Private_Test_Notes", "progress", "x; DROP"], "Include the diary", "What people wrote")

    def on_start(self, ctx: Context, /) -> None:
        notes.create(ctx.db.get_bind(), checkfirst=True)


class Copycat(Plugin):
    """Claims the diary's table too: including the diary still keeps it."""

    id = "copycat-test"
    private = Private([notes.name], "Include the copycat")


def exported(client, tmp_path, query=""):
    r = client.get(f"/api/backup/export{query}")
    assert r.status_code == 200, r.text
    z = zipfile.ZipFile(io.BytesIO(r.content))
    path = tmp_path / "copy.db"
    path.write_bytes(z.read("mangavibe.db"))
    con = sqlite3.connect(path)
    try:
        rows = con.execute(f"SELECT COUNT(*) FROM {notes.name}").fetchone()[0]
        progress = con.execute("SELECT COUNT(*) FROM progress").fetchone()[0]
    finally:
        con.close()
    return rows, progress, json.loads(z.read("manifest.json"))


def switches_again():
    with SessionLocal() as db:
        manager.load_switches(db)
        db.commit()  # start() commits it in the app
        return get_setting(db, PRIVATE_KEY)


def test_a_plugins_private_tables_stay_out_unless_included(client, tmp_path):
    diary, copycat = Diary(), Copycat()
    with SessionLocal() as db:
        before = {k: get_setting(db, k) for k in ("plugins_known", "plugins_disabled", PRIVATE_KEY)}
    manager.plugins[diary.id] = diary
    manager._found = (None, {})
    try:
        assert private_tables_of(diary) == ["Private_Test_Notes"]  # never the app's own, never a strange name
        with SessionLocal() as db:
            notes.create(db.get_bind(), checkfirst=True)
            db.execute(notes.insert().values(text="dear diary"))
            db.commit()
        assert switches_again()[diary.id] == ["Private_Test_Notes"]  # remembered
        shown = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == diary.id)
        assert shown["private"] == {"label": "Include the diary", "hint": "What people wrote"}

        rows, kept_progress, manifest = exported(client, tmp_path)
        assert rows == 0 and manifest["private"] == [] and manifest["activity_log"] is False
        rows, progress_too, manifest = exported(client, tmp_path, f"?private={diary.id},nobody")
        assert rows == 1 and manifest["private"] == [diary.id]
        assert kept_progress == progress_too  # "progress" was never emptied

        # another plugin claiming the same table doesn't empty what the admin included
        manager.plugins[copycat.id] = copycat
        assert exported(client, tmp_path, f"?private={diary.id}")[0] == 1
        del manager.plugins[copycat.id]

        # the plugin is gone (uninstalled, failed to load): its table still stays out
        del manager.plugins[diary.id]
        manager._found = (None, {})
        assert switches_again()[diary.id] == ["Private_Test_Notes"]
        assert exported(client, tmp_path)[0] == 0

        # a remembered name is checked again (an imported backup could say anything)
        with SessionLocal() as db:
            set_setting(db, PRIVATE_KEY, {"evil-test": ["progress", "Book", "sqlite_master"], diary.id: [notes.name]})
            db.commit()
            assert "evil-test" not in manager.private_tables(db)
        assert exported(client, tmp_path)[1] == kept_progress
    finally:
        manager.plugins.pop(diary.id, None)
        manager.plugins.pop(copycat.id, None)
        manager._found = (None, {})
        with SessionLocal() as db:
            notes.drop(db.get_bind(), checkfirst=True)
            for key, value in before.items():
                set_setting(db, key, value)
            db.commit()
        switches_again()
        manager.disabled.discard(diary.id)


def test_the_activity_log_is_one_of_them(client):
    from app.plugins import BUILTIN_PRIVATE
    from app.plugins.builtin.activity_log import ActivityLog

    assert private_tables_of(ActivityLog()) == ["activity"] == BUILTIN_PRIVATE["activity-log"]
    shown = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "activity-log")
    assert shown["private"]["label"] == "Include the activity log"
    # not loaded, and never remembered (the first start after an update, the plugin failing to load): out
    log = manager.plugins.pop("activity-log")
    try:
        with SessionLocal() as db:
            saved = get_setting(db, PRIVATE_KEY)
            set_setting(db, PRIVATE_KEY, {})
            assert manager.private_tables(db)["activity-log"] == ["activity"]
            set_setting(db, PRIVATE_KEY, saved)
            db.commit()
    finally:
        manager.plugins["activity-log"] = log


def test_app_backup_names_no_plugin_table():
    from pathlib import Path

    source = (Path(__file__).parent.parent / "app" / "backup.py").read_text(encoding="utf-8")
    assert '"activity"' not in source and "ACTIVITY_TABLE" not in source
