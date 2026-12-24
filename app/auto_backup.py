"""Automatic backups (Settings → Backup → Automatic backups, #594): the export of app/backup.py, made at set times
into /data/backups, and the old ones cleaned up.

- **When**: the settings (KEY) say every day, week, month or a cron expression (app/schedule.py). What's due is worked
  out from the last try (`since` in STATE), not kept in memory: after a restart the times go on, and one or many
  missed while the server was off are made up for by one backup.
- **The files** are mangavibe-auto-<date>-<time>Z.zip, the time in UTC so their order is right in any time zone and
  when the clocks change. Only files with such a name are ever listed, sent or deleted here: never the before-import
  copies or anything else in the folder.
- **Written beside** (.tmp), checked, then renamed: a file with the real name is a whole backup.
- **Clean-up** (to_delete): by age and by number, never the newest one that works. After a backup that worked, when
  the rules change, and once a day; not while the last backup failed.
- **A failure** is on the page and in the admins' notifications until a backup works. The next try is the next time.
"""

import errno
import logging
import os
import re
import sqlite3
import threading
import time as clock
import zipfile
from contextlib import suppress
from datetime import datetime, time, timedelta, UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from app import activity, backup, notifications, schedule
from app.i18n import N_
from app.models import Notification
from app.times import iso_seconds, now

if TYPE_CHECKING:  # types only
    from sqlalchemy.orm import Session

log = logging.getLogger("mangavibe.auto_backup")

KEY = "auto_backup"  # the setting: DEFAULTS' keys
# the setting: {"since": the last try, "trying": one is being made, "error": {"text", "values", "at"} or None}
STATE = "auto_backup_state"
NOTICE = "auto_backup"  # the notification's key

SCHEDULES = ("off", "daily", "weekly", "monthly", "cron")
DEFAULTS: dict[str, Any] = {
    "schedule": "off",
    "time": "03:00",
    "weekday": 1,  # Monday; 7 is Sunday
    "monthday": 1,
    "cron": "0 3 * * *",
    "older_days": 0,  # delete backups older than this many days; 0: never
    "keep": 0,  # keep at most this many; 0: no limit
    "tokens": False,
    "private": [],  # the plugins whose private tables go along
}
RULES = ("older_days", "keep")  # the clean-up's

NAME = re.compile(r"mangavibe-auto-(\d{4}-\d{2}-\d{2}-\d{6})Z\.zip")
STAMP = "%Y-%m-%d-%H%M%S"
CHECK_SECONDS = 20  # how often the loop looks at the clock: also right after a computer slept
CLEAN_SECONDS = 24 * 3600

_unsaved: dict | None = None  # the state when it couldn't be saved (a full disk), so a failure isn't retried at once
_making = threading.Lock()  # held while a backup is made


class Saved(NamedTuple):
    path: Path
    at: datetime
    size: int


# --- the settings and what's due ------------------------------------------------------------------


def settings(db: "Session") -> dict[str, Any]:
    from app.db import get_setting

    found = get_setting(db, KEY)
    return {**DEFAULTS, **(found if isinstance(found, dict) else {})}


def times(conf: dict[str, Any]) -> schedule.Times | None:
    """When the settings say; None when they're off. CronError for a cron expression that isn't one."""
    kind = conf["schedule"]
    if kind == "off":
        return None
    if kind == "cron":
        return schedule.cron(conf["cron"])
    at = time.fromisoformat(conf["time"])
    if kind == "weekly":
        return schedule.every_week(at, conf["weekday"])
    if kind == "monthly":
        return schedule.every_month(at, conf["monthday"])
    return schedule.every_day(at)


def state(db: "Session") -> dict[str, Any]:
    from app.db import get_setting

    found = _unsaved if _unsaved is not None else get_setting(db, STATE)
    return {"since": None, "trying": False, "error": None, **(found if isinstance(found, dict) else {})}


def set_state(db: "Session", **changes: object) -> None:
    """Committed. Kept in memory instead when it can't be saved."""
    global _unsaved
    from app.db import set_setting

    new = {**state(db), **changes}
    try:
        set_setting(db, STATE, new)
        db.commit()
        _unsaved = None
    except Exception:
        log.exception("Could not save the state of the automatic backups")
        db.rollback()
        _unsaved = new


def forget_state(db: "Session") -> None:
    """No last try and no failure. Not committed."""
    global _unsaved
    from app.models import Setting

    _unsaved = None
    db.query(Setting).filter(Setting.key == STATE).delete()
    _take_back_notice(db)


def after_import(db: "Session", before: dict[str, Any]) -> None:
    """The database is an imported one now (app/backup.py); `before`: this server's settings until then. The other
    database's last try and failure say nothing about this server, and its clean-up rules, which nobody was asked
    about, would delete this server's backups: its own stay. Not committed."""
    from app.db import set_setting

    forget_state(db)
    set_setting(db, KEY, {**settings(db), **{k: before[k] for k in RULES}})


def due(db: "Session") -> datetime | None:
    """When the next backup is made (in the past: as soon as the loop looks); None when they're off."""
    when = times(settings(db))
    if when is None:
        return None
    since = state(db)["since"]
    return schedule.next_after(when, datetime.fromisoformat(since) if since else now())


# --- the files ------------------------------------------------------------------------------------


def saved() -> list[Saved]:
    """The automatic backups on the server, the newest first."""
    out = []
    folder = backup.backups_dir()
    for p in folder.iterdir() if folder.is_dir() else ():
        m = NAME.fullmatch(p.name)
        if m:
            with suppress(OSError, ValueError):  # gone meanwhile, or not a date
                out.append(Saved(p, datetime.strptime(m[1], STAMP).replace(tzinfo=UTC), p.stat().st_size))
    return sorted(out, key=lambda f: f.at, reverse=True)


def find(name: str) -> Saved | None:
    """Looked up among the files there are, so a name asked for is never made into a path."""
    return next((f for f in saved() if f.path.name == name), None)


def to_delete(conf: dict[str, Any]) -> list[Saved]:
    """What the clean-up would delete now: backups that are too old or too many, but never the newest that works.
    One dated in the future (made while the clock was wrong) is left alone and doesn't count: it would pass for the
    newest, and every new backup would go at once."""
    at, older, keep = now(), conf["older_days"], conf["keep"]
    files = [f for f in saved() if f.at <= at]
    before = at - timedelta(days=older)
    going = [f for i, f in enumerate(files) if (older and f.at < before) or (keep and i >= keep)]
    if not going:
        return []
    newest = next((f for f in files if backup.is_backup(f.path)), None)
    if newest is None:  # none can be read (a share that's having trouble?): not the moment to delete any
        return []
    return [f for f in going if f != newest]


def clean_up(conf: dict[str, Any]) -> int:
    """Delete the old backups; how many went."""
    gone = 0
    for f in to_delete(conf):
        try:
            f.path.unlink(missing_ok=True)
            gone += 1
        except OSError as e:  # e.g. being downloaded, on Windows: the next clean-up takes it
            log.warning("Could not delete the old backup %s: %s", f.path.name, e)
    if gone:
        log.info("Deleted %d old automatic backups", gone)
    return gone


# --- making one -----------------------------------------------------------------------------------


def _reason(e: Exception) -> tuple[str, dict]:
    """Why a backup failed, for the admins: a text marked N_() and its values. The log has the rest."""
    full = isinstance(e, OSError) and e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
    if full or (isinstance(e, sqlite3.OperationalError) and "disk is full" in str(e)):
        return N_("The disk is full."), {}
    if isinstance(e, backup.ImportRefused):  # the check of the finished file
        return e.text, {k: str(v) for k, v in e.values.items()}
    if isinstance(e, OSError) and e.strerror:
        return N_("The backup can't be written ({error})."), {"error": e.strerror}
    return N_("{kind}. The server's log has the details."), {"kind": type(e).__name__}


def _write(conf: dict[str, Any]) -> tuple[Path, dict]:
    """Make the file: its path and manifest. Nothing is left of one that fails."""
    folder = backup.backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for left in folder.glob("mangavibe-auto-*.zip.tmp"):  # the server was stopped in the middle of one
        left.unlink(missing_ok=True)
    dest = folder / f"mangavibe-auto-{now().strftime(STAMP)}Z.zip"
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        manifest = backup.export_to(
            tmp, include_tokens=conf["tokens"], include_private=conf["private"], check_database=True
        )
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())  # really on the disk before it counts as a backup
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None:
                raise backup.ImportRefused(N_("The backup was damaged while it was written."))
        manifest["size"] = tmp.stat().st_size
        tmp.replace(dest)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise
    return dest, manifest


def make(conf: dict[str, Any]) -> bool:
    """Make a backup now and clean up after it; whether it worked. The admins are told either way."""
    from app import db as database

    with _making:
        try:
            dest, manifest = _write(conf)
        except Exception as e:
            log.exception("The automatic backup failed")
            _failed(*_reason(e))
            return False
        with database.SessionLocal() as db:
            set_state(db, since=iso_seconds(now()), trying=False, error=None)
            _take_back_notice(db)
            db.commit()
            rules = settings(db)  # as they are now: they may have changed while the backup was made
            size = manifest["size"]
            values = {"name": dest.name, "size": f"{max(size / 1048576, 0.1):.1f} MB"}
            _notify(db, "backups", N_("Automatic backup made"), N_("{name} ({size})"), values)
        removed = clean_up(rules)
        log.info("Made the automatic backup %s (%d bytes)", dest.name, size)
        activity.log(
            "backup.automatic",
            dest.name,
            details={
                "private_settings_included": conf["tokens"],
                "activity_log": manifest["activity_log"],
                "private_tables_of": manifest["private"],
                "size": size,
                "removed": removed,
            },
        )
        return True


def _failed(text: str, values: dict) -> None:
    from app import db as database

    activity.log("backup.failed", details={"error": text.format(**values)})
    at = iso_seconds(now())
    with database.SessionLocal() as db:
        if settings(db)["schedule"] == "off":  # switched off meanwhile: no later backup would clear the error
            set_state(db, trying=False)
            return
        set_state(db, since=at, trying=False, error={"text": text, "values": values, "at": at})
        _notify(db, "problems", N_("An automatic backup failed"), text, values)


def _notify(db: "Session", category: str, title: str, body: str, values: dict) -> None:
    """Tell the admins how the last backup went: one notification, each replacing the one before. Committed."""
    try:
        notifications.send(db, category, title, body, "#/settings/backup", key=NOTICE, values=values)
        db.commit()
    except Exception:  # the page says it too
        log.exception("Could not tell the admins about the automatic backup")
        db.rollback()


def _take_back_notice(db: "Session") -> None:
    """Take a failure back from everyone; one about a backup that was made stays."""
    db.query(Notification).filter(
        Notification.plugin == "", Notification.key == NOTICE, Notification.category == "problems"
    ).delete(synchronize_session=False)


def making() -> bool:
    return _making.locked()


# --- the settings change --------------------------------------------------------------------------


def save(db: "Session", conf: dict[str, Any]) -> None:
    """Save checked settings. Another schedule counts from now, so nothing from before is made up for; switched
    off, a failure isn't news any more. Other rules clean up at once."""
    from app.db import set_setting

    old = settings(db)
    off = conf["schedule"] == "off"
    set_setting(db, KEY, conf)
    if off:
        _take_back_notice(db)
    db.commit()  # before set_state(), which rolls back what it can't save: this failing is the caller's to know
    if any(old[k] != conf[k] for k in ("schedule", "time", "weekday", "monthday", "cron")):
        if off:
            set_state(db, since=None, error=None)
        else:
            set_state(db, since=iso_seconds(now()))
    if rules_differ(old, conf):
        clean_up(conf)


def rules_differ(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return any(a[k] != b[k] for k in RULES)


# --- the loop -------------------------------------------------------------------------------------


def tick() -> bool:
    """Make a backup when one is due; whether one was tried."""
    from app import db as database

    with database.SessionLocal() as db:
        conf = settings(db)
        if conf["schedule"] == "off":
            return False
        since = state(db)["since"]
        if since is None or datetime.fromisoformat(since) > now():  # just imported, or the clock was put back
            set_state(db, since=iso_seconds(now()))
            return False
        at = due(db)
        if at is None or at > now():
            return False
        # noted before it starts: one that takes the server down with it (out of memory) isn't due again after
        # every restart
        set_state(db, since=iso_seconds(now()), trying=True)
    make(conf)
    return True


def tell_interrupted() -> None:
    """At the start: a backup the server was stopped in the middle of has failed. The next is at the next time."""
    from app import db as database

    with database.SessionLocal() as db:
        interrupted = state(db)["trying"]
    if interrupted:
        _failed(N_("MangaVibe was stopped while the backup was being made."), {})


def _daily_clean_up() -> None:
    from app import db as database

    with database.SessionLocal() as db:
        conf, failed = settings(db), state(db)["error"]
    if not failed:
        clean_up(conf)


def loop() -> None:
    """Background thread."""
    cleaned: float | None = None
    try:
        tell_interrupted()
    except Exception:
        log.exception("Could not look at the last automatic backup")
    while True:
        clock.sleep(CHECK_SECONDS)  # first: the app starts before a missed backup is made up for
        try:
            tick()
            if cleaned is None or clock.monotonic() - cleaned > CLEAN_SECONDS:
                cleaned = clock.monotonic()
                _daily_clean_up()
        except Exception:
            log.exception("The automatic backups' check failed")


def start() -> None:
    threading.Thread(target=loop, daemon=True, name="auto-backup").start()
