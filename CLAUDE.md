# Notes for AI agents working on MangaVibe

## Python rules

- Python follows `ruff.toml`. Run `.venv/Scripts/python -m ruff format .` and then
  `.venv/Scripts/python -m ruff check .` before you commit; `tests/test_lint.py` and the Lint workflow fail on
  any hit and on a file `ruff format` would change. Running the formatter is fine: it only lays the `.py` text
  out. Put a `# noqa` on the first line of a statement it splits over several lines.
- Fix the code rather than silencing it. A `# noqa: CODE` needs a reason after it (`# noqa: SIM115 - kept open`),
  and don't add rules to `ignore` to get a change through.
- When you change Python (tests too), run pyright too (`pyrightconfig.json`; with the venv first on PATH:
  `PATH="$(pwd)/.venv/Scripts:$PATH" python -m pyright`, and for `desktop/windows.py` or
  `tests/test_windows_desktop.py` also `python -m pyright -p pyrightconfig.windows.json`). The Lint workflow
  fails on any error. Fix the type rather than adding `# type: ignore` or `cast`. In tests, `db.get_one()`
  for a row that must be there, and `tests/conftest.py`'s `found`, `pixel` and `load_file`.
  Plugin hooks stay typed and positional-only (`tests/contracts/test_plugin_hooks.py`).
- Annotate every function (arguments and return type), everywhere but tests: ruff's ANN rules require it.
  A router whose routes are annotated says `route_class=Route` (`app/api/common.py`), or
  FastAPI takes `-> dict` as a response model (`tests/test_routes.py`).
- Don't run `ruff check --fix` with import sorting (`I`) or `RUF022`: they reorder hand-grouped imports and
  `__all__`, such as `app/plugins/sdk.py`'s, whose comments are the SDK's documentation.

## Settings cards and lists

- Settings cards and lists (plugin pages too) must never show a divider under their last row.
- Don't add `border-bottom` to rows and then remove it with `:last-child` or `:last-of-type`. That
  breaks as soon as a hidden row, an Alpine `<template>`, a wrapper or an empty element follows the
  last row, and the line comes back (#126, #245).
- Put dividers *between* rows instead: a `border-top` on each row that has a row before it
  (`.row ~ .row` or `.row + .row`). See `.setting-row` in `app/web/static/css/settings.css`.
- When you add or change a settings row or card, check that the card's bottom edge has no extra line,
  in Firefox too. `tests/test_web_parts.py` fails on the old `:last-child` pattern.
