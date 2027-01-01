"""on_scan_finished, scan_library and rescan_series (Plugin API 79, #486)."""

import threading
import time
from pathlib import Path

import pytest

from app.db import SessionLocal
from app.models import Series
from app.plugins import Context, Plugin, manager
from app.plugins.sdk import ScanBusy, rescan_series, scan_folder, scan_library
from app.scanner import walker


class Listener(Plugin):
    id = "scan-listener-test"
    heard: list[dict] = []

    def on_scan_finished(self, ctx: Context, summary: dict, /) -> None:
        self.heard.append(summary)


@pytest.fixture
def listener(client):
    p = Listener()
    p.heard = []
    manager.plugins[p.id] = p
    manager._found = (None, {})
    yield p
    del manager.plugins[p.id]
    manager._found = (None, {})


def wait_for(listener, kind):
    for _ in range(200):
        manager.wait_idle()
        found = [h for h in listener.heard if h["kind"] == kind]
        if found:
            return found[-1]
        time.sleep(0.05)
    raise AssertionError(f"no {kind} scan heard")


def test_every_kind_of_scan_tells_the_plugins(listener):
    walker.scan_all()  # nothing changed: told all the same
    full = wait_for(listener, "full")
    assert full["library_id"] is None and full["at"] and full["new_books"] == 0 and full["ok"] is True
    assert {"new_series", "changed_books", "missing_series", "missing_books", "errors", "series", "seconds"} <= set(
        full
    )

    with SessionLocal() as db:
        s = db.query(Series).filter(Series.missing_since.is_(None)).order_by(Series.id).first()
        assert s is not None
        sid, lib, folder = s.id, s.library_id, Path(s.folder_path)
    result = rescan_series(sid)
    one = wait_for(listener, "series")
    assert one == {"at": one["at"], "kind": "series", "library_id": lib, "series_id": sid, **result}

    assert scan_folder(lib, folder) is False
    changed = wait_for(listener, "folder")
    assert changed["library_id"] == lib and changed["folder"] == str(folder) and changed["new_series"] is False

    listener.heard.clear()
    scan_library(lib)  # in the background
    assert wait_for(listener, "full")["library_id"] == lib
    for t in [t for t in threading.enumerate() if t.name == "scanner"]:
        t.join(timeout=30)  # its thread is done, metadata queued and all

    with pytest.raises(KeyError):
        scan_library(999999)
    with pytest.raises(KeyError):
        rescan_series(999999)


def test_scanning_while_a_scan_runs_is_refused(client, monkeypatch):
    monkeypatch.setattr(walker, "WAIT_SECONDS", 0.1)
    # a series' or folder's scan holds the lock without `running`: refused all the same, not started and lost
    assert walker._lock.acquire(timeout=10)
    try:
        with pytest.raises(ScanBusy):
            scan_library()
        with SessionLocal() as db:
            sid = db.query(Series.id).order_by(Series.id).first()
        assert sid is not None
        with pytest.raises(ScanBusy):
            rescan_series(sid[0])
    finally:
        walker._lock.release()
