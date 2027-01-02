"""The page is put together from Jinja templates (app/web/templates, issue #213): includes, macros,
slot() and safe mode."""

import re

import pytest
from jinja2 import TemplateNotFound, UndefinedError

from app.plugins import web

SLOT_CALL = re.compile(r"""slot\(["']([a-z0-9-]+)["']\)""")


SCRIPTS = web.TEMPLATES_DIR.parent / "static" / "js"


def templates():
    return sorted(web.TEMPLATES_DIR.rglob("*.html"))


def script(name):
    return (SCRIPTS / name).read_text(encoding="utf-8")


def test_the_page_has_every_script(client):
    """One script per page since #646: each is in the page once, and plugins.js is the last of them, as window.MangaVibe
    names functions of the others while it loads. The plugins' own scripts come after it, Alpine at the end."""
    page = client.get("/").text
    order = re.findall(r'<script (?:defer )?src="([^"]+)"', page)
    ours = [s.removeprefix("/static/js/") for s in order if re.fullmatch(r"/static/js/[\w-]+\.js", s)]
    assert sorted(ours) == sorted(f.name for f in SCRIPTS.glob("*.js"))
    assert ours[0] == "common.js" and ours[-1] == "plugins.js"
    first_plugin = next(i for i, s in enumerate(order) if s.startswith("/plugins/"))
    assert order.index("/static/js/plugins.js") < first_plugin and order[-1].endswith("/alpine.min.js")


def test_no_divider_removed_from_the_last_row():
    """Dividers go between rows (a border-top on each later row), never as a border-bottom taken off
    the last row with :last-child: that line came back whenever something followed the last row
    (#126, #245)."""
    last_row_reset = re.compile(r":last-(?:child|of-type)[^{};]*\{[^}]*border-bottom")
    for path in (web.TEMPLATES_DIR.parent / "static" / "css").rglob("*.css"):  # the UI kit's (css/kit/) too
        assert not last_row_reset.search(path.read_text(encoding="utf-8")), path.name


def test_page_is_put_together(client):
    page = client.get("/").text
    assert page.startswith("<!doctype html>")  # nothing before it, not even the templates' notes
    assert "{{" not in page and "{%" not in page and "<!-- part:" not in page
    assert page.count('class="meta-progress"') == 3  # Settings → Metadata (also at Search again) and Needs attention
    row = (
        '<div x-field class="setting-row" :class="{ sub: r.sub, \'bookshelf-row\': r.bookshelf }"'
        ' x-show="!r.show || r.show(st)"'
    )
    assert page.count(row) == 4  # Display and its Series cards, Reader, app
    for view in (
        "libraryPage()",
        "seriesPage()",
        "settingsView()",
        "attentionView()",
        "fixMatch()",
        "editSeries()",
        "folderPicker()",
        "filterSheet()",
    ):
        assert f'x-data="{view}"' in page, view
    assert page.rstrip().endswith("</html>")


def test_needs_attention_is_one_page_with_tabs(client):
    """Issue #435: one Needs attention entry in Settings, its lists as tabs of one page; the old per-list
    entries are gone and their addresses go to the tabs."""
    page = client.get("/").text
    assert 'class="tabs scroll att-tabs" x-tabs' in page and ':data-tab-panel="kind"' in page
    assert 'x-for="[k, label, , alert] in lists"' in page and '@click="pick(k)"' in page
    assert "settings-att" not in page and "'#/settings/att-'" not in page  # no row per list any more
    js = script("app.js")
    assert 'parts[1]?.startsWith("att-")' in js and "#/settings/attention" in js  # old addresses redirect
    assert '["attention", t("Needs attention"), "alert", "", false, settingsCategory("library")]' in script(
        "settings.js"
    )


def test_needs_attention_can_delete_a_series(client):
    """Every built-in list has Delete series, and it asks before it deletes. Not Duplicates: there each file can be
    deleted instead (#694)."""
    page = client.get("/").text
    # files.html (Errors and Not supported), matches, same, gaps
    for row, lists in (("g", 2), ("x", 2), ("m", 1), ("d", 0)):
        assert page.count(f'@click="deleteSeries({row})"') == lists, row
    assert page.count('@click="deleteFile(d, f)"') == 1
    js = script("attention.js")
    body = js[js.index("async deleteSeries(") :]
    assert -1 < body.index("await kit.confirm(") < body.index('method: "DELETE"')


def test_the_series_page_can_delete_a_book(client):
    """Its own button in each view, for admins, and Delete… for the ticked files (#694)."""
    page = client.get("/").text
    # the grid, the list, all pages, the volume dialog, the Files tab
    buttons = re.findall(r'<button[^>]*@click="deleteBooks\(\[b\]\)"', page)
    assert len(buttons) == 5 and all('x-show="$store.app.admin"' in b for b in buttons)
    assert page.count('@click="deletePicked()"') == 1


def test_every_template_is_used():
    """Each template is included, imported or is the page: a file nobody uses is markup that's lost."""
    used = {"page.html"}
    built_in = web.TEMPLATES_DIR.parent.parent / "plugins" / "builtin"
    for path in [*templates(), *built_in.rglob("templates/**/*.html")]:
        used |= set(
            re.findall(
                r"""\{%-?\s*(?:include|import|from|extends)\s+["']([^"']+)["']""", path.read_text(encoding="utf-8")
            )
        )
    # and the ones the page's code draws by name (e.g. the plain Needs attention list)
    used |= set(
        re.findall(
            r'"((?:settings|ui|shell|views|sheets|dialogs)/[a-z-]+\.html)"',
            (web.TEMPLATES_DIR.parent.parent / "plugins" / "web.py").read_text(encoding="utf-8"),
        )
    )
    names = {p.relative_to(web.TEMPLATES_DIR).as_posix() for p in templates()}
    assert names <= used, names - used  # (used also names plugins' view templates, which live in the plugins)


def test_unknown_slot_name_fails(monkeypatch, tmp_path):
    (tmp_path / "t.html").write_text('<div>{{ slot("no-such-slot") }}</div>', encoding="utf-8")
    monkeypatch.setattr(web.templates, "loader", web.FileSystemLoader(tmp_path))
    with pytest.raises(ValueError, match="No slot 'no-such-slot'"):
        web.render_index(template="t.html")


def test_account_specific_settings_have_the_icon(client):
    """A setting each account has its own of says so with an icon and its tooltip, which a tap shows too,
    not with "Just for you" in its hint (#580); without accounts there's no icon."""
    page = client.get("/").text
    mark = (
        r'<template x-if="\$store\.app\.accounts && \(%s\)">'
        r'<button type="button" class="account-mark"\s+x-tooltip\.tap='
    )
    # setting_rows(): Display and its Series cards, Reader, app
    assert len(re.findall(mark % r"r\.personal", page)) == 4
    # the menu's entries and first page, Home's rows, and the Reader page's title for all its rows
    assert len(re.findall(mark % "true", page)) == 4
    assert "just for you" not in "".join([page, *(script(f.name) for f in SCRIPTS.glob("*.js"))]).lower()


def test_the_rows_marked_personal_are_the_servers():
    """`personal: true` in SETTING_ROWS (settings-parts.js) is what PERSONAL_SETTINGS saves per account (#580): a row
    without it looks shared, and only admins see it on Display. The Reader page is all personal."""
    from app.api.system import PERSONAL_SETTINGS

    js = script("settings-parts.js")
    rows = js[js.index("const SETTING_ROWS = {") : js.index("const PERSONAL_PAGES")]
    marked, reader = rows.split("\n  reader: [")
    reader, app = reader.split("\n  app: [")
    found = 0
    for row in re.split(r"\{ key: ", marked + app)[1:]:
        key = row[1 : row.index('"', 1)]
        found += 1
        # Bookshelf is a panel of the shelf_* settings, look_file the buttons for the look's four (#604)
        assert ("personal: true" in row) == (key in PERSONAL_SETTINGS or key in ("bookshelf", "look_file")), key
    keys = re.findall(r'\{ key: "(\w+)"', reader)
    assert set(keys) <= PERSONAL_SETTINGS
    assert found >= 14 and len(keys) >= 15


def test_misspelt_name_or_missing_template_fails(monkeypatch, tmp_path):
    (tmp_path / "a.html").write_text("{{ nope }}", encoding="utf-8")
    (tmp_path / "b.html").write_text('{% include "missing.html" %}', encoding="utf-8")
    monkeypatch.setattr(web.templates, "loader", web.FileSystemLoader(tmp_path))
    with pytest.raises(UndefinedError):
        web.render_index(template="a.html")
    with pytest.raises(TemplateNotFound):
        web.render_index(template="b.html")


def test_template_text_is_escaped_and_plugin_markup_is_not(monkeypatch, tmp_path):
    from types import SimpleNamespace

    (tmp_path / "t.html").write_text('{{ "<b>" }}|{{ slot("sheets") }}', encoding="utf-8")
    monkeypatch.setattr(web.templates, "loader", web.FileSystemLoader(tmp_path))
    plugin = SimpleNamespace(id="x", html={"sheets": "<i>hi</i>"}, js="")
    monkeypatch.setattr(web, "page_plugins", lambda safe=False: [plugin])
    out = web.render_index(template="t.html")
    assert out.startswith("&lt;b&gt;|") and "<i>hi</i>" in out
