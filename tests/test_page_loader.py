"""The shared page loader (#646): js/loader.js, and the pages on it: Continue reading, the library, a series."""

import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).parent.parent / "app" / "web" / "static" / "js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_late_answers_failed_loads_and_coming_back():
    script = Path(__file__).with_name("page_loader.js")
    r = subprocess.run(["node", str(script), str(JS)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


def test_continue_reading_says_why_it_could_not_load(client):
    page = client.get("/").text
    assert page.index("/static/js/loader.js") < page.index("/static/js/app.js")
    assert "Could not load Continue reading: {error}" in page
    assert '@click="$store.continue.loading || $store.continue.load()"' in page
