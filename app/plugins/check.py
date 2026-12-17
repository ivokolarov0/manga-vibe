"""Does a plugin import only what plugins may (Plugin API 68)? The SDK's modules and nothing else of the app,
the same rule the built-in plugins keep (tests/contracts/test_sdk.py).

A plugin's own repo runs it with this MangaVibe checked out (on PYTHONPATH, or from its folder):

    python -m app.plugins.check path/to/your-plugin [more folders or files]

It prints each import from outside the SDK and exits with 1 if there is one. Tests (tests/, test_*.py,
conftest.py) are left out: a test may start the whole app. So are imports in an `except ImportError:` block,
a plugin's fallback for a MangaVibe before the SDK had the name:

    try:
        from app.plugins.sdk import scan_folder
    except ImportError:  # MangaVibe before Plugin API 68
        from app.scanner.walker import scan_folder

"""

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the MangaVibe checkout

# What a plugin may import from MangaVibe (docs/PLUGINS.md, The SDK)
SDK = ("app.plugins", "app.plugins.web", "app.plugins.query", "app.plugins.sdk", "app.users")
SKIP = {"tests", ".venv", "venv", "node_modules", "__pycache__", ".git"}


def _is_module(name: str) -> bool:
    p = ROOT.joinpath(*name.split("."))
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


def _fallbacks(tree: ast.AST) -> set[int]:
    """The nodes inside an `except ImportError:` (or ModuleNotFoundError): where a plugin falls back to the old
    place of a name for a MangaVibe before the SDK had it. Those don't count."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            kinds = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
            if any(isinstance(k, ast.Name) and k.id in ("ImportError", "ModuleNotFoundError") for k in kinds):
                found |= {id(n) for stmt in node.body for n in ast.walk(stmt)}
    return found


def app_imports(path: Path) -> Iterator[tuple[str, int]]:
    """Every app.* module the file imports, as (module, line); not the fallbacks in `except ImportError:`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fallbacks = _fallbacks(tree)
    for node in ast.walk(tree):
        if id(node) in fallbacks:
            continue
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            # from app.scanner import archives: the module archives, not app.scanner
            mods = [
                f"{node.module}.{a.name}" if _is_module(f"{node.module}.{a.name}") else node.module for a in node.names
            ]
        elif isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        else:
            continue
        for m in mods:
            if m == "app" or m.startswith("app."):
                yield m, node.lineno


def _files(target: Path) -> Iterator[Path]:
    if target.is_file():
        yield target
        return
    for path in sorted(target.rglob("*.py")):
        rel = path.relative_to(target)
        if SKIP & set(rel.parts[:-1]) or path.name.startswith("test_") or path.name == "conftest.py":
            continue
        yield path


def outside_sdk(target: Path) -> list[str]:
    """Each import from outside the SDK in a plugin's file or folder, as "file:line imports module"."""
    return list(
        dict.fromkeys(
            f"{path}:{line} imports {mod}"
            for path in _files(target)  # a line once
            for mod, line in app_imports(path)
            if mod not in SDK
        )
    )


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    wrong = [w for target in argv for w in outside_sdk(Path(target))]
    for w in wrong:
        print(w)
    if wrong:
        print(
            f"\n{len(wrong)} import(s) from outside the SDK. Import them from app.plugins.sdk (docs/PLUGINS.md, "
            "The SDK); if it doesn't have what you need, ask for it in an issue."
        )
        return 1
    print("Only the SDK is imported.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
