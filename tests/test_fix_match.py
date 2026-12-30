"""The Fix match dialog (fixMatch() in dialogs.js): its own cover, the one the search results are compared with,
how long a copy is, and searching again."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import found

DIALOGS_JS = Path(__file__).parent.parent / "app" / "web" / "static" / "js" / "dialogs.js"
FIRST_PAGE = "/api/series/7/poster/preview?source=first_page"
COVERS = {
    "upload": "/poster",  # the owner's choice
    "page": "/poster",
    "first_page": FIRST_PAGE,
    "provider": FIRST_PAGE,  # the match's, which may be the wrong series
    "plugin:covers": FIRST_PAGE,  # a plugin may have found it with that match
}


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_cover_from_a_wrong_match_is_not_shown_as_the_owners(tmp_path):
    source = DIALOGS_JS.read_text(encoding="utf-8").replace("\r\n", "\n")
    fix_match = found(r"^function fixMatch\(.*?^}\n", source, re.S | re.M)[0]
    script = tmp_path / "cover.js"
    script.write_text(
        f"const scoreCls = null;\n{fix_match}\n"
        "const cover = (poster_source) => {\n"
        "  const d = fixMatch();\n"
        "  d.s = { id: 7, poster: '/poster', poster_source };\n"
        "  return d.ownCover;\n"
        "};\n"
        f"console.log(JSON.stringify({json.dumps(list(COVERS))}.map(cover)));",
        encoding="utf-8",
    )
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert dict(zip(COVERS, json.loads(r.stdout), strict=True)) == COVERS


LENGTHS = [
    ({"volumes": 2, "books": 2, "unnumbered": 0, "pages": 24}, "2 volumes · 24 pages"),
    ({"volumes": 2, "books": 32, "unnumbered": 30, "pages": 900}, "2 volumes · 32 books · 900 pages"),
    ({"volumes": 1, "books": 1, "unnumbered": 0, "pages": 200}, "200 pages"),  # one: not worth a word
    ({"books": 5, "unnumbered": 0, "pages": 90}, "5 books · 90 pages"),  # volumes and chapters mixed
    ({"volumes": 1, "books": 1, "unnumbered": 0, "pages": 0}, "1 book"),  # a text book: never an empty line
    ({"volumes": 42, "chapters": 380}, "42 volumes · 380 chapters"),  # a search result
    ({"volumes": None, "chapters": None, "pages": 24}, "24 pages"),
    ({"volumes": None, "chapters": None, "pages": None}, ""),
]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_how_long_a_copy_or_a_result_is(tmp_path):
    source = (DIALOGS_JS.parent / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    count_text = found(r"^function countText\(.*?^}\n", source, re.S | re.M)[0]
    script = tmp_path / "count.js"
    script.write_text(
        "const tn = (one, many, n) => (n === 1 ? one : many).replace('{n}', n);\n"
        f"{count_text}\nconsole.log(JSON.stringify({json.dumps([x for x, _ in LENGTHS])}.map(countText)));",
        encoding="utf-8",
    )
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [text for _, text in LENGTHS]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_only_the_newest_search_counts():
    script = Path(__file__).with_name("fix_match.js")
    r = subprocess.run(["node", str(script), str(DIALOGS_JS)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
