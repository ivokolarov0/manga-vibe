"""The Python house rules (ruff.toml) hold everywhere: a new hit fails here, with ruff's own message."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def test_ruff_finds_nothing():
    try:
        import ruff  # noqa: F401 - only to see that it's installed
    except ImportError:
        pytest.fail("ruff isn't installed: pip install -r requirements-dev.txt")
    r = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "concise", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, (
        "ruff check found problems (ruff.toml says how to fix them; `ruff check --fix .` "
        "fixes some by itself):\n" + r.stdout + r.stderr
    )
