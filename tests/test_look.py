"""The look: Settings → Display → Look, Accent colour, Corners and Font (issue #604): app/api/look.py,
templates/shell/look.js and css/tokens.css."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.api.look import FILE_KIND, KEYS
from app.api.setting_rules import RULES
from app.api.system import DEFAULT_SETTINGS, PERSONAL_SETTINGS
from app.db import SessionLocal
from app.models import Setting
from app.plugins import web
from tests.conftest import found
from tests.test_accounts import A, accounts_on  # noqa: F401 - a fixture

LOOK_JS = web.TEMPLATES_DIR / "shell" / "look.js"
STATIC = web.TEMPLATES_DIR.parent / "static"
MINE = {"look": "black", "accent_color": "#4f8cff", "corners": "square", "ui_font": "readable"}
USUAL = {k: DEFAULT_SETTINGS[k] for k in KEYS}

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def forget():
    with SessionLocal() as db:
        for key in (*KEYS, "theme"):
            db.query(Setting).filter(Setting.key.like(f"%{key}")).delete(synchronize_session=False)
        db.commit()


@pytest.fixture(autouse=True)
def as_new(client):
    forget()
    yield
    forget()


def look_of(client):
    s = client.get("/api/settings").json()
    return {k: s[k] for k in KEYS}


def painted(page):
    """What the page's first paint gets: the settings in its <head>."""
    head = page[: page.index("</head>")]
    assert head.index("MVLook.apply(") < head.index('rel="stylesheet"')
    return json.loads(found(r"MVLook\.apply\((\{.*?\})\);", head)[1])


def test_the_page_has_the_look_before_it_is_drawn(client):
    assert painted(client.get("/").text) == {"theme": "dark", **USUAL}
    assert client.put("/api/settings", json={**MINE, "theme": "light"}).status_code == 200
    page = client.get("/").text
    assert painted(page) == {"theme": "light", **MINE}
    assert "MVLook.safe = false;" in page


def test_safe_mode_leaves_the_look_out(client):
    client.put("/api/settings", json={**MINE, "theme": "light"})
    page = client.get("/?safe=1").text
    assert painted(page) == {"theme": "light"} and "MVLook.safe = true;" in page
    assert painted(client.get("/").text) == {"theme": "light", **MINE}  # still saved


@pytest.mark.parametrize(
    "bad", ["red", "#fff", "#12345g", "#ff7a45;", "#ff7a45\n", "</script>", "url(x)", "var(--bg)", "#ff7a4500"]
)
def test_an_accent_is_a_colour_and_nothing_else(client, bad):
    r = client.put("/api/settings", json={"accent_color": bad})
    assert r.status_code == 400 and r.json()["detail"].startswith("accent_color:")
    assert look_of(client) == USUAL


def test_saved_as_a_file_and_read_again(client):
    client.put("/api/settings", json={**MINE, "accent_color": "#4F8CFF"})
    r = client.get("/api/look/file")
    assert 'filename="mangavibe-look.json"' in r.headers["content-disposition"]
    saved = r.json()
    assert saved == {"kind": FILE_KIND, **MINE}
    r = client.delete("/api/look")
    assert r.status_code == 200 and look_of(client) == USUAL
    # what else is in a file is left out, a setting of the app too
    r = client.put("/api/look", json={**saved, "css": "body { display: none }", "theme": "light", "auto_match": False})
    assert r.status_code == 200 and look_of(client) == MINE
    after = client.get("/api/settings").json()
    assert after["theme"] == "dark" and after["auto_match"] is True and "css" not in after


@pytest.mark.parametrize(
    "file",
    [
        {},
        MINE,  # doesn't say it's a look
        {"kind": FILE_KIND, "look": "black"},  # half of one
        {"kind": FILE_KIND, **MINE, "accent_color": "red; background: url(//example.com)"},
        {"kind": FILE_KIND, **MINE, "ui_font": "Comic Sans"},
        {"kind": FILE_KIND, **MINE, "corners": {"a": 1}},
    ],
)
def test_a_file_that_is_no_look_changes_nothing(client, file):
    assert client.put("/api/look", json=file).status_code == 400
    assert look_of(client) == USUAL


def test_each_account_has_its_own_and_starts_with_the_servers(client, accounts_on):
    other = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret123"})
    client.post(f"{A}/accounts", json={"name": "Mia", "password": "secret456", "admin": False})
    server = {**USUAL, "look": "paper", "corners": "round"}
    assert client.put("/api/settings", json=server).status_code == 200

    assert painted(other.get("/").text) == {"theme": "dark", **server}  # the login page
    assert other.get("/api/look/file").status_code == 401
    assert other.delete("/api/look").status_code == 401

    other.post(f"{A}/login", json={"name": "Mia", "password": "secret456"})
    assert look_of(other) == server
    assert other.put("/api/look", json={"kind": FILE_KIND, **MINE}).status_code == 200
    assert look_of(other) == MINE and painted(other.get("/").text) == {"theme": "dark", **MINE}
    assert look_of(client) == server
    # the default is the server's look for her, MangaVibe's for the owner
    assert other.delete("/api/look").status_code == 200
    assert look_of(other) == server
    assert client.delete("/api/look").status_code == 200
    assert look_of(client) == look_of(other) == USUAL


def test_they_are_personal_settings_with_rules():
    assert set(KEYS) <= PERSONAL_SETTINGS and set(KEYS) <= set(RULES)


def tokens():
    return (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")


def block(css, selector):
    start = css.index(selector + " {")
    return css[start : css.index("}", start)]


def test_every_choice_has_its_styles_and_fonts_are_local():
    css, js = tokens(), (STATIC / "js" / "settings-parts.js").read_text(encoding="utf-8")
    for look in ("black", "paper", "contrast"):
        assert f'["{look}", t(' in js
        for theme in ("dark", "light"):
            assert "--surface2:" in block(css, f'&[data-look="{look}"][data-theme="{theme}"]')
    for attr in ('[data-corners="square"]', '[data-corners="round"]', '[data-font="system"]', '[data-font="readable"]'):
        assert attr in css
    fonts = (STATIC / "css" / "fonts.css").read_text(encoding="utf-8")
    urls = re.findall(r'url\("([^"]+)"\)', fonts)
    assert urls and all((STATIC / "css" / u).resolve().is_file() for u in urls)
    assert "Atkinson Hyperlegible Next" in fonts and (STATIC / "fonts" / "OFL-atkinson-hyperlegible-next.txt").is_file()


def test_corners_follow_the_setting():
    """A radius of 6 px or more is a token or multiplied by --round, so Square and Round reach it (the books on the
    shelf are things of their own, and so is the phone drawn in Settings → Accounts, .login-screen)."""
    drawn = {("accounts.css", "26px")}
    for path in [*(STATIC / "css").rglob("*.css"), *(web.TEMPLATES_DIR.parents[1] / "plugins").rglob("*.css")]:
        if path.name in ("tokens.css", "bookcase.css"):
            continue
        for value in re.findall(r"border-radius: ([^;]+);", path.read_text(encoding="utf-8")):
            sizes = [int(n) for n in re.findall(r"(?<![\w-])(\d+)px", value)]
            if "--round" not in value and "var(--radius" not in value and (path.name, value) not in drawn:
                assert max(sizes, default=0) < 6, f"{path.name}: border-radius: {value}"


HARNESS = """
const el = { dataset: { theme: "dark" }, props: {}, attrs: {},
  style: { setProperty(k, v) { el.props[k] = v; }, removeProperty(k) { delete el.props[k]; } },
  toggleAttribute(k, on) { if (on) el.attrs[k] = ""; else delete el.attrs[k]; } };
global.window = { matchMedia: () => ({ matches: true }) };
global.document = { documentElement: el };
const code = require("fs").readFileSync(process.argv[2], "utf8");
require("vm").runInThisContext(code.replace("window.MVLook", "globalThis.MVLook"));
const out = { ground: MVLook.GROUND, weak: [], states: [] };
const step = [0, 51, 102, 153, 204, 255].map((v) => v.toString(16).padStart(2, "0"));
for (const look of Object.keys(MVLook.GROUND)) for (const theme of ["dark", "light"]) {
  const enough = look === "contrast" ? 7 : 4.5;
  for (const r of step) for (const g of step) for (const b of step) {
    const a = MVLook.accent("#" + r + g + b, look, theme);
    if (MVLook.contrast(a.accent, MVLook.GROUND[look][theme]) < enough || MVLook.contrast(a.accent, a.text) < 4.5) {
      out.weak.push([look, theme, r + g + b, a]);
    }
  }
}
out.kept = MVLook.accent("#4f8cff", "black", "dark");
const state = (s) => { const theme = MVLook.apply(s); out.states.push(JSON.parse(JSON.stringify({ theme, ...el }))); };
state({ theme: "dark", look: "black", accent_color: "#4f8cff", corners: "square", ui_font: "readable" });
state({ theme: "auto", look: "default", accent_color: "default", corners: "soft", ui_font: "default" });
state({ theme: "dark", accent_color: "red;}" });
MVLook.safe = true;
state({ theme: "light", look: "black", accent_color: "#4f8cff", corners: "square", ui_font: "readable" });
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def ran(tmp_path_factory):
    harness = tmp_path_factory.mktemp("look") / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    r = subprocess.run(["node", str(harness), str(LOOK_JS)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@needs_node
def test_any_accent_is_readable_in_every_look(ran):
    assert ran["weak"] == []
    assert ran["kept"] == {"accent": "#4f8cff", "text": "#000000"}  # one that's readable stays as picked


@needs_node
def test_the_script_knows_the_looks_grounds(ran):
    """look.js can't read tokens.css (it runs before it's there), so it has the --surface2 of each look."""
    css = tokens()
    for look, themes in ran["ground"].items():
        for theme, color in themes.items():
            if look == "default":
                rules = block(css, ":root" if theme == "dark" else '&[data-theme="light"]')
            else:
                rules = block(css, f'&[data-look="{look}"][data-theme="{theme}"]')
            assert found(r"--surface2: (#[0-9a-f]{6});", rules)[1] == color, (look, theme)


@needs_node
def test_what_the_script_puts_on_the_page(ran):
    mine, usual, odd, safe = ran["states"]
    assert mine["dataset"] == {"theme": "dark", "look": "black", "corners": "square", "font": "readable"}
    assert mine["attrs"] == {"data-accent": ""} and mine["props"]["--look-accent-dark"] == "#4f8cff"
    assert set(mine["props"]) == {f"--look-accent-{t}{x}" for t in ("dark", "light") for x in ("", "-text")}
    for state, theme in (
        (usual, "light"),
        (odd, "dark"),
        (safe, "light"),
    ):  # nothing left over; auto follows the device
        assert (state["dataset"], state["attrs"], state["props"]) == ({"theme": theme}, {}, {})


def test_a_looks_own_accent_has_one_for_the_dark_reader():
    """The reader is dark in the light theme too (reader.css): a look with an accent of its own gives both."""
    css = tokens()
    for look in ("paper", "contrast"):
        start = css.index(f'&[data-look="{look}"] {{\n      --look-accent-dark:')
        own = css[start : css.index("}", start)]
        for name in ("dark", "dark-text", "light", "light-text"):
            assert found(rf"--look-accent-{name}: #[0-9a-f]{{6}};", own)
    reader = (STATIC / "css" / "reader.css").read_text(encoding="utf-8")
    assert "--accent: var(--look-accent-dark);" in block(reader, ':root[data-theme="light"][data-accent-shown] #reader')


SAVING = """
const src = require("fs").readFileSync(process.argv[2], "utf8");
const part = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
const settings = { theme: "dark", look: "default", accent_color: "default", corners: "soft", ui_font: "default" };
const toasts = [], asked = [], server = { ...settings };
const toast = (text) => toasts.push(text), t = (text) => text, setTheme = () => {};
// the first save fails, slowly; the others are answered at once
const api = (path, { body }) => new Promise((ok, no) => {
  asked.push(body.accent_color);
  if (body.accent_color === "#bad000") setTimeout(() => no(new Error("no connection")), 20);
  else { Object.assign(server, body); ok(); }
});
const view = eval(part("const LOOK_KEYS", "function settingsView() {")
  + "({ st: {}, " + part("showLook(values) {", "/* The colour of one's own")
  + part("changeLook(send", "async importLook(ev)") + "})");
(async () => {
  const out = [];
  const run = async (...colors) => {
    toasts.length = 0;
    await Promise.all(colors.map((accent_color) => view.setLook({ accent_color })));
    const [shown, picked, saved] = [settings, view.st, server].map((s) => s.accent_color);
    out.push({ shown, picked, server: saved, toasts: [...toasts] });
  };
  await run("#bad000", "#111111");
  await run("#222222", "#bad000");
  await run("#333333", "#444444");
  console.log(JSON.stringify({ out, asked }));
})();
"""


@needs_node
def test_what_shows_is_what_was_saved(tmp_path):
    """Quick changes are saved one after the other, and one that fails takes only itself back (changeLook())."""
    harness = tmp_path / "saving.js"
    harness.write_text(SAVING, encoding="utf-8")
    settings_js = STATIC / "js" / "settings.js"
    r = subprocess.run(["node", str(harness), str(settings_js)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["asked"] == ["#bad000", "#111111", "#222222", "#bad000", "#333333", "#444444"]
    for state, color in zip(got["out"], ("#111111", "#222222", "#444444"), strict=True):
        assert (state["shown"], state["picked"], state["server"]) == (color, color, color)
    assert [s["toasts"] for s in got["out"]] == [["no connection"], ["no connection"], ["Saved"]]


def test_the_head_script_is_not_a_template():
    text = LOOK_JS.read_text(encoding="utf-8")
    assert not re.search(r"\{\{|\{%|\{#|</script", text)  # it's included in page.html's <script>
    assert Path(LOOK_JS).parent.name == "shell"
