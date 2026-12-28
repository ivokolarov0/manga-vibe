"""The Fix match dialog's own cover (fixMatch() in dialogs.js): the one the search results are compared with."""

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
