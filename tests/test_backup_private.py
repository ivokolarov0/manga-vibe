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
    # "progress" is the app's own and "x; DROP" no table name: both left out
    private = Private([notes.name, "progress", "x; DROP"], "Include the diary", "What people wrote")

    def on_start(self, ctx: Context, /) -> None:
        notes.create(ctx.db.get_bind(), checkfirst=True)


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


def test_a_plugins_private_tables_stay_out_unless_included(client, tmp_path):
    diary = Diary()
    manager.plugins[diary.id] = diary
    manager._found = (None, {})
    try:
        assert private_tables_of(diary) == [notes.name]  # never the app's own, never a strange name
        with SessionLocal() as db:
            notes.create(db.get_bind(), checkfirst=True)
            db.execute(notes.insert().values(text="dear diary"))
            db.commit()
            manager.load_switches(db)  # remembers the private tables
            assert get_setting(db, PRIVATE_KEY)[diary.id] == [notes.name]
        shown = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == diary.id)
        assert shown["private"] == {"label": "Include the diary", "hint": "What people wrote"}

        rows, kept_progress, manifest = exported(client, tmp_path)
        assert rows == 0 and manifest["private"] == [] and manifest["activity_log"] is False
        rows, progress_too, manifest = exported(client, tmp_path, f"?private={diary.id},nobody")
        assert rows == 1 and manifest["private"] == [diary.id]
        assert kept_progress == progress_too  # "progress" was never emptied

        # the plugin is gone (uninstalled, failed to load): its table still stays out
        del manager.plugins[diary.id]
        manager._found = (None, {})
        with SessionLocal() as db:
            manager.load_switches(db)
            assert get_setting(db, PRIVATE_KEY)[diary.id] == [notes.name]
        assert exported(client, tmp_path)[0] == 0
    finally:
        manager.plugins.pop(diary.id, None)
        manager._found = (None, {})
        with SessionLocal() as db:
            notes.drop(db.get_bind(), checkfirst=True)
            saved = dict(get_setting(db, PRIVATE_KEY, {}) or {})
            saved.pop(diary.id, None)
            set_setting(db, PRIVATE_KEY, saved)
            db.commit()


def test_the_activity_log_is_one_of_them(client):
    from app.plugins.builtin.activity_log import ActivityLog

    assert private_tables_of(ActivityLog()) == ["activity"]
    shown = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "activity-log")
    assert shown["private"]["label"] == "Include the activity log"


def test_app_backup_names_no_plugin_table():
    from pathlib import Path

    source = (Path(__file__).parent.parent / "app" / "backup.py").read_text(encoding="utf-8")
    assert '"activity"' not in source and "ACTIVITY_TABLE" not in source
