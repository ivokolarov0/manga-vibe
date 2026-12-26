"""Automatic backups (Settings → Backup, #594): when they're due (also when the clocks change), making one, a failed
one, and the clean-up of old ones."""

import errno
import io
import json
import sqlite3
import zipfile
from datetime import datetime, time, timedelta, UTC
from zoneinfo import ZoneInfo

import pytest

from app import activity, auto_backup, backup, db as database, schedule
from app.models import Notification
from app.times import iso_seconds, now

SOFIA = ZoneInfo("Europe/Sofia")  # 2026: 29 March 03:00 -> 04:00, 25 October 04:00 -> 03:00


def following(times, start: datetime, n=3) -> list[str]:
    """The next `n` times after `start` (Sofia's clock), as Sofia's clock shows them."""
    out, at = [], start.replace(tzinfo=SOFIA)
    for _ in range(n):
        at = schedule.next_after(times, at, SOFIA)
        assert at is not None
        out.append(at.astimezone(SOFIA).strftime("%m-%d %H:%M"))
    return out


# --- when ---------------------------------------------------------------------------------------------


def test_every_day_week_and_month():
    at = time(3, 0)
    assert following(schedule.every_day(at), datetime(2026, 1, 1, 2, 59)) == [
        "01-01 03:00",
        "01-02 03:00",
        "01-03 03:00",
    ]
    assert following(schedule.every_day(at), datetime(2026, 1, 1, 3, 0), 1) == ["01-02 03:00"]
    # 1 January 2026 is a Thursday
    assert following(schedule.every_week(at, 1), datetime(2026, 1, 1), 2) == ["01-05 03:00", "01-12 03:00"]
    assert following(schedule.every_week(at, 7), datetime(2026, 1, 1), 1) == ["01-04 03:00"]
    assert following(schedule.every_month(at, 31), datetime(2026, 1, 1), 4) == [
        "01-31 03:00",
        "02-28 03:00",
        "03-31 03:00",
        "04-30 03:00",
    ]
    assert following(schedule.every_month(at, 5), datetime(2026, 1, 6), 1) == ["02-05 03:00"]


def test_when_the_clocks_change_its_once_a_day():
    skipped = schedule.every_day(time(3, 30))  # not there on 29 March: an hour later
    assert following(skipped, datetime(2026, 3, 28, 12)) == ["03-29 04:30", "03-30 03:30", "03-31 03:30"]
    assert following(skipped, datetime(2026, 10, 24, 12)) == ["10-25 03:30", "10-26 03:30", "10-27 03:30"]
    # asked in the second 03:15 of that night: 03:30 has been
    later = datetime(2026, 10, 25, 3, 15, tzinfo=SOFIA, fold=1)
    assert schedule.next_after(skipped, later, SOFIA) == datetime(2026, 10, 26, 3, 30, tzinfo=SOFIA)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0 3 * * 1,4", ["01-01 03:00", "01-05 03:00", "01-08 03:00"]),
        ("*/30 22-23 * * *", ["01-01 22:00", "01-01 22:30", "01-01 23:00"]),
        ("5 4 1 feb-apr *", ["02-01 04:05", "03-01 04:05", "04-01 04:05"]),
        ("0 0 * * fri-sun", ["01-02 00:00", "01-03 00:00", "01-04 00:00"]),
        ("0 0 * * sun-sun", ["01-04 00:00", "01-11 00:00", "01-18 00:00"]),
        ("0 0 * * 0-0", ["01-04 00:00", "01-11 00:00", "01-18 00:00"]),
        ("0 0 * * 7", ["01-04 00:00", "01-11 00:00", "01-18 00:00"]),
        ("0 0 15 * MON", ["01-05 00:00", "01-12 00:00", "01-15 00:00"]),  # either day, as in cron
        ("0 0 */10 * 4", ["01-01 00:00", "05-21 00:00", "06-11 00:00"]),  # a * in one: both
        ("0 12 29 2 *", ["02-29 12:00", "02-29 12:00", "02-29 12:00"]),
    ],
)
def test_cron(text, expected):
    start = datetime(2025, 12, 31, 23, 59)
    assert following(schedule.cron(text), start) == expected


@pytest.mark.parametrize(
    "text",
    ["", "0 3 * *", "0 3 * * * *", "60 3 * * *", "0 24 * * *", "0 3 0 * *", "0 3 * 13 *", "0 3 * * 8", "0 3 * * x",
     "*/0 3 * * *", "5-1 3 * * *", "0 3 31 2 *", "0, 3 * * *", "-1 3 * * *", "*/ 3 * * *", "² 3 * * *", "@daily"],
)  # fmt: skip
def test_a_wrong_cron_expression_is_refused(client, text):
    with pytest.raises(schedule.CronError):
        schedule.cron(text)
    r = client.put("/api/backup/auto", json={"schedule": "cron", "cron": text})
    assert r.status_code == 400 and len(r.json()["detail"]) > 10
    assert client.get("/api/backup/auto").json()["settings"]["schedule"] == "off"


def test_what_a_cron_expression_means(client):
    """GET /auto/cron: its numbers, for the page's sentence; a half-typed one is an answer, not a failure."""
    read = lambda text: client.get("/api/backup/auto/cron", params={"text": text}).json()
    r = read("*/30 9 1 * mon-fri")
    assert r["error"] is None and r["minutes"] == [0, 30] and r["hours"] == [9] and r["days"] == [1]
    assert r["months"] == list(range(1, 13)) and r["weekdays"] == [1, 2, 3, 4, 5] and r["either"] is True
    assert read("0 0 * * 6-7")["weekdays"] == [0, 6]
    assert read("0 9 *")["error"] and read("61 * * * *")["error"]
    assert read("00000000099 3 * * *")["error"]  # was read as 0, then used as 99


# --- making them --------------------------------------------------------------------------------------


@pytest.fixture
def auto(client):
    """The automatic backups as new, and nothing left after."""

    def clear():
        with database.SessionLocal() as db:
            auto_backup.forget_state(db)
            db.query(Notification).filter(Notification.key == auto_backup.NOTICE).delete()
            database.set_setting(db, auto_backup.KEY, {})
            db.commit()
        for f in backup.backups_dir().glob("mangavibe-auto-*"):
            f.unlink()

    clear()
    yield client
    clear()


@pytest.fixture
def logged(monkeypatch):
    seen = []
    monkeypatch.setattr(activity, "log", lambda kind, summary="", **k: seen.append((kind, summary, k.get("details"))))
    return seen


def put(client, delete=0, **changes):
    r = client.put(f"/api/backup/auto?delete={delete}", json=changes)
    assert r.status_code == 200, r.text
    return r.json()


def tried(ago: timedelta) -> None:
    with database.SessionLocal() as db:
        auto_backup.set_state(db, since=iso_seconds(now() - ago))


def old_backup(days: float, content: bytes | None = None):
    """A backup file made `days` ago (a small one that works, unless `content` is given)."""
    folder = backup.backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"mangavibe-auto-{(now() - timedelta(days=days)).strftime(auto_backup.STAMP)}Z.zip"
    if content is None:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("manifest.json", json.dumps({"app": "MangaVibe", "format": 1, "schema": 1}))
            z.writestr("mangavibe.db", b"")
        content = out.getvalue()
    path.write_bytes(content)
    return path


def notices() -> list[Notification]:
    with database.SessionLocal() as db:
        return db.query(Notification).filter(Notification.key == auto_backup.NOTICE).all()


def test_off_until_switched_on(auto):
    s = auto.get("/api/backup/auto").json()
    assert s["settings"]["schedule"] == "off" and s["due"] is None and s["files"] == []
    assert s["settings"]["tokens"] is False and s["settings"]["private"] == []
    tried(timedelta(days=30))
    assert auto_backup.tick() is False


def test_due_is_shown_and_kept_over_a_restart(auto):
    s = put(auto, schedule="daily", time="04:30")
    assert s["due"].endswith("T04:30:00") and s["time_zone"]
    assert auto_backup.tick() is False  # switched on now: nothing to make up for
    assert auto.get("/api/backup/auto").json()["due"] == s["due"]  # only from what's saved


def test_missed_ones_are_made_once(auto, logged):
    put(auto, schedule="daily")
    tried(timedelta(days=5))  # the server was off
    assert auto_backup.tick() is True
    assert auto_backup.tick() is False
    [f] = auto.get("/api/backup/auto").json()["files"]
    [(name, details)] = [(s, d) for kind, s, d in logged if kind == "backup.automatic"]
    assert name == f["name"] and details["size"] == f["size"] and details["private_settings_included"] is False


def test_it_can_be_imported(auto):
    from app.scanner import walker

    auto.put("/api/plugins/github-token", json={"token": "ghp_secret"})
    try:
        put(auto, schedule="daily", keep=3)
        tried(timedelta(days=2))
        assert auto_backup.tick()
        [f] = auto.get("/api/backup/auto").json()["files"]
        r = auto.get(f"/api/backup/auto/files/{f['name']}")
        assert r.status_code == 200 and f["name"] in r.headers["content-disposition"]
        assert b"ghp_secret" not in zipfile.ZipFile(io.BytesIO(r.content)).read("mangavibe.db")
        put(auto, schedule="off", keep=0, older_days=90)
        r = auto.post("/api/backup/import", content=r.content, headers={"Content-Type": "application/zip"})
        assert r.status_code == 200, r.text
        while walker.status["running"]:
            pass
        walker.scan_all()
        # the schedule came along, but not the clean-up rules, which would delete this server's backups unasked;
        # the last try in the file (two days ago) doesn't make another at once
        s = auto.get("/api/backup/auto").json()["settings"]
        assert s["schedule"] == "daily" and s["keep"] == 0 and s["older_days"] == 90
        assert auto_backup.tick() is False and auto_backup.tick() is False
    finally:
        auto.put("/api/plugins/github-token", json={"token": ""})


@pytest.mark.parametrize("where", ["export", "check"])
def test_a_failed_backup_is_told_and_removes_nothing(auto, logged, monkeypatch, where):
    old = [old_backup(40), old_backup(50)]
    put(auto, schedule="daily")
    with database.SessionLocal() as db:  # rules that would delete the older one after a backup that works
        database.set_setting(db, auto_backup.KEY, {**auto_backup.settings(db), "keep": 1})
        db.commit()
    tried(timedelta(days=2))
    real = backup.export_to

    def full(dest, **k):
        dest.write_bytes(b"half a file")
        raise OSError(errno.ENOSPC, "No space left on device")

    def damaged(dest, **k):
        manifest = real(dest, **k)
        with zipfile.ZipFile(dest) as z:
            info = z.getinfo("mangavibe.db")
        data = bytearray(dest.read_bytes())
        # inside the database's own bytes: the check doesn't cover every byte of the zip's headers
        data[info.header_offset + 30 + len(info.filename) + info.compress_size // 2] ^= 0xFF
        dest.write_bytes(data)
        return manifest

    monkeypatch.setattr(backup, "export_to", full if where == "export" else damaged)
    assert auto_backup.tick() is True
    assert auto_backup.tick() is False  # the next try is the next time, not at once
    auto_backup._daily_clean_up()
    assert sorted(backup.backups_dir().glob("mangavibe-auto-*")) == sorted(old)  # nothing half-written, none gone
    s = auto.get("/api/backup/auto").json()
    if where == "export":
        assert s["error"]["text"] == "The disk is full."
    assert s["error"]["text"] and "backup.failed" in [kind for kind, *_ in logged]
    assert [n.category for n in notices()] == ["problems"]

    monkeypatch.setattr(backup, "export_to", real)
    tried(timedelta(days=2))
    assert auto_backup.tick() is True
    assert auto.get("/api/backup/auto").json()["error"] is None
    assert [n.category for n in notices()] == ["backups"]  # in the failure's place
    assert not any(p.exists() for p in old)


def test_a_backup_made_is_told_once_unless_muted(auto):
    put(auto, schedule="daily")
    for _ in range(2):  # the second replaces the first, unread again
        tried(timedelta(days=2))
        assert auto_backup.tick()
        [n] = [n for n in auto.get("/api/notifications").json()["items"] if n["category"] == "backups"]
        assert n["read"] is False and n["title"] == "Automatic backup made" and n["link"] == "#/settings/backup"
        assert n["body"].startswith("mangavibe-auto-") and n["body"].endswith(" MB)")
        auto.post(f"/api/notifications/{n['id']}/read")
    put(auto, schedule="off")
    [left] = notices()  # still true

    auto.delete(f"/api/notifications/{left.id}")
    muted = auto.get("/api/notifications/muted").json()["categories"]
    auto.put("/api/notifications/muted", json={"categories": [*muted, "backups"]})
    try:
        put(auto, schedule="daily")
        tried(timedelta(days=2))
        assert auto_backup.tick() and notices() == []
    finally:
        auto.put("/api/notifications/muted", json={"categories": muted})


def test_a_damaged_database_is_no_backup(auto, monkeypatch, tmp_path):
    bad = tmp_path / "bad.db"
    conn = sqlite3.connect(bad)
    conn.execute("CREATE TABLE x (y)")  # no schema_version: an import would refuse it
    conn.close()
    monkeypatch.setattr(backup, "copy_db", lambda src, dst: dst.write_bytes(bad.read_bytes()))
    assert auto_backup.make(dict(auto_backup.DEFAULTS)) is False
    assert auto_backup.saved() == []


def test_a_state_that_cant_be_saved_isnt_retried_at_once(auto, monkeypatch):
    put(auto, schedule="daily")
    tried(timedelta(days=2))
    monkeypatch.setattr(backup, "export_to", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))

    def no_room(*a):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(database, "set_setting", no_room)
    assert auto_backup.tick() is True
    assert auto_backup.tick() is False
    assert auto.get("/api/backup/auto").json()["error"]["text"] == "The disk is full."


def test_settings_that_cant_be_saved_delete_nothing(auto, monkeypatch):
    from sqlalchemy.orm import Session

    files = [old_backup(d) for d in (1, 2)]

    def locked(self):
        raise sqlite3.OperationalError("database is locked")

    with database.SessionLocal() as db, monkeypatch.context() as m:
        m.setattr(Session, "commit", locked)
        with pytest.raises(sqlite3.OperationalError):
            auto_backup.save(db, {**auto_backup.DEFAULTS, "schedule": "daily", "keep": 1})
    assert all(f.exists() for f in files)
    assert auto.get("/api/backup/auto").json()["settings"]["schedule"] == "off"


def during_the_backup(monkeypatch, do, fail=False):
    """Run `do` while a backup is being made."""
    real = backup.export_to

    def export_to(dest, **k):
        manifest = real(dest, **k)
        do()
        if fail:
            raise OSError(errno.ENOSPC, "No space left on device")
        return manifest

    monkeypatch.setattr(backup, "export_to", export_to)


def test_rules_changed_while_a_backup_is_made_count(auto, monkeypatch):
    files = [old_backup(d) for d in (1, 2)]
    put(auto, schedule="daily", keep=2)
    tried(timedelta(days=2))
    during_the_backup(monkeypatch, lambda: put(auto, keep=0))
    assert auto_backup.tick() is True
    assert len(auto_backup.saved()) == 3 and all(f.exists() for f in files)


def test_a_failure_after_switching_off_isnt_kept(auto, monkeypatch, logged):
    put(auto, schedule="daily")
    tried(timedelta(days=2))
    during_the_backup(monkeypatch, lambda: put(auto, schedule="off"), fail=True)
    assert auto_backup.tick() is True
    assert auto.get("/api/backup/auto").json()["error"] is None and notices() == []
    assert "backup.failed" in [kind for kind, *_ in logged]


def test_an_export_after_an_import_strips_the_new_databases_private_tables(auto, monkeypatch, tmp_path):
    """The list of private tables is read once the export has its turn, not while it waits for an import."""
    from app.plugins import manager

    real, held = manager.private_tables, []

    def private_tables(db, warn=False):
        held.append(backup._one_at_a_time.locked())
        return real(db, warn)

    monkeypatch.setattr(manager, "private_tables", private_tables)
    backup.export_to(tmp_path / "x.zip")
    assert held == [True]


def test_a_backup_that_stops_the_server_isnt_tried_at_every_start(auto, monkeypatch):
    put(auto, schedule="daily")
    tried(timedelta(days=2))

    def killed(conf):
        raise SystemExit

    with monkeypatch.context() as m:
        m.setattr(auto_backup, "make", killed)
        with pytest.raises(SystemExit):
            auto_backup.tick()
    # the next start
    assert auto_backup.tick() is False
    auto_backup.tell_interrupted()
    assert "stopped" in auto.get("/api/backup/auto").json()["error"]["text"]
    assert [n.category for n in notices()] == ["problems"]
    auto_backup.tell_interrupted()  # told once
    with database.SessionLocal() as db:
        assert auto_backup.state(db)["trying"] is False


def test_what_an_interrupted_export_left_is_removed_at_the_start(client):
    from app import config

    root = config.DATA_DIR / ".backup-work"
    export, import_ = root / "tmpexport", root / "tmpimport"
    export.mkdir(parents=True)
    (export / "mangavibe.db").write_bytes(b"a copy")
    (root / "tmp1.zip").write_bytes(b"half")
    (import_ / "old" / "covers").mkdir(parents=True)
    poster = import_ / "old" / "covers" / "1.jpg"
    poster.write_bytes(b"the only copy")
    try:
        backup.clear_work()
        assert list(root.iterdir()) == [import_] and poster.exists()
    finally:
        poster.unlink()
        for d in (poster.parent, import_ / "old", import_):
            d.rmdir()


# --- the clean-up -------------------------------------------------------------------------------------


def test_never_and_no_limit_remove_nothing(auto):
    files = [old_backup(d) for d in (1, 400, 4000)]
    assert auto_backup.clean_up(dict(auto_backup.DEFAULTS)) == 0
    assert all(f.exists() for f in files)


def test_by_age_and_by_number(auto):
    files = [old_backup(d) for d in (1, 5, 10, 40)]
    names = lambda **rules: [f.path for f in auto_backup.to_delete({**auto_backup.DEFAULTS, **rules})]
    assert names(older_days=7) == files[2:]
    assert names(keep=3) == files[3:]
    assert names(older_days=7, keep=1) == files[1:]  # either one
    assert names(older_days=30, keep=3) == files[3:]


def test_the_newest_that_works_is_kept(auto):
    broken, works, older = old_backup(20, b"not a zip"), old_backup(30), old_backup(40)
    conf = {**auto_backup.DEFAULTS, "older_days": 7, "keep": 1}
    assert [f.path for f in auto_backup.to_delete(conf)] == [broken, older]
    works.unlink()
    older.unlink()
    assert auto_backup.to_delete(conf) == []  # none can be read: left alone


def test_one_from_the_future_doesnt_push_out_new_ones(auto):
    future, new, old = old_backup(-1000), old_backup(0), old_backup(1)
    assert auto_backup.clean_up({**auto_backup.DEFAULTS, "keep": 1}) == 1
    assert future.exists() and new.exists() and not old.exists()


@pytest.mark.parametrize("what", ["encrypted", "method"])
def test_a_damaged_directory_in_the_zip_is_no_backup(auto, what):
    """zipfile raises RuntimeError or NotImplementedError for these."""
    good = old_backup(2)
    data = bytearray(good.read_bytes())
    entry = data.index(b"PK\x01\x02")
    if what == "encrypted":
        data[entry + 8] |= 1
    else:
        data[entry + 10] = 77
    broken = old_backup(1, bytes(data))
    assert backup.is_backup(good) and not backup.is_backup(broken)
    assert auto_backup.to_delete({**auto_backup.DEFAULTS, "keep": 1}) == []  # the good one is the newest that works


def test_only_automatic_backups_are_touched(auto):
    folder = backup.backups_dir()
    for days in (1, 2):
        old_backup(days)
    others = [folder / "before-import-2020-01-01-000000.db", folder / "mangavibe-auto-notes.zip"]
    for p in others:
        p.write_bytes(b"x")
    try:
        assert auto_backup.clean_up({**auto_backup.DEFAULTS, "older_days": 1, "keep": 1}) == 1
        assert all(p.exists() for p in others)
        for p in others:
            assert auto.delete(f"/api/backup/auto/files/{p.name}").status_code == 404
            assert auto.get(f"/api/backup/auto/files/{p.name}").status_code == 404
    finally:
        for p in others:
            p.unlink(missing_ok=True)


def test_a_stricter_choice_asks_first(auto):
    files = [old_backup(d) for d in (1, 2, 3)]
    r = auto.put("/api/backup/auto", json={"keep": 1})
    assert r.status_code == 409 and r.json()["detail"]["delete"] == 2
    assert all(f.exists() for f in files)
    assert auto.get("/api/backup/auto").json()["settings"]["keep"] == 0
    assert [f["name"] for f in put(auto, delete=2, keep=1)["files"]] == [files[0].name]


def test_wrong_settings_are_refused(auto):
    for bad in (
        {"schedule": "hourly"},
        {"time": "24:00"},
        {"time": "3:00"},
        {"weekday": 0},
        {"monthday": 32},
        {"keep": -1},
        {"older_days": "x"},
        {"tokens": "yes"},
        {"private": "activity-log"},
    ):
        assert auto.put("/api/backup/auto", json=bad).status_code == 400, bad


def test_delete_one(auto, logged):
    f = old_backup(1)
    assert auto.delete(f"/api/backup/auto/files/{f.name}").json()["files"] == []
    assert not f.exists() and logged[0][:2] == ("backup.deleted", f.name)


def test_utc_names_sort_by_time(auto):
    a, b = old_backup(2), old_backup(1)
    assert [s.path for s in auto_backup.saved()] == [b, a]
    assert auto_backup.saved()[0].at.tzinfo is UTC
