"""Watching the library folders: a changed series is rescanned on its own (app/scanner/watcher.py)."""

import shutil
import time
from pathlib import Path

import pytest

from tests.conftest import TMP, make_zip

ROOT = TMP / "manga"


def library_id():
    from app.db import SessionLocal
    from app.models import Library

    with SessionLocal() as db:
        return db.query(Library).filter_by(root_path=str(ROOT)).one().id


def series(folder: Path):
    """(missing, number of active books) of the series in this folder, or None."""
    from app.db import SessionLocal
    from app.models import Series

    with SessionLocal() as db:
        s = db.query(Series).filter_by(folder_path=str(folder)).one_or_none()
        if s is None:
            return None
        return s.missing_since is not None, sum(1 for b in s.books if b.missing_since is None)


def test_series_folder():
    from app.scanner.watcher import series_folder

    root = Path("/manga")
    assert series_folder(root, str(root / "One Piece" / "v01" / "ch1.cbz")) == root / "One Piece"
    assert series_folder(root, str(root / "One Piece")) == root / "One Piece"
    assert series_folder(root, str(root)) is None
    assert series_folder(root, str(Path("/elsewhere/x.cbz"))) is None
    # what the scanner skips doesn't start a scan: Synology thumbnails, hidden temp files
    assert series_folder(root, str(root / "One Piece" / "@eaDir" / "x.jpg")) is None
    assert series_folder(root, str(root / "One Piece" / ".ch2.cbz.part")) is None


def test_pending_waits_for_quiet():
    from app.scanner.watcher import Pending

    now = [0.0]
    p = Pending(10, clock=lambda: now[0])
    p.touch("a")
    now[0] = 8
    p.touch("a")  # still copying: the wait starts again
    p.touch("b")
    now[0] = 15
    assert p.ready() == []
    now[0] = 18
    assert p.ready() == ["a", "b"]
    assert p.ready() == []  # taken off the list


def test_scan_folder(client):
    from app.scanner import walker

    lib = library_id()
    folder = ROOT / "Watched Series"
    make_zip(folder / "Watched Series ch01.zip")
    assert walker.scan_folder(lib, folder) is True
    assert series(folder) == (False, 1)

    make_zip(folder / "Watched Series ch02.zip")
    assert walker.scan_folder(lib, folder) is False  # not a new series, but the chapter is added
    assert series(folder) == (False, 2)

    shutil.rmtree(folder)
    walker.scan_folder(lib, folder)
    assert series(folder) == (True, 2)  # hidden like a full scan does, not forgotten

    make_zip(folder / "Watched Series ch01.zip")
    walker.scan_folder(lib, folder)
    assert series(folder) == (False, 1)  # back again


def test_scan_folder_waits_for_a_full_scan(client):
    from app.scanner import walker

    assert walker._lock.acquire(blocking=False)
    try:
        with pytest.raises(walker.Busy):
            walker.scan_folder(library_id(), ROOT / "Watched Series")
    finally:
        walker._lock.release()


def test_falls_back_to_checking(client, monkeypatch):
    """A folder the system can't watch (e.g. Linux's limit on watched folders) is checked instead."""
    from watchdog.observers.polling import PollingObserver
    from app.scanner import watcher
    from app.scanner.poller import FolderPoller

    class Full(PollingObserver):  # any observer: its start() fails as a full inotify's would
        def start(self):
            raise OSError(28, "inotify watch limit reached")

    monkeypatch.setattr(watcher, "Observer", Full)
    w = watcher.Watcher(mode="1", delay=0.3)
    w.sync()
    try:
        assert isinstance(w.watches[library_id()][1], FolderPoller)
    finally:
        w.stop()


@pytest.fixture
def checked(tmp_path):
    """A library folder with two series and a file, old enough to be at rest, and a function that checks it and
    returns what changed (list_all: with a look at the names in every folder)."""
    import os
    from app.scanner.poller import FolderPoller

    for name in ("One/v1/1.jpg", "One/v1/2.jpg", "Two/1.cbz", "Single.cbz"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    for p in (tmp_path, *tmp_path.rglob("*")):
        os.utime(p, (1e9, 1e9))
    told: list[str] = []
    poller = FolderPoller(str(tmp_path), 30, told.append)
    poller.check(tell=False)

    def check(list_all=False):
        told.clear()
        if list_all:
            poller._list_at = 0
        poller.check()
        time.sleep(0.05)  # Windows' file times move in steps of 16 ms: the next change gets another one
        return {Path(p).relative_to(tmp_path).as_posix() for p in told}

    return check


def test_check_finds_changes(checked, tmp_path):
    assert checked() == set()
    (tmp_path / "One" / "v1" / "3.jpg").write_bytes(b"x")
    assert checked() == {"One/v1"}
    assert checked() == set()
    (tmp_path / "One" / "v1" / "1.jpg").unlink()
    assert checked() == {"One/v1"}
    (tmp_path / "Three" / "v1").mkdir(parents=True)
    assert {"Three", "Three/v1"} <= checked()
    checked()
    shutil.rmtree(tmp_path / "Two")
    assert checked() == {"Two"}
    (tmp_path / "One" / "@eaDir").mkdir()  # Synology's thumbnails: looked at once, never gone into
    checked()
    (tmp_path / "One" / "@eaDir" / "x.jpg").write_bytes(b"x")
    assert checked() == set()


def test_check_follows_a_file_still_being_copied(checked, tmp_path):
    """It grows without changing its folder: each time it did, the series is scanned again."""
    for folder in ("Two", ""):
        file = tmp_path / folder / "new.cbz"
        file.write_bytes(b"x")
        assert checked() == {folder or "new.cbz"}
        for _ in range(2):  # also after a pause in the copy
            with file.open("ab") as f:
                f.write(b"more")
            assert checked() == {folder or "new.cbz"}
            assert checked() == set()


def test_check_stops_following_after_a_while(checked, tmp_path, monkeypatch):
    from app.scanner import poller

    monkeypatch.setattr(poller, "FOLLOW_SECONDS", 0)
    (tmp_path / "Two" / "2.cbz").write_bytes(b"x")
    assert checked() == {"Two"}
    assert checked() == set()

    def scandir(path):
        raise AssertionError(f"listed {path}")

    monkeypatch.setattr(poller.os, "scandir", scandir)
    assert checked() == set()


@pytest.mark.parametrize("hours_behind", [0, 5])
def test_first_check_follows_a_copy_in_progress(tmp_path, hours_behind):
    """Its folder changed long ago, or the share's clock is behind."""
    import os
    from app.scanner.poller import FolderPoller

    book = tmp_path / "One" / "1.cbz"
    book.parent.mkdir()
    book.write_bytes(b"x")
    at = time.time() - hours_behind * 3600
    os.utime(book, (at, at))
    os.utime(book.parent, (1e9, 1e9))
    told: list[str] = []
    p = FolderPoller(str(tmp_path), 30, told.append)
    p.check(tell=False)
    assert told == []
    with book.open("ab") as f:
        f.write(b"more")
    p.check()
    assert told == [str(book.parent)]


def test_check_where_folders_keep_their_time(checked, tmp_path):
    """FAT and some cloud mounts: found by the names, and from then on in every check."""
    import os

    def add(name):
        (tmp_path / "Two" / name).write_bytes(b"x")
        os.utime(tmp_path / "Two", (1e9, 1e9))

    add("2.cbz")
    assert checked() == set()
    assert checked(list_all=True) == {"Two"}
    add("3.cbz")
    assert checked() == {"Two"}
    (tmp_path / "One" / "v1" / "3.jpg").write_bytes(b"x")
    os.utime(tmp_path / "One" / "v1", (1e9, 1e9))
    assert checked() == {"One/v1"}


def test_check_with_a_folder_that_cannot_be_read(checked, tmp_path, monkeypatch, caplog):
    """The others are still checked, the log says so once, and it's looked at again when it's back."""
    from app.scanner import poller

    real, gone = poller.os.stat, [str(tmp_path / "Two")]

    def stat(path, *a, **kw):
        if str(path) in gone:
            raise PermissionError(13, "no", str(path))
        return real(path, *a, **kw)

    monkeypatch.setattr(poller.os, "stat", stat)
    (tmp_path / "Two" / "2.cbz").write_bytes(b"x")
    (tmp_path / "One" / "v1" / "3.jpg").write_bytes(b"x")
    assert checked() == {"One/v1"}
    assert checked() == set()
    assert sum("Can't check 1 folder" in m for m in caplog.messages) == 1
    gone.clear()
    assert checked() == {"Two"}


def test_check_with_a_link_to_a_share_that_is_away(checked, tmp_path, monkeypatch):
    """A bad link in the library folder: the rest of it is still checked."""
    import contextlib
    import errno
    from app.scanner import poller

    (tmp_path / "Linked").mkdir()
    checked()
    real, linked = poller.os.scandir, str(tmp_path / "Linked")
    real_stat = poller.os.stat

    class Entry:
        def __init__(self, e):
            self.name, self.path, self._e = e.name, e.path, e

        def is_dir(self, **kw):
            if self.path == linked:
                raise OSError(errno.ELOOP, "a link to itself")
            return self._e.is_dir(**kw)

    @contextlib.contextmanager
    def scandir(path):
        with real(path) as entries:
            yield [Entry(e) for e in entries]

    def stat(path, *a, **kw):
        if str(path) == linked:
            raise OSError(errno.ELOOP, "a link to itself")
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(poller.os, "scandir", scandir)
    monkeypatch.setattr(poller.os, "stat", stat)
    (tmp_path / "Three").mkdir()
    assert checked() == {"Three"}  # and Linked isn't taken as deleted
    (tmp_path / "Two" / "2.cbz").write_bytes(b"x")
    assert checked() == {"Two"}


def test_check_of_quiet_folders_reads_no_files(checked, monkeypatch):
    from app.scanner import poller

    checked()

    def scandir(path):
        raise AssertionError(f"listed {path}")

    monkeypatch.setattr(poller.os, "scandir", scandir)
    assert checked() == set()


def test_check_while_the_library_is_away(checked, tmp_path):
    """A share that's gone for a moment: its series aren't taken as deleted."""
    away = tmp_path.with_name(tmp_path.name + "-away")
    tmp_path.rename(away)
    with pytest.raises(OSError):
        checked()
    tmp_path.mkdir()  # the empty folder a share is mounted on
    with pytest.raises(OSError):
        checked()
    tmp_path.rmdir()
    (away / "Two" / "2.cbz").write_bytes(b"x")  # added from another computer meanwhile
    away.rename(tmp_path)
    assert checked() == {"Two"}


def test_a_checked_library_is_kept_while_it_is_away(client, monkeypatch):
    from app.scanner import watcher

    w = watcher.Watcher(mode="poll", delay=0.3)
    w.sync()
    try:
        before = w.watches[library_id()][1]
        monkeypatch.setattr(watcher.Path, "is_dir", lambda self: False)
        w.sync()
        assert w.watches[library_id()][1] is before and before.is_alive()
    finally:
        monkeypatch.undo()
        w.stop()


def test_check_rests_longer_than_it_works(tmp_path, monkeypatch):
    """But not after the first check, which lists everything, nor a failed one; and never for very long."""
    from app.scanner import poller

    p = poller.FolderPoller(str(tmp_path), 0.01, lambda path: None)
    waits: list[float] = []
    steps = iter([None, None, OSError("away"), None])

    def check(tell):
        time.sleep(0.05)
        if len(waits) == 3:
            monkeypatch.setattr(poller, "MAX_REST", 0.2)
        if error := next(steps):
            raise error

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 4:
            p.stop()

    monkeypatch.setattr(p, "check", check)
    monkeypatch.setattr(p._stop_asked, "wait", wait)
    p.run()
    assert waits[0] == waits[2] == 0.01 and waits[1] >= 0.04 * poller.REST and waits[3] == 0.2


MOUNTS = """\
22 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw
40 22 0:50 / /manga rw,relatime - cifs //nas/manga rw,vers=3.1.1
41 22 0:51 / /mnt/my\\040drive rw - 9p D:\\134 rw,aname=drvfs
42 40 8:2 / /manga/local rw - btrfs /dev/sdb1 rw
"""


def test_file_system(monkeypatch, tmp_path):
    from app.scanner import watcher

    (tmp_path / "mountinfo").write_text(MOUNTS)
    monkeypatch.setattr(watcher, "MOUNTINFO", tmp_path / "mountinfo")
    monkeypatch.setattr(watcher.os.path, "realpath", lambda p: p)
    assert watcher.file_system("/manga") == "cifs"
    assert watcher.file_system("/manga/One Piece") == "cifs"
    assert watcher.file_system("/manga/local/x") == "btrfs"  # the deepest mount wins
    assert watcher.file_system("/mangaX") == "ext4"  # not inside /manga
    assert watcher.file_system("/mnt/my drive/Manga") == "9p"
    monkeypatch.setattr(watcher, "MOUNTINFO", tmp_path / "missing")
    assert watcher.file_system("/manga") is None  # not Linux


def test_share_is_checked_not_watched(client, monkeypatch, tmp_path):
    """A network share or Docker Desktop folder on Windows reports no changes: checked instead."""
    import os
    from app.scanner import watcher
    from app.scanner.poller import FolderPoller

    (tmp_path / "mountinfo").write_text(f"40 22 0:50 / {os.path.realpath(ROOT)} rw - 9p D: rw\n")
    monkeypatch.setattr(watcher, "MOUNTINFO", tmp_path / "mountinfo")
    w = watcher.Watcher(mode="1", delay=0.3)
    w.sync()
    try:
        assert isinstance(w.watches[library_id()][1], FolderPoller)
    finally:
        w.stop()


@pytest.mark.parametrize("mode", ["1", "poll"])
def test_new_series_is_found(client, monkeypatch, mode):
    from app.scanner import watcher

    monkeypatch.setattr(watcher, "POLL_SECONDS", 0.2)
    w = watcher.Watcher(mode=mode, delay=0.3)
    w.sync()
    try:
        assert library_id() in w.watches
        time.sleep(0.5)  # the polling observer takes its first look at the folders
        folder = ROOT / f"Copied Series {mode}"
        make_zip(folder / "Copied ch01.zip")
        make_zip(folder / "Copied ch02.zip")
        deadline = time.monotonic() + 10
        while series(folder) != (False, 2) and time.monotonic() < deadline:
            w.scan_ready()
            time.sleep(0.1)
        assert series(folder) == (False, 2)
    finally:
        w.stop()
    assert w.watches == {}
