"""Watches the library folders and rescans a series soon after its files change, so a new series or
chapter shows up within seconds instead of at the next scheduled scan (RESCAN_HOURS, which stays as
a safety net for changes the watcher can't see).

The operating system reports the changes (inotify on Linux, ReadDirectoryChangesW on Windows,
FSEvents on macOS), so nothing is read while the folders are quiet. Copying a series causes many
events: they are gathered per series folder and the folder is scanned once nothing has changed in
it for WATCH_DELAY seconds. Network shares changed from another computer and Docker Desktop
folders on Windows report nothing. Folders on such file systems (NO_EVENTS) are checked every
POLL_SECONDS instead (app/scanner/poller.py), and so is a folder the system can't watch (e.g. Linux's
limit on watched folders). WATCH_FOLDERS=poll checks every folder that way.
"""

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver

from app import config
from app.db import SessionLocal
from app.models import Library
from app.scanner import walker
from app.scanner.poller import FolderPoller

log = logging.getLogger("mangavibe.watch")

POLL_SECONDS = 30
SYNC_SECONDS = 60  # how often the list of library folders is checked (added, removed, remounted)
# what changes files; opening or reading a book (opened, closed_no_write) and chmod (attrib) don't
CHANGES = {"created", "deleted", "modified", "moved", "closed"}
# file systems that don't report changes made elsewhere: network shares (another computer) and
# Docker Desktop's Windows folders (9p, which it may show as fakeowner)
NO_EVENTS = {"9p", "fakeowner", "cifs", "smb3", "nfs", "nfs4", "fuse.sshfs"}
MOUNTINFO = Path("/proc/self/mountinfo")
type _Key = tuple[int, Path]  # (library id, series folder)


def file_system(path: str | os.PathLike[str]) -> str | None:
    """The type of file system a folder is on, e.g. "ext4" or "cifs" (Linux only, else None)."""
    try:
        lines = MOUNTINFO.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    target = os.path.realpath(path)
    best, kind = "", None
    for line in lines:
        left, _, right = line.partition(" - ")
        fields = left.split()
        if len(fields) < 5 or not right:
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])  # \040 is a space
        inside = target == mount or target.startswith(mount.rstrip("/") + "/")
        if inside and len(mount) >= len(best):  # the deepest mount; a later one covers an earlier one
            best, kind = mount, right.split()[0]
    return kind


def series_folder(root: Path, path: str) -> Path | None:
    """The series folder (a folder right inside the library folder) a changed path belongs to,
    or None for the library folder itself and for folders and files the scanner skips. A file right
    inside the library folder is its own: scan_folder() knows whether it's a series (#628)."""
    try:
        parts = Path(path).relative_to(root).parts
    except ValueError:
        return None
    if not parts or any(walker._skip(p) for p in parts):
        return None
    return root / parts[0]


class Pending[K]:
    """Series folders that changed, each with the time of its last change."""

    def __init__(self, delay: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.delay, self.clock = delay, clock
        self._changed: dict[K, float] = {}  # (library id, series folder) -> time of the last change
        self._lock = threading.Lock()

    def touch(self, key: K) -> None:
        with self._lock:
            self._changed[key] = self.clock()

    def ready(self) -> list[K]:
        """The folders without changes for `delay` seconds, taken off the list."""
        now = self.clock()
        with self._lock:
            keys = [k for k, t in self._changed.items() if now - t >= self.delay]
            for k in keys:
                del self._changed[k]
        return keys


class _Handler(FileSystemEventHandler):
    def __init__(self, pending: Pending[_Key], lib_id: int, root: Path) -> None:
        self.pending, self.lib_id, self.root = pending, lib_id, root

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type not in CHANGES:
            return
        for path in (event.src_path, getattr(event, "dest_path", "")):  # a move changes both places
            if path:
                self.touch(str(path))

    def touch(self, path: str) -> None:
        """Something changed at this path: its series is scanned soon."""
        folder = series_folder(self.root, path)
        if folder is not None:
            self.pending.touch((self.lib_id, folder))


class Watcher:
    def __init__(self, mode: str | None = None, delay: float | None = None) -> None:
        self.mode = mode or config.WATCH_FOLDERS
        self.pending = Pending[_Key](config.WATCH_DELAY if delay is None else delay)
        # library id -> (root path, what watches or checks it)
        self.watches: dict[int, tuple[str, BaseObserver | FolderPoller]] = {}

    def sync(self) -> None:
        """Watch every library folder that exists; stop watching removed or unmounted ones. One that's checked now
        and then is kept while it's away: back again, it's compared with what was there before."""
        with SessionLocal() as db:
            roots = {lib.id: lib.root_path for lib in db.query(Library)}
        for lib_id, (root, observer) in list(self.watches.items()):
            away = not isinstance(observer, FolderPoller) and not Path(root).is_dir()
            if roots.get(lib_id) != root or not observer.is_alive() or away:
                self._stop(lib_id)
        for lib_id, root in roots.items():
            if lib_id not in self.watches and Path(root).is_dir():
                self.watches[lib_id] = (root, self._watch(lib_id, root))

    def _watch(self, lib_id: int, root: str) -> BaseObserver | FolderPoller:
        handler = _Handler(self.pending, lib_id, Path(root))
        kind = file_system(root) if self.mode != "poll" else None
        if kind in NO_EVENTS:
            log.info(
                "%s is on a %s file system, which doesn't report changes: checking it every %d seconds or more instead",
                root,
                kind,
                POLL_SECONDS,
            )
        elif self.mode != "poll":
            observer = Observer()
            try:
                observer.schedule(handler, root, recursive=True)
                observer.start()
                log.info("Watching %s for changes", root)
                return observer
            except OSError as e:
                observer.stop()
                log.warning(
                    "Can't watch %s for changes (%s); checking it every %d seconds or more instead",
                    root,
                    e,
                    POLL_SECONDS,
                )
        poller = FolderPoller(root, POLL_SECONDS, handler.touch)
        poller.start()
        if self.mode == "poll":
            log.info("Checking %s for changes every %d seconds or more", root, POLL_SECONDS)
        return poller

    def _stop(self, lib_id: int) -> None:
        root, observer = self.watches.pop(lib_id)
        observer.stop()
        observer.join(timeout=5)
        log.info("Stopped watching %s", root)

    def stop(self) -> None:
        for lib_id in list(self.watches):
            self._stop(lib_id)

    def scan_ready(self) -> None:
        """Scan the folders that have been quiet long enough. One that can't be scanned yet
        (another scan is running) waits for the next round."""
        for lib_id, folder in self.pending.ready():
            try:
                walker.scan_folder(lib_id, folder)
                log.info("Scanned %s after changes", folder)
            except walker.Busy:
                self.pending.touch((lib_id, folder))
            except Exception:
                log.exception("Failed to scan series folder %s", folder)

    def run(self) -> None:
        last_sync = 0.0
        while True:
            if time.monotonic() - last_sync >= SYNC_SECONDS:
                last_sync = time.monotonic()
                try:
                    self.sync()
                except Exception:
                    log.exception("Could not update the watched folders")
            self.scan_ready()
            time.sleep(1)


def start() -> Watcher | None:
    """Start watching in the background (from app.main), unless WATCH_FOLDERS=0."""
    if config.WATCH_FOLDERS == "0":
        return None
    w = Watcher()
    threading.Thread(target=w.run, daemon=True, name="watcher").start()
    return w
