"""The Python house rules (ruff.toml) hold everywhere: a new hit fails here, with ruff's own message."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def _ruff(*args):
    try:
        import ruff  # noqa: F401 - only to see that it's installed
    except ImportError:
        pytest.fail("ruff isn't installed: pip install -r requirements-dev.txt")
    return subprocess.run(
        [sys.executable, "-m", "ruff", *args, "--no-cache", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ruff_finds_nothing():
    r = _ruff("check", "--output-format", "concise")
    assert r.returncode == 0, (
        "ruff check found problems (ruff.toml says how to fix them; `ruff check --fix .` "
        "fixes some by itself):\n" + r.stdout + r.stderr
    )


def test_ruff_format_changes_nothing():
    r = _ruff("format", "--check")
    assert r.returncode == 0, (
        "ruff format would lay these files out differently; run `ruff format .` to fix them:\n" + r.stdout + r.stderr
    )
