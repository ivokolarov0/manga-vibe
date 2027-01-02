"""Checks a library folder for changes now and then, where the system doesn't report them (app/scanner/watcher.py):
network shares, Docker Desktop's Windows folders, and more folders than Linux can watch.

Only the folders' own times are read, not every file's: adding, removing or renaming something changes the time
of the folder it's in. A library with loose pages has hundreds of thousands of files, and reading them all every
30 seconds is a lot of work for a NAS. What a folder's time doesn't tell:
- A file still being copied in grows without changing it. So the files of a folder that changed are followed for
  FOLLOW_SECONDS after the last change, also when the copy pauses for a while.
- Some drives (FAT, exFAT, some cloud mounts) never change it. So the names in every folder are compared every
  LIST_SECONDS, and each time once that found something the times didn't tell.
- A file written over in place, where nothing else changes: that's left to the full scan (RESCAN_HOURS).

The files directly in the library folder are always remembered, as each may be a series (#628).
"""

import logging
import os
import stat
import threading
import time
from collections.abc import Callable
from typing import NamedTuple

from app.scanner import walker

log = logging.getLogger("mangavibe.watch")

# the wait after a check is this many times what the check took, so a slow disk isn't read all the time, but at
# most MAX_REST seconds
REST = 10
MAX_REST = 600
FOLLOW_SECONDS = 3600
LIST_SECONDS = 600
# at the first check: a folder or book changed since then may still be being written, so it's followed. A day, as
# the clock of a share may be hours off
RECENT_SECONDS = 24 * 3600
type _Files = dict[str, tuple[int, int]]  # name -> (size, time changed)


class _Listing(NamedTuple):
    inside: list[str]  # the folders in it
    names: int  # a hash of every name in it, to compare
    files: _Files  # the ones asked for


def _every(_name: str) -> bool:
    return True


def _none(_name: str) -> bool:
    return False


def _books(name: str) -> bool:
    return walker.book_format(name) is not None


class FolderPoller(threading.Thread):
    """Calls changed(path) for what changed under `root`: a folder, or a file directly in `root`."""

    def __init__(self, root: str, every: float, changed: Callable[[str], None]) -> None:
        super().__init__(daemon=True, name="folder-check")
        self.root, self.every, self.changed = root, every, changed
        self._stop_asked = threading.Event()
        self._times: dict[str, int] = {}  # folder -> its time
        self._names: dict[str, int] = {}  # folder -> _Listing.names
        self._inside: dict[str, list[str]] = {}  # folder -> the folders in it
        self._files: dict[str, _Files] = {}  # of the followed folders, and always of the library folder
        self._followed: dict[str, float] = {}  # folder whose files may still change -> until when (monotonic)
        self._unreadable: set[str] = set()  # the folders the last check couldn't read
        self._times_tell = True  # False once a folder's names changed, but not its time
        self._list_at = 0.0  # when the names in every folder are compared next (monotonic)

    def stop(self) -> None:
        self._stop_asked.set()

    def run(self) -> None:
        first, away = True, False
        while not self._stop_asked.is_set():
            started, wait = time.monotonic(), self.every
            try:
                self.check(tell=not first)
                if not first:  # the first one lists every folder, the next ones don't
                    wait = max(wait, min((time.monotonic() - started) * REST, MAX_REST))
                first = away = False
            except OSError as e:  # the share is away: what's known stays, the next check compares with it
                if not away:
                    log.warning("Can't check %s for changes now: %s", self.root, e)
                away = True
            except Exception:
                log.exception("Could not check %s for changes", self.root)
            self._stop_asked.wait(wait)

    def check(self, tell: bool = True) -> None:
        """Look at every folder once. tell=False: only remember what's there (the first time). An OSError when the
        library folder itself can't be read: nothing in it is taken as deleted."""
        started = time.monotonic()
        list_all = not self._times_tell or started >= self._list_at
        todo, seen = [self.root], set()
        unreadable: dict[str, OSError] = {}
        while todo:
            if self._stop_asked.is_set():
                return
            path = todo.pop()
            try:
                self._check_folder(path, tell, list_all)
            except OSError as e:
                if path == self.root:
                    raise
                if isinstance(e, (FileNotFoundError, NotADirectoryError)):
                    continue  # deleted: forgotten below
                unreadable[path] = e  # taken as it was
            seen.add(path)
            todo += self._inside.get(path, ())
        os.stat(self.root)  # gone meanwhile: then what wasn't there isn't deleted
        for path in self._times.keys() - seen:
            self._forget(path)
            if tell:
                self.changed(path)
        self._say_unreadable(unreadable)
        if list_all:
            self._list_at = started + LIST_SECONDS

    def _forget(self, path: str) -> None:
        for known in (self._times, self._names, self._inside, self._files, self._followed):
            known.pop(path, None)

    def _say_unreadable(self, now: dict[str, OSError]) -> None:
        """One line in the log for the folders that can't be read since this check."""
        new = [p for p in now if p not in self._unreadable]
        self._unreadable = set(now)
        if new:
            log.warning("Can't check %d folder(s) for changes, e.g. %s: %s", len(new), new[0], now[new[0]])

    def _check_folder(self, path: str, tell: bool, list_all: bool) -> None:
        at = os.stat(path).st_mtime_ns  # before it's listed: a change in between is seen the next time
        top, followed = path == self.root, path in self._followed
        moved = at != self._times.get(path)
        if not (moved or followed or list_all):
            return
        if top or (tell and (moved or followed)):
            want = _every
        else:
            want = _none if tell else _books
        now = self._list(path, want)
        if top and not now.inside and not now.files and (self._inside.get(path) or self._files.get(path)):
            raise OSError("it's empty, as the folder of a share that isn't mounted is")
        renamed = path in self._names and now.names != self._names[path]
        if renamed and not moved and self._times_tell and os.stat(path).st_mtime_ns == at:
            self._times_tell = False
            log.info("The folders' times don't tell what changed in %s: listing every folder each time", self.root)
        if renamed and want is not _every:  # its files, before anything is noted: an error here comes back next time
            want = _every
            now = self._list(path, want)
        before = self._files.get(path, {})
        self._times[path], self._names[path], self._inside[path] = at, now.names, now.inside
        if top:
            self._files[path] = now.files
        if not tell:
            newest = max([at, *(t for _, t in now.files.values())])
            if time.time() - newest / 1e9 < RECENT_SECONDS:
                self._follow(path, now.files if top else self._list(path, _every).files)
            return
        if moved or renamed or (want is _every and now.files != before):  # each of them has listed the files
            self._follow(path, now.files)
            if not top:
                self.changed(path)
                return
            for name in before.keys() | now.files.keys():  # its folders are looked at by themselves
                if before.get(name) != now.files.get(name):
                    self.changed(os.path.join(path, name))
        elif followed and time.monotonic() >= self._followed[path]:
            del self._followed[path]
            if not top:
                del self._files[path]

    def _follow(self, path: str, files: _Files) -> None:
        """Look at its files in every check from now on, for a while."""
        self._files[path] = files
        self._followed[path] = time.monotonic() + FOLLOW_SECONDS

    def _list(self, path: str, want: Callable[[str], bool]) -> _Listing:
        """What's in the folder, without what the scanner skips. Only the files `want` says yes to are looked at."""
        inside: list[str] = []
        names: list[str] = []
        files: _Files = {}
        with os.scandir(path) as entries:
            for e in entries:
                if walker._skip(e.name):
                    continue
                names.append(e.name)
                try:
                    # like the scanner: a linked folder is a series in the library folder, deeper it isn't gone into
                    is_folder = e.is_dir(follow_symlinks=path == self.root)
                except OSError:  # a link to a share that's away, or to itself
                    is_folder = True  # check() says it can't be read, and sees it when it's back
                if is_folder:
                    inside.append(e.path)
                elif want(e.name):
                    try:
                        st = os.stat(e.path)
                    except OSError:
                        continue  # gone since, or a broken link
                    if stat.S_ISREG(st.st_mode):
                        files[e.name] = (st.st_size, st.st_mtime_ns)
        return _Listing(inside, hash(frozenset(names)), files)
