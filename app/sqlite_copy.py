"""Copying a SQLite database, for backups (app/backup.py) and updates (app/updater.py)."""

import sqlite3
from contextlib import closing
from pathlib import Path


def copy_db(src: str | Path, dst: str | Path) -> None:
    """SQLite's own backup: a consistent copy even while the app writes. Replaces what dst holds."""
    with closing(sqlite3.connect(src, timeout=30)) as a, closing(sqlite3.connect(dst, timeout=30)) as b:
        a.backup(b)
