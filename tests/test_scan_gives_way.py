"""A full scan pauses between two series for a delete or a rescan, instead of refusing it until it has ended."""

import shutil
import threading
import time

import pytest

from app.db import SessionLocal
from app.models import Library, Series
from app.scanner import walker
from tests.conftest import TMP, make_zip

ROOT = TMP / "gives-way"
NAMES = ("Alpha", "Beta", "Gamma", "Delta")


def wait_until(true, what):
    deadline = time.monotonic() + 30
    while not true():
        assert time.monotonic() < deadline, what
        time.sleep(0.01)


def shown():
    """{name: series id} of the folder's series that aren't hidden."""
    with SessionLocal() as db:
        rows = db.query(Series).join(Library, Library.id == Series.library_id)
        rows = rows.filter(Library.root_path == str(ROOT), Series.missing_since.is_(None))
        return {s.folder_name: s.id for s in rows}


@pytest.fixture
def lib(client):
    for name in NAMES:
        make_zip(ROOT / name / f"{name} v01.cbz")
    wait_until(lambda: not walker._lock.locked(), "a scan didn't finish")
    lib_id = client.post("/api/libraries", json={"root_path": str(ROOT)}).json()["id"]
    wait_until(lambda: len(shown()) == 4 and not walker._full_scan.locked() and not walker._lock.locked(), "no scan")
    yield lib_id
    wait_until(lambda: not walker._full_scan.locked() and not walker._lock.locked(), "a scan didn't finish")
    client.delete(f"/api/libraries/{lib_id}")
    shutil.rmtree(ROOT, ignore_errors=True)


@pytest.fixture
def during_scan(lib, monkeypatch):
    """Runs a full scan, and `ask` in another thread while the scan reads its first series. Gives what it
    answered, and whether the scan was still running then."""

    def run(ask):
        real, out, threads = walker.scan_series, [], []

        def asked():
            answer = ask()
            out.append((answer, walker.status["running"]))

        def scan_series(db, library, folder, **kw):
            if not threads:
                threads.append(threading.Thread(target=asked))
                threads[0].start()
                wait_until(lambda: walker._asking, "nobody asked")
            return real(db, library, folder, **kw)

        monkeypatch.setattr(walker, "scan_series", scan_series)
        walker.scan_all(lib)
        threads[0].join(timeout=30)
        return out[0]

    return run


@pytest.mark.parametrize("name", ["Alpha", "Gamma"])  # the one being read, and one the scan comes to later
def test_delete_during_a_scan(client, during_scan, name):
    sid = shown()[name]
    answer, running = during_scan(lambda: client.delete(f"/api/series/{sid}"))
    assert answer.status_code == 200 and running is True
    assert not (ROOT / name).exists()
    assert shown().keys() == set(NAMES) - {name}  # the scan went on, and didn't bring it back or hide another
    assert walker.status["errors"] == 0 and walker.status["done"] == 4
    assert client.get(f"/api/series/{sid}").status_code == 404


def test_rescan_during_a_scan_keeps_the_scans_news(client, lib, during_scan, monkeypatch):
    told = []
    monkeypatch.setattr(walker.plugins, "emit", lambda hook, event: told.append((hook, event)))
    make_zip(ROOT / "Aaa New" / "Aaa New v01.cbz")  # read first
    sid = shown()["Gamma"]
    answer, running = during_scan(lambda: client.post(f"/api/series/{sid}/rescan"))
    assert answer.json() == {"removed": False, "books": 1, "errors": 0} and running is True
    news = [b["series"] for hook, e in told if hook == "on_books_added" for b in e["books"]]
    assert news == [shown()["Aaa New"]]
    assert walker.status["new_series"] == 1


def test_a_path_changed_in_a_pause_stays(during_scan):
    """Optimize may give a series that is one file another name while the scan pauses."""
    sid, new = shown()["Gamma"], ROOT / "Gamma 2"

    def rename():
        with walker.ahead_of_scan(), SessionLocal() as db:
            (ROOT / "Gamma").rename(new)
            s = db.get_one(Series, sid)
            s.folder_path = str(new)
            db.commit()

    during_scan(rename)
    assert shown()["Gamma"] == sid


def test_the_folder_watcher_waits_for_the_whole_scan(lib):
    with walker._full_scan, pytest.raises(walker.Busy):  # paused: _lock is free
        walker.scan_folder(lib, ROOT / "Alpha")
    assert not walker._lock.locked()


def test_an_import_waits_for_the_whole_scan(client):
    with walker._full_scan, pytest.raises(walker.Busy, match="library scan is running"), walker.no_scan(timeout=0.1):
        pass
    with walker._lock, pytest.raises(walker.Busy, match="Another series"), walker.no_scan(timeout=0.1):
        pass
    assert not walker._full_scan.locked()


def test_says_what_it_waited_for(client, lib, monkeypatch):
    monkeypatch.setattr(walker, "WAIT_SECONDS", 0.1)
    sid = shown()["Alpha"]
    with walker._lock:
        r = client.delete(f"/api/series/{sid}")
        assert r.status_code == 409 and "Another series" in r.json()["detail"]
        monkeypatch.setitem(walker.status, "running", True)
        r = client.delete(f"/api/series/{sid}")
        assert r.status_code == 409 and "scan is still reading" in r.json()["detail"]
    assert walker._asking == 0 and (ROOT / "Alpha").is_dir()
