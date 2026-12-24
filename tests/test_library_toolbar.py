"""The library's one-row toolbar (issue #582): the letter is in the Filter sheet, hidden filters stay out of it,
and the plugins' slots are still there."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import found

ROOT = Path(__file__).parent.parent
APP_JS = ROOT / "app" / "web" / "static" / "js" / "app.js"
VIEW = ROOT / "app" / "plugins" / "builtin" / "library_page" / "templates" / "views" / "library.html"
SHEETS = ROOT / "app" / "web" / "templates" / "sheets" / "library.html"


def derived(schema: dict, tmp_path: Path) -> dict:
    """What app.js's deriveLib() makes of a schema."""
    derive = found(r"^function deriveLib\(.*?^}\n", APP_JS.read_text(encoding="utf-8"), re.S | re.M)[0]
    script = tmp_path / "derive.js"
    code = f"const t = (s) => s;\n{derive}\nconsole.log(JSON.stringify(deriveLib({json.dumps(schema)})));"
    script.write_text(code, encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_hidden_filters_stay_out_of_the_sheet(client, tmp_path):
    """hidden: true is for links and assistants only, whatever the filter's kind."""
    schema = client.get("/api/library/schema").json()
    lib = derived(schema, tmp_path)
    assert lib["hidden"] == [] and lib["letter"]
    for f in schema["filters"]:
        f["hidden"] = True
    lib = derived(schema, tmp_path)
    assert sorted(lib["hidden"]) == ["author", "length", "tags"]
    assert not lib["groups"] and not lib["dates"] and not lib["letter"]
    assert "author" in lib["repeated"]  # a link with one still works


def test_the_letter_is_in_the_filter_sheet():
    text = SHEETS.read_text(encoding="utf-8")
    assert "pickLetter(l)" in text[text.index("filterSheet()") :]


def test_the_page_keeps_the_plugins_slots():
    text = VIEW.read_text(encoding="utf-8")
    for slot in ("library-tools", "library-filters", "select-menu", "library-end"):
        assert text.count(f'slot("{slot}")') == 1, slot
    more = text[text.index("lib-more") : text.index("{% endblock %}")]
    assert 'slot("library-tools")' in more  # in the ⋯ menu, so more plugins never make the row wider
