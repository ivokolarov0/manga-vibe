"""Settings → Backup: export everything into one file, import it again (app/backup.py, issue #262), and the
automatic backups (app/auto_backup.py, #594)."""

import logging
import os
import re
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app import activity, auto_backup, backup, config, schedule
from app.api.common import Route
from app.api.setting_rules import on_off, one_of, Rule, SettingError, whole
from app.db import get_db
from app.i18n import N_, t, tn
from app.times import iso_seconds, now
from app.users import manage

log = logging.getLogger("mangavibe")

router = APIRouter(prefix="/api/backup", dependencies=[manage], route_class=Route)  # admins only

READY_PREFIX = "export-"
READY_KEEP_SECONDS = 3600  # a prepared export nobody downloaded is removed after an hour


def _work() -> Path:
    d = config.DATA_DIR / ".backup-work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _temp_file(suffix: str, prefix: str = "tmp") -> Path:
    """A file on the data volume (an export can be big; /tmp may be small)."""
    fd, name = tempfile.mkstemp(suffix=suffix, prefix=prefix, dir=_work())
    os.close(fd)
    return Path(name)


def _file_name() -> str:
    return f"mangavibe-backup-{date.today().isoformat()}.zip"


def _build(tokens: bool, activity_log: bool, private: str, prefix: str = "tmp") -> Path:
    """Make the export; `private`: the plugins whose private tables go along, comma-separated ids."""
    path = _temp_file(".zip", prefix)
    try:
        manifest = backup.export_to(
            path,
            include_tokens=tokens,
            include_activity=activity_log,
            include_private=[p.strip() for p in private.split(",") if p.strip()],
        )
    except Exception:
        path.unlink(missing_ok=True)
        raise
    _exported(path, tokens, manifest)
    return path


@router.get("/export")
def export(tokens: bool = False, activity_log: bool = False, private: str = "") -> FileResponse:
    """The export as a download. `tokens`: the GitHub token and the plugins' secret settings go along;
    `private`: the private tables (Plugin.private, Plugin API 74) of these plugins do, comma-separated ids
    (`activity_log`: the Activity log's, as before; Settings → Activity, #283)."""
    path = _build(tokens, activity_log, private)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=_file_name(),
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@router.post("/export")
def prepare_export(tokens: bool = False, activity_log: bool = False, private: str = "") -> dict:
    """Make the export and say where to download it (GET /download/<id>). The page shows that it's
    working while this runs (it can take a while), then the browser downloads the ready file at once."""
    for old in _work().glob(READY_PREFIX + "*.zip"):  # ones nobody downloaded
        try:
            if time.time() - old.stat().st_mtime > READY_KEEP_SECONDS:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    path = _build(tokens, activity_log, private, READY_PREFIX)
    return {"id": path.name, "file": _file_name(), "size": path.stat().st_size}


def _exported(path: Path, tokens: bool, manifest: dict) -> None:
    # whether the tokens went along is worth knowing (named so the log's secret filter keeps it: it isn't one)
    activity.log(
        "backup.exported",
        _file_name(),
        details={
            "private_settings_included": bool(tokens),
            "activity_log": bool(manifest.get("activity_log")),
            "private_tables_of": manifest.get("private", []),  # the plugins whose private tables went along
            "size": path.stat().st_size,
        },
    )


@router.get("/download/{export_id}")
def download(export_id: str) -> FileResponse:
    """A prepared export (POST /export), once: it's removed after it was sent."""
    # looked up among the prepared exports, so the name asked for is never made into a path
    path = next((p for p in _work().glob(READY_PREFIX + "*.zip") if p.name == export_id), None)
    if path is None:
        raise HTTPException(404, "This export isn't there anymore: export again.")
    return FileResponse(
        path,
        media_type="application/zip",
        filename=_file_name(),
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


def _auto_time(setting: str, v: object) -> str:
    if not isinstance(v, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v, re.ASCII):
        raise SettingError(t("{setting}: a time from 00:00 to 23:59", setting=setting))
    return v


def _auto_cron(setting: str, v: object) -> str:
    if not isinstance(v, str) or len(v) > 200:
        raise SettingError(t("{setting}: a cron expression", setting=setting))
    schedule.cron(v)  # CronError says what's wrong with it
    return " ".join(v.split())


def _auto_private(setting: str, v: object) -> list[str]:
    if not isinstance(v, list) or len(v) > 200 or any(not isinstance(x, str) or not 0 < len(x) <= 64 for x in v):
        raise SettingError(t("{setting}: a list of plugin ids", setting=setting))
    return sorted(set(v))


# auto_backup.DEFAULTS' keys: the setting's name on the page, and what it can be
AUTO_RULES: dict[str, tuple[str, Rule]] = {
    "schedule": (N_("Schedule"), one_of(*auto_backup.SCHEDULES)),
    "time": (N_("Time"), _auto_time),
    "weekday": (N_("Day of the week"), whole(1, 7)),
    "monthday": (N_("Day of the month"), whole(1, 31)),
    "cron": (N_("Cron expression"), _auto_cron),
    "older_days": (N_("Delete backups older than"), whole(0, 36500)),
    "keep": (N_("Keep at most"), whole(0, 10000)),
    "tokens": (N_("Include tokens"), on_off),
    "private": (N_("Private tables"), _auto_private),
}


def _time_zone(at: datetime) -> str:
    """The server's time zone: its name (TZ, in Docker), else how far it is from UTC at that time."""
    return os.environ.get("TZ", "").strip().lstrip(":") or at.strftime("UTC%:z")


@router.get("/auto")
def auto_status(db: Session = Depends(get_db)) -> dict:
    """The automatic backups (app/auto_backup.py, #594): `settings`, the backups there are (`files`, the newest
    first), when the next one is `due` (on the server's clock, in its `time_zone`; null when they're off), and
    the last one's `error`, until one works."""
    due, error = auto_backup.due(db), auto_backup.state(db)["error"]
    local = (due or now()).astimezone()
    return {
        "settings": auto_backup.settings(db),
        "due": local.strftime("%Y-%m-%dT%H:%M:%S") if due else None,
        "time_zone": _time_zone(local),
        "folder": str(backup.backups_dir()),
        "making": auto_backup.making(),
        "error": {"text": t(error["text"], **error["values"]), "at": error["at"]} if error else None,
        "files": [{"name": f.path.name, "at": iso_seconds(f.at), "size": f.size} for f in auto_backup.saved()],
    }


@router.put("/auto")
def auto_save(body: dict, delete: int = 0, db: Session = Depends(get_db)) -> dict:
    """Change some of the settings. A stricter clean-up deletes backups at once, so it's refused (409, with how
    many in `delete`) until asked again with ?delete= at least that many."""
    old = auto_backup.settings(db)
    try:
        changed = {k: rule(t(label), body[k]) for k, (label, rule) in AUTO_RULES.items() if k in body}
    except (SettingError, schedule.CronError) as e:
        raise HTTPException(400, str(e)) from None
    new = {**old, **changed}
    if auto_backup.rules_differ(old, new):
        going = len(auto_backup.to_delete(new))
        if going > delete:
            text = tn("This deletes {n} backup.", "This deletes {n} backups.", going)
            raise HTTPException(409, {"message": text, "delete": going})
    auto_backup.save(db, new)
    for k in changed:
        if old[k] != new[k]:
            name = f"auto_backup.{k}"
            activity.log("setting.changed", name, details={"setting": name, "old": old[k], "new": new[k]})
    return auto_status(db)


@router.get("/auto/cron")
def auto_cron(text: str = "") -> dict:
    """What a cron expression being typed means, for the page to say in words: {"error": why it isn't one, or
    null, and the numbers of its fields}. Not a 400: a half-typed one is no mistake."""
    try:
        return {"error": None, **schedule.read_cron(text[:200])._asdict()}
    except schedule.CronError as e:
        return {"error": str(e)}


def _auto_file(name: str) -> auto_backup.Saved:
    found = auto_backup.find(name)
    if found is None:
        raise HTTPException(404, "This backup isn't there anymore.")
    return found


@router.get("/auto/files/{name}")
def auto_download(name: str) -> FileResponse:
    return FileResponse(_auto_file(name).path, media_type="application/zip", filename=name)


@router.delete("/auto/files/{name}")
def auto_delete(name: str, db: Session = Depends(get_db)) -> dict:
    found = _auto_file(name)
    try:
        found.path.unlink(missing_ok=True)
    except OSError as e:  # e.g. being downloaded, on Windows
        log.warning("Could not delete the backup %s: %s", name, e)
        raise HTTPException(409, "The backup can't be deleted now. Try again in a minute.") from None
    activity.log("backup.deleted", name, details={"size": found.size})
    return auto_status(db)


@router.post("/import")
async def import_(request: Request) -> dict:
    """Replace the database, posters and custom.css with an export, sent as the request's body (the
    file itself, not a form: it goes straight to the data volume). The database before it is kept in
    /data/backups."""
    path = _temp_file(".zip")
    try:
        with open(path, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        result = await run_in_threadpool(backup.import_from, path)
        # written after the import, so it's in the database now in use
        activity.log(
            "backup.imported",
            (result.get("from") or {}).get("created") or "",
            details={"from": result.get("from"), "safety_copy": result.get("safety_copy")},
        )
        return result
    except backup.ImportRefused as e:
        raise HTTPException(400, t(e.text, **e.values)) from None
    except backup.Busy as e:
        raise HTTPException(409, t(e.text, **e.values)) from None
    finally:
        path.unlink(missing_ok=True)
