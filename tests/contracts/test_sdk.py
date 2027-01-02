"""The public SDK (Plugin API 22, issue #209): built-in plugins use only what a plugin of anyone's can, so a
replacement can always do what the built-in one does. And data a replacement needs is the job's: saved
searches live in jobs:saved-searches, moved there by a migration.
"""

import re
from pathlib import Path

from sqlalchemy import create_engine, text

from app.db import MIGRATIONS

from app.plugins.check import SDK, app_imports, main

ROOT = Path(__file__).resolve().parents[2]
BUILTIN = ROOT / "app" / "plugins" / "builtin"

# Imports outside the SDK that a built-in plugin still has, with the reason. This list only shrinks.
EXCEPTIONS = {
    ("optimize/core.py", "app.config"): "it rewrites library files: the cached pages it clears (PAGES_DIR)",
    ("optimize/core.py", "app.scanner.archives"): "it rewrites library files: reads and repacks archives",
    ("optimize/core.py", "app.scanner.walker"): "it rewrites library files: waits for the scanner's lock",
    ("zip_folders/swap.py", "app.config"): "it replaces library files: the cached pages it clears (PAGES_DIR)",
    ("zip_folders/swap.py", "app.scanner.archives"): "it replaces library files: compares the pages",
    ("zip_folders/swap.py", "app.scanner.deleting"): "it replaces library files: removes a book a scan made in between",
    ("zip_folders/swap.py", "app.scanner.walker"): "it replaces library files: pauses the scanner",
    ("libraries/__init__.py", "app.config"): "CLEAR_LIBRARY_PASSWORD, the env setting to unlock a library",
    ("libraries/core.py", "app.db"): "its command line (clear-password) opens the database itself",
}


def test_built_in_plugins_import_only_the_sdk():
    found, wrong = set(), []
    for path in sorted(BUILTIN.rglob("*.py")):
        rel = path.relative_to(BUILTIN).as_posix()
        own = "app.plugins.builtin." + rel.split("/")[0].removesuffix(".py")
        for mod, line in app_imports(path):
            if mod in SDK or mod == own or mod.startswith(own + "."):
                continue
            if (rel, mod) in EXCEPTIONS:
                found.add((rel, mod))
                continue
            wrong.append(f"{rel}:{line} imports {mod}")
    assert not wrong, "Built-in plugins import from outside the SDK:\n" + "\n".join(wrong)
    # an exception no longer needed comes off the list
    assert found == set(EXCEPTIONS), f"Not needed any more: {set(EXCEPTIONS) - found}"


def test_sdk_names_exist():
    from app.plugins import sdk

    assert all(hasattr(sdk, n) for n in sdk.__all__)


def test_a_plugins_repo_can_check_its_imports(tmp_path, capsys):
    """python -m app.plugins.check <folder>: what a plugin's own repo runs (Plugin API 68)."""
    (tmp_path / "good.py").write_text(
        "from app.plugins import Plugin\nfrom app.plugins.sdk import Series\nfrom app import users\n"
        "try:\n    from app.plugins.sdk import scan_folder\n"
        "except ImportError:  # an older MangaVibe\n    from app.scanner.walker import scan_folder\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_it.py").write_text("from app.main import app\n", encoding="utf-8")
    assert main([str(tmp_path)]) == 0  # tests may start the whole app
    (tmp_path / "bad.py").write_text(
        "import json\nfrom app.models import Series\nfrom app.scanner import walker\n", encoding="utf-8"
    )
    capsys.readouterr()
    assert main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "bad.py:2 imports app.models" in out and "bad.py:3 imports app.scanner.walker" in out
    assert "good.py" not in out and "test_it.py" not in out


def test_the_sdk_has_what_the_plugins_reached_inside_for():
    """Plugin API 68: what external plugins imported from inside the app, now in the SDK."""
    import inspect

    from app.plugins import sdk
    from app.scanner import deleting

    assert sdk.read_only_mount is deleting.read_only_mount is deleting._read_only_mount  # the old name still works
    assert sdk.clean_query("Berserk (1989)")[0] == "Berserk"
    assert "reading" in sdk.READING_STATUSES and "theme" in sdk.PERSONAL_SETTINGS <= set(sdk.DEFAULT_SETTINGS)
    assert isinstance(sdk.app_version(), str) and sdk.app_version()
    assert inspect.iscoroutinefunction(type(sdk.asgi_app()).__call__)


def _page_globals():
    """The top-level functions and variables of the app's own scripts (common.js, app.js, reader.js)."""
    names = set()
    for f in (ROOT / "app" / "web" / "static" / "js").glob("*.js"):
        # const Reader = (() => { ... })(); keeps its insides to itself, unindented
        t = re.sub(r"(?ms)^(const \w+ = \(\(\) => \{).*?^\}\)\(\);", r"\1", f.read_text(encoding="utf-8"))
        names |= set(re.findall(r"^(?:async\s+)?function\*?\s+([A-Za-z_$][\w$]*)", t, re.M))
        names |= set(re.findall(r"^(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)", t, re.M))
    return names - {"MangaVibe"}


def _code_only(js):
    """The script without comments and strings, so a word in a URL or a message doesn't count. The code in
    a template literal's ${...} stays (it can hold templates of its own). Not a full parser: a regex
    literal with a quote in it would confuse it."""
    out, i, n = [], 0, len(js)
    braces = []  # per open ${: how many { are open inside it
    while i < n:
        c, two = js[i], js[i : i + 2]
        if two == "/*":
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        elif two == "//":
            j = js.find("\n", i)
            i = n if j < 0 else j
        elif c in "\"'":
            j = i + 1
            while j < n and js[j] not in (c, "\n"):
                j += 2 if js[j] == "\\" else 1
            out.append('""')
            i = j + 1
        elif c == "`" or (c == "}" and braces and braces[-1] == 0):
            if c == "}":
                braces.pop()  # the end of a ${...}: the template's text goes on
            j = i + 1
            while j < n and js[j] != "`" and js[j : j + 2] != "${":
                j += 2 if js[j] == "\\" else 1
            out.append('""')
            if js[j : j + 2] == "${":
                braces.append(0)
                i = j + 2
            else:
                i = j + 1
        else:
            if braces and c == "{":
                braces[-1] += 1
            elif braces and c == "}":
                braces[-1] -= 1
            out.append(c)
            i += 1
    return "".join(out)


def test_built_in_scripts_use_only_window_mangavibe():
    names, wrong = _page_globals(), []
    assert {"api", "toast"} <= names  # the check sees the app's globals
    for path in sorted(BUILTIN.rglob("*.js")):
        code = _code_only(path.read_text(encoding="utf-8"))
        for n in names:
            # a use, not a property (x.n), an object key (n: ...) or a method of its own (n() {)
            for _ in re.finditer(r"(?<![\w$.])" + re.escape(n) + r"(?![\w$])(?!\s*:)(?!\s*\([^()]*\)\s*\{)", code):
                wrong.append(f"{path.relative_to(BUILTIN).as_posix()}: {n}")
                break
    assert not wrong, "Built-in scripts use app.js globals instead of window.MangaVibe:\n" + "\n".join(wrong)


def test_saved_searches_move_to_the_job():
    """Migration 18 keeps every person's list: the owner's and each account's."""
    engine = create_engine("sqlite://")
    lists = {
        "saved_searches": [{"id": 1, "name": "Isekai", "query": "genre=Isekai"}],
        "user:2:saved_searches": [{"id": 1, "name": "Mine", "query": "sort=year"}],
        "user:3:saved_searches": [],
    }
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE setting (key VARCHAR PRIMARY KEY, value JSON)"))
        for k, v in {**lists, "user:2:reader": "x", "other": 1}.items():
            conn.execute(text("INSERT INTO setting VALUES (:k, json(:v))"), {"k": k, "v": repr(v).replace("'", '"')})
        MIGRATIONS[17](conn)
        rows = dict(conn.execute(text("SELECT key, value FROM setting")).fetchall())
    assert set(rows) == {
        "jobs:saved-searches",
        "user:2:jobs:saved-searches",
        "user:3:jobs:saved-searches",
        "user:2:reader",
        "other",
    }
    assert '"Isekai"' in rows["jobs:saved-searches"] and '"Mine"' in rows["user:2:jobs:saved-searches"]


def test_saved_searches_is_a_shared_job():
    """The plugin that does it has a repo of its own (manga-vibe-ext-saved-searches), with the tests of its data."""
    from app.contracts import JOBS

    assert JOBS["saved-searches"].exclusive is False
