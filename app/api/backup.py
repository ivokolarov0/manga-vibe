"""Settings → Backup: export everything into one file, import it again (app/backup.py, issue #262)."""

import os
import tempfile
import time
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app import activity, backup, config
from app.api.common import Route
from app.i18n import t
from app.users import manage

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
    now = time.time()
    for old in _work().glob(READY_PREFIX + "*.zip"):  # ones nobody downloaded
        try:
            if now - old.stat().st_mtime > READY_KEEP_SECONDS:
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
