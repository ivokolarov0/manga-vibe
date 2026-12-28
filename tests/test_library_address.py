"""The picked library is in the address of the library and Continue (#645): the Libraries plugin's libraries.js."""

import shutil
import subprocess
from pathlib import Path

import pytest

LIBRARIES = Path(__file__).parent.parent / "app" / "plugins" / "builtin" / "libraries" / "libraries.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_library_in_the_address():
    script = Path(__file__).with_name("library_address.js")
    r = subprocess.run(["node", str(script), str(LIBRARIES)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
