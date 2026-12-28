"""The one signal for "this changed" (#646): js/changes.js, MangaVibe.changed() and the flags from before it."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
JS = ROOT / "app" / "web" / "static" / "js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_who_loads_again():
    script = Path(__file__).with_name("data_changed.js")
    r = subprocess.run(["node", str(script), str(JS)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


def test_the_old_flags_still_work_for_plugins():
    """The Remote control plugin does app.libraryDirty++ and app.progressDirty++."""
    app = (JS / "app.js").read_text(encoding="utf-8")
    assert 'set libraryDirty(_) { dataChanged("series"); }' in app
    assert 'set progressDirty(_) { dataChanged("progress"); }' in app


def test_nobody_sets_a_pages_flag():
    """Who changes something says what (dataChanged, MangaVibe.changed), not which page should reload."""
    builtin = ROOT / "app" / "plugins" / "builtin"
    for f in [*JS.glob("*.js"), *builtin.rglob("*.js"), *builtin.rglob("*.html")]:
        code = f.read_text(encoding="utf-8")
        assert not re.search(r'store(\.app|\("app"\))\.(library|progress|lists)Dirty', code), f
        assert 'store("series").loadedFor' not in code, f


def test_the_script_comes_before_the_app(client):
    page = client.get("/").text
    assert page.index("/static/js/changes.js") < page.index("/static/js/app.js")
