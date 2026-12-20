"""Take a plugin's screenshots, with the part it adds measured (issue #510):
`python demo/plugin_shots.py <plugin folder or .py file> [--spec screenshots.json] [--index plugins.json]`

Measuring outline rectangles by hand is tedious, so this does it. It runs MangaVibe on the demo's made-up
library (demo/library.py, nobody's manga, set up like the online demo) with the plugin installed and switched
on, opens each page in a browser (Playwright), finds what the plugin added, takes the picture and works out
the rectangles in percent of it. The app marks what a plugin adds with data-plugin="<id>": the markup it
puts in the page's slots, its series-page dropdowns, buttons and book labels, its Home rows, Settings
pages, and its reader buttons and boxes. That's what's outlined unless a shot names other elements.

The spec, a JSON file (screenshots.json next to the plugin unless --spec says otherwise):

    {"plugin": "tracker",                    the plugin's id
     "viewport": [1280, 800],                optional, the browser's size
     "theme": "dark",                        optional: "dark" or "light"
     "settings": {"user": "mina"},           optional: the plugin's settings, as its page would save them
     "books": {"Manga/Moon Letters/Moon Letters v01.epub": "shots/sample.epub"},   optional: files of
                                             your own (from the spec's folder) put in the demo's library
                                             first, for a plugin that reads what the demo has none of
     "shots": [
       {"image": "shots/series-page.png",    where the picture goes, from the spec's folder (.png or .webp)
        "caption": "Adds a Sync button to the series page",
        "page": "#/series/{series:Starlight Courier}",   the app's address; {series:<folder>} and
                                                          {book:<folder>:<n>} become the demo's ids
        "steps": [{"click": "[data-plugin=tracker] button"}, {"wait": 500}],   optional, done first:
                 click (with "force": true, even when something covers it), hover, fill [selector, text],
                 press (a key), wait (ms), or wait_for (a selector)
        "highlight": ["[data-plugin=\\"tracker\\"]"],     optional: CSS selectors of what to outline
        "pad": 6}]}                          optional: room around each rectangle, in CSS pixels

Out come the pictures and the `screenshots` list: printed, and written into the plugin's entry of a
plugins.json with --index (the file is written again with two-space indents). The image paths are the spec's,
so keep the spec where the paths should start: the repo's top for a source entry, the plugin's folder
for the class's `screenshots`. With the spec at the repo's top and a folder plugin under it, the printed
class list starts its paths in the plugin's folder. Pictures over 1 MB are refused as PNG: name them .webp
instead.

Needs Playwright and a browser: `pip install playwright` and `python -m playwright install firefox`.
"""

import argparse
import importlib
import importlib.util
import json
import logging
import re
import shutil
import socket
import sys
import threading
import time
from io import BytesIO, TextIOWrapper
from pathlib import Path
from types import ModuleType
from collections.abc import Callable
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BUILTIN = ROOT / "app" / "plugins" / "builtin"  # MangaVibe's own plugins: their screenshots are taken in place
MAX_IMAGE = 1_000_000  # app/plugin_screenshots.py MAX_IMAGE
MAX_SHOTS = 6
MAX_BOXES = 8
DEMO_MODULE = "mangavibe_demo_build"
MAX_PATH = 200  # app/plugin_screenshots.py's MAX_PATH and PART_RE: a path the app takes
PART_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
STEPS = {"click", "hover", "fill", "press", "wait", "wait_for"}
START_WITHIN = 30  # seconds for the server to start
IDLE_WITHIN = 10000  # ms to wait for the page's requests to end; one may never (a plugin listening for commands)
PLACEHOLDER = re.compile(r"\{(series|book):([^}]+)\}")

# the rectangles of what the selectors find, in CSS pixels of the window: only what can be seen. An element
# with display: contents (the boxes plugin markup goes in) has none of its own: its children's count. One that's
# hidden, or inside something see-through, is left out; one inside a box that clips (overflow: hidden, a
# scrolling row) is cut to that box, so a card scrolled out of a carousel isn't outlined over empty space.
# Without `clip`, only whether it's there with a size, wherever it's scrolled to (what to wait for and scroll to).
RECTS_JS = """([sels, clip]) => {
  const out = [];
  const clips = new Set(["hidden", "clip", "auto", "scroll"]);
  const add = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "contents") { [...el.children].forEach(add); return; }
    if (cs.visibility === "hidden") return;
    const r = el.getBoundingClientRect();
    let [left, top, right, bottom] = [r.left, r.top, r.right, r.bottom];
    for (let p = el; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const ps = getComputedStyle(p);
      if (Number(ps.opacity) === 0) return;
      if (clip && p !== el && (clips.has(ps.overflowX) || clips.has(ps.overflowY))) {
        const pr = p.getBoundingClientRect();
        left = Math.max(left, pr.left); top = Math.max(top, pr.top);
        right = Math.min(right, pr.right); bottom = Math.min(bottom, pr.bottom);
      }
    }
    if (right - left >= 1 && bottom - top >= 1) out.push([left, top, right - left, bottom - top]);
  };
  for (const s of sels) document.querySelectorAll(s).forEach(add);
  return out;
}"""

# the first thing found (inside a display: contents box: its first child with a size) brought into view: to the
# window's middle when it's outside the window, else just into a panel that scrolls on its own (the reader's options)
SCROLL_JS = """(sels) => {
  const sized = (el) => {
    if (getComputedStyle(el).display === "contents") {
      for (const c of el.children) { const f = sized(c); if (f) return f; }
      return null;
    }
    const r = el.getBoundingClientRect();
    return r.width || r.height ? el : null;
  };
  for (const s of sels) for (const el of document.querySelectorAll(s)) {
    const f = sized(el);
    if (!f) continue;
    const r = f.getBoundingClientRect();
    // one taller than the window shows from its top (its middle would cut off its title), and only when its
    // top isn't in sight already: a whole page that starts under the top bar stays as it is
    if (r.height > innerHeight) { if (r.top < 0 || r.top > innerHeight / 2) f.scrollIntoView({ block: "start" }); }
    else f.scrollIntoView({ block: r.top < 0 || r.bottom > innerHeight ? "center" : "nearest" });
    return true;
  }
  return false;
}"""


class ShotsError(Exception):
    pass


# ---------------- the parts that don't need a browser ----------------


def load_spec(path: Path) -> dict:
    """The spec, checked: a plugin id and 1 to 6 shots, each with an image (.png or .webp) and a page."""
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ShotsError(f"Can't read the spec {path}: {e}") from e
    if not isinstance(spec, dict) or not isinstance(spec.get("plugin"), str) or not spec["plugin"]:
        raise ShotsError('The spec needs "plugin": the plugin\'s id')
    shots = spec.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS:
        raise ShotsError(f'The spec needs "shots": 1 to {MAX_SHOTS} of them')
    viewport = spec.get("viewport")
    if viewport is not None and not (
        isinstance(viewport, list) and len(viewport) == 2 and all(_whole(v, 200, 4000) for v in viewport)
    ):
        raise ShotsError('"viewport" is [width, height] in pixels, e.g. [1280, 800]')
    if spec.get("theme") not in (None, "dark", "light"):
        raise ShotsError('"theme" is "dark" or "light"')
    if not isinstance(spec.get("settings", {}), dict):
        raise ShotsError('"settings" is an object: the plugin\'s settings by key')
    books = spec.get("books", {})
    if not isinstance(books, dict) or not all(
        _library_path(k) and isinstance(v, str) and _own_file(path.parent, v) for k, v in books.items()
    ):
        raise ShotsError(
            '"books" is {"<library>/<series folder>/<file>": "<a file from the spec\'s folder>"}, '
            'e.g. {"Manga/Moon Letters/Moon Letters v01.epub": "shots/sample.epub"}'
        )
    for n, s in enumerate(shots, 1):
        if not isinstance(s, dict) or not isinstance(s.get("page"), str):
            raise ShotsError(f'Shot {n} needs "page": the app\'s address, e.g. "#/library"')
        if not image_path_ok(s.get("image")):
            raise ShotsError(
                f'Shot {n} needs "image": a .png or .webp path in the spec\'s folder, e.g. "shots/page.png" '
                "(letters, digits, _ . -; no part starting with a dot)"
            )
        highlight = s.get("highlight", [])
        if not isinstance(highlight, list) or not all(isinstance(x, str) and x.strip() for x in highlight):
            raise ShotsError(f'Shot {n}: "highlight" is a list of CSS selectors, e.g. [".my-button"]')
        steps = s.get("steps", [])
        if not isinstance(steps, list) or not all(isinstance(x, dict) and x.keys() & STEPS for x in steps):
            raise ShotsError(
                f'Shot {n}: "steps" is a list like [{{"click": ".x"}}], each one of {", ".join(sorted(STEPS))}'
            )
        for key, top in (("pad", 100), ("settle", 30000)):
            if key in s and not _whole(s[key], 0, top, whole=False):
                raise ShotsError(f'Shot {n}: "{key}" is a number from 0 to {top}')
    return spec


def _library_path(path: str) -> bool:
    """<library>/<series folder>/<file>: relative, with no empty, . or .. part and none of \\ : * ? " < > |
    (which Windows can't have in a name)."""
    parts = path.split("/")
    return len(parts) >= 3 and not set(path) & set('\\:*?"<>|') and all(p.strip(" .") for p in parts)


def _own_file(folder: Path, name: str) -> bool:
    """A file inside `folder` (the spec's), so no file from elsewhere on the computer gets in a picture."""
    file = (folder / name).resolve()
    return file.is_relative_to(folder.resolve()) and file.is_file()


def _whole(v: object, low: float, high: float, whole: bool = True) -> bool:
    """A number from `low` to `high` (a whole one unless `whole` is False); never true or false."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (whole and not isinstance(v, int)):
        return False
    return low <= v <= high


def image_path_ok(path: object) -> bool:
    """The app's rule (app/plugin_screenshots.py image_path_ok, which the app may not be imported for yet): a
    relative path of a .png or .webp file, each part ASCII letters, digits, _ . - and not starting with a dot."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH or not path.lower().endswith((".png", ".webp")):
        return False
    return all(PART_RE.match(part) for part in path.split("/"))


def fill_page(page: str, series: dict[str, int], books: dict[str, list[int]]) -> str:
    """The address with {series:<folder>} and {book:<folder>:<n>} (the n-th book, from 1) as the demo's ids."""

    def one(m: re.Match[str]) -> str:
        kind, what = m.group(1), m.group(2)
        if kind == "series":
            if what not in series:
                raise ShotsError(f"The demo has no series {what!r} (one of: {', '.join(sorted(series))})")
            return str(series[what])
        folder, _, n = what.rpartition(":")
        ids = books.get(folder)
        if ids is None or not n.isdigit() or not 1 <= int(n) <= len(ids):
            raise ShotsError(f"The demo has no book {what!r}: {{book:<series folder>:<number from 1>}}")
        return str(ids[int(n) - 1])

    return PLACEHOLDER.sub(one, page)


def to_highlight(rects: list[list[float]], size: tuple[int, int], pad: float = 6) -> list[dict]:
    """Rectangles in CSS pixels as the screenshot's highlight: padded, cut to the window, the ones inside
    another left out, in percent (rounded to 0.01), the biggest MAX_BOXES, top to bottom."""
    w, h = size
    boxes: list[tuple[float, float, float, float]] = []
    for x, y, bw, bh in rects:
        left, top = max(x - pad, 0.0), max(y - pad, 0.0)
        right, bottom = min(x + bw + pad, float(w)), min(y + bh + pad, float(h))
        if right - left >= 1 and bottom - top >= 1:
            boxes.append((left, top, right, bottom))

    def inside(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
        return a != b and b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]

    kept = [b for i, b in enumerate(boxes) if b not in boxes[:i] and not any(inside(b, o) for o in boxes)]
    kept = sorted(kept, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)[:MAX_BOXES]
    kept.sort(key=lambda b: (b[1], b[0]))
    pct = lambda v, total: round(v * 100 / total, 2)
    return [
        {"x": pct(left, w), "y": pct(top, h), "w": pct(right - left, w), "h": pct(bottom - top, h)}
        for left, top, right, bottom in kept
    ]


def picture(png: bytes, image: str) -> bytes:
    """The screenshot as the image's file: the PNG itself, or WebP for a .webp name. Over 1 MB is refused."""
    if image.lower().endswith(".webp"):
        from PIL import Image

        buf = BytesIO()
        Image.open(BytesIO(png)).save(buf, "WEBP", quality=90, method=6)
        data = buf.getvalue()
    else:
        data = png
    if len(data) > MAX_IMAGE:
        raise ShotsError(f"{image} is {len(data) / 1e6:.1f} MB, over 1 MB: name it .webp, or use a smaller viewport")
    return data


def update_index(path: Path, plugin_id: str, shots: list[dict]) -> None:
    """Put `shots` as the `screenshots` of the plugin's entry in a plugins.json."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ShotsError(f"Can't read {path}: {e}") from e
    entries = doc.get("plugins") if isinstance(doc, dict) else None
    entry = next((e for e in entries or [] if isinstance(e, dict) and e.get("id") == plugin_id), None)
    if entry is None:
        raise ShotsError(f"{path} has no plugin with the id {plugin_id!r}")
    entry["screenshots"] = shots
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def as_python(shots: list[dict], folder: str = "") -> str:
    """The list as the Plugin class's `screenshots`, to paste. The class's paths start in the plugin's folder:
    with the spec at the repo's top, `folder` (e.g. "anilist_sync/") is cut from the front of them."""
    lines = ["screenshots = ["]
    for s in shots:
        image = s["image"].removeprefix(folder) if folder else s["image"]
        lines.append(f"    Screenshot({image!r}, N_({s['caption']!r}), {s['highlight']!r}),")
    return "\n".join([*lines, "]"])


# ---------------- running the app and the browser ----------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _demo() -> ModuleType:
    """demo/build.py: importing it points the app at a temporary data folder (its TMP) and imports the app."""
    if DEMO_MODULE in sys.modules:
        return sys.modules[DEMO_MODULE]
    for folder in (ROOT, HERE):  # the app, and demo/library.py beside it
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    # by its path: the repo's own build.py (the installers) has the same name
    spec = importlib.util.spec_from_file_location(DEMO_MODULE, HERE / "build.py")
    if spec is None or spec.loader is None:
        raise ShotsError("demo/build.py can't be loaded")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[DEMO_MODULE] = mod
    spec.loader.exec_module(mod)
    return mod


def _install(plugin: Path, plugins_dir: Path) -> None:
    plugins_dir.mkdir(parents=True, exist_ok=True)
    if plugin.is_dir():
        shutil.copytree(plugin, plugins_dir / plugin.name, ignore=shutil.ignore_patterns(".*", "__pycache__"))
    else:
        shutil.copy2(plugin, plugins_dir / plugin.name)


def _ids(client: Any) -> tuple[dict[str, int], dict[str, list[int]]]:
    """The demo's series by folder name, and their books' ids in order."""
    series: dict[str, int] = {}
    books: dict[str, list[int]] = {}
    for item in client.get("/api/series", params={"limit": 200}).json()["items"]:
        folder = client.get(f"/api/series/{item['id']}").json()["folder_name"]
        series[folder] = item["id"]
        found = client.get(f"/api/series/{item['id']}/books").json()
        books[folder] = [b["id"] for b in (found["books"] if isinstance(found, dict) else found)]
    return series, books


def _step(page: Any, step: dict) -> None:
    if "click" in step:
        page.click(step["click"], force=bool(step.get("force")), timeout=15000)  # force: even under something
    elif "hover" in step:
        page.hover(step["hover"])
    elif "fill" in step:
        page.fill(*step["fill"])
    elif "press" in step:
        page.keyboard.press(step["press"])
    elif "wait_for" in step:
        page.wait_for_selector(step["wait_for"], state="visible")
    elif "wait" in step:
        page.wait_for_timeout(int(step["wait"]))
    else:
        raise ShotsError(f"Unknown step {step!r}: click, hover, fill, press, wait or wait_for")


def _private(hide: Callable[[bytes], bytes], closed: type[Exception]) -> Callable[[Any], None]:
    """A Playwright route handler: the app's text answers with the temporary folders shown as /manga, /data...
    (demo/build.py hide_paths), so no picture shows where, or by whom, it was taken."""

    def handle(route: Any) -> None:
        try:
            r = route.fetch()
            kind = r.headers.get("content-type", "")
            if any(k in kind for k in ("json", "html", "javascript", "text/")):
                # body() is the decoded text and the new one is shorter: the gzip and length headers go
                drop = ("content-length", "content-encoding")
                headers = {k: v for k, v in r.headers.items() if k.lower() not in drop}
                route.fulfill(status=r.status, headers=headers, body=hide(r.body()))
            else:
                route.fulfill(response=r)
        except closed:
            # the page closed while a request that stays open (a plugin listening) waited, or the request failed:
            # it fails in the page too (never left waiting), unless the page is gone already
            try:
                route.abort()
            except closed:
                pass

    return handle


def shoot(
    base: str,
    spec: dict,
    out: Path,
    ids: tuple[dict, dict],
    hide: Callable[[bytes], bytes],
    browser: str = "firefox",
    headed: bool = False,
) -> list[dict]:
    """Take every shot of the spec; the pictures go under `out`. Returns the screenshots list."""
    try:
        sync_api: Any = importlib.import_module("playwright.sync_api")
    except ImportError as e:
        raise ShotsError("Needs Playwright: pip install playwright && python -m playwright install firefox") from e
    pid = spec["plugin"]
    width, height = spec.get("viewport") or (1280, 800)
    shots: list[dict] = []
    with sync_api.sync_playwright() as pw:
        b = getattr(pw, browser).launch(headless=not headed)
        # no service workers: Offline reading's would answer the app's requests itself, past the route that hides
        # the folders
        context = b.new_context(
            viewport={"width": width, "height": height}, device_scale_factor=1, service_workers="block"
        )
        context.route("**/*", _private(hide, sync_api.Error))
        for n, s in enumerate(spec["shots"], 1):
            page = context.new_page()
            try:
                page.goto(base + "/" + fill_page(s["page"], *ids).lstrip("/"))
            except ShotsError:
                raise
            except Exception as e:
                raise ShotsError(f"Shot {n} ({s['page']}): the page didn't load: {str(e).splitlines()[0]}") from e
            try:
                page.wait_for_load_state("networkidle", timeout=IDLE_WITHIN)
            except sync_api.TimeoutError:  # a request that stays open (a plugin listening for commands): loaded enough
                pass
            except Exception as e:  # the page crashed or closed
                raise ShotsError(f"Shot {n} ({s['page']}): the page didn't load: {str(e).splitlines()[0]}") from e
            for step in s.get("steps") or []:
                try:
                    _step(page, step)
                except ShotsError:
                    raise
                except Exception as e:
                    raise ShotsError(f"Shot {n} ({s['page']}): the step {step} failed: {str(e).splitlines()[0]}") from e
            sels = s.get("highlight") or [f'[data-plugin="{pid}"]']
            try:
                page.wait_for_function(f"(a) => ({RECTS_JS})(a).length > 0", arg=[sels, False], timeout=15000)
            except Exception as e:
                raise ShotsError(f"Shot {n} ({s['page']}): nothing visible on the page matches {sels}") from e
            page.evaluate(SCROLL_JS, sels)
            page.wait_for_timeout(int(s.get("settle", 700)))  # animations, pictures, the scroll
            rects = page.evaluate(RECTS_JS, [sels, True])
            if not rects:
                raise ShotsError(
                    f"Shot {n} ({s['page']}): {sels} is on the page but can't be seen (covered or clipped)"
                )
            highlight = to_highlight(rects, (width, height), float(s.get("pad", 6)))
            dest = out / s["image"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(picture(page.screenshot(), s["image"]))
            print(f"  {s['image']}: {len(highlight)} outlined", file=sys.stderr)
            shots.append({"image": s["image"], "caption": str(s.get("caption") or ""), "highlight": highlight})
            page.close()
        b.close()
    return shots


def run(plugin: Path, spec_path: Path, index: Path | None, browser: str, headed: bool) -> list[dict]:
    spec = load_spec(spec_path)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # the set-up's hundreds of requests
    demo = _demo()
    import uvicorn

    from app import config

    libraries = demo.make_library(demo.TMP / "library")
    for where, source in (spec.get("books") or {}).items():
        if where.split("/")[0] not in libraries:
            raise ShotsError(f'"books": {where} is in no library of the demo\'s ({", ".join(libraries)})')
        dest = demo.TMP / "library" / where
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(spec_path.parent / source, dest)
        except OSError as e:
            raise ShotsError(f'"books": {where} can\'t be put in the library: {e}') from e
    if not plugin.is_relative_to(BUILTIN):  # a built-in one is loaded already, from where it is
        _install(plugin, config.PLUGINS_DIR)
    with demo.TestClient(demo.app) as c:
        while demo.walker.status["running"]:
            time.sleep(0.05)
        demo.walker.scan_all()
        demo.set_up(c)
        pid = spec["plugin"]
        listed = c.get("/api/plugins").json()
        if not any(p["id"] == pid for p in listed["plugins"]):
            raise ShotsError(f"The plugin {pid!r} didn't load: {listed['errors'] or 'no plugin with that id'}")
        # the theme first: a plugin switched on may close the API to this client (Accounts asks for a login)
        if spec.get("theme"):
            r = c.put("/api/settings", json={"theme": spec["theme"]})
            if r.status_code >= 400 or r.json().get("theme") != spec["theme"]:
                raise ShotsError(f"The theme {spec['theme']!r} wasn't taken: {r.text[:200]}")
        ids = _ids(c)
        if c.put(f"/api/plugins/{pid}", json={"enabled": True}).status_code >= 400:
            raise ShotsError(f"The plugin {pid!r} can't be switched on")
        if spec.get("settings"):
            r = c.put(f"/api/plugins/{pid}/settings", json=spec["settings"])
            if r.status_code >= 400:
                raise ShotsError(f"Its settings weren't taken: {r.text}")
        # the same app, served for the browser while the test client keeps it started
        port = _free_port()
        server = uvicorn.Server(
            uvicorn.Config(demo.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + START_WITHIN
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                server.should_exit = True
                raise ShotsError(f"The app didn't start on port {port}: try again (another program may have taken it)")
            time.sleep(0.05)
        try:
            shots = shoot(f"http://127.0.0.1:{port}", spec, spec_path.parent, ids, demo.hide_paths, browser, headed)
        finally:
            server.should_exit = True
            thread.join(10)
    if index is not None:
        update_index(index, spec["plugin"], shots)
    return shots


def main() -> None:
    ap = argparse.ArgumentParser(description="Take a plugin's screenshots with what it adds outlined (#510).")
    ap.add_argument("plugin", type=Path, help="the plugin: its folder, or its .py file")
    ap.add_argument("--spec", type=Path, help="the spec (default: screenshots.json next to the plugin)")
    ap.add_argument("--index", type=Path, help="a plugins.json: the plugin's entry gets the screenshots")
    ap.add_argument("--browser", default="firefox", choices=["firefox", "chromium", "webkit"])
    ap.add_argument("--headed", action="store_true", help="show the browser while it works")
    args = ap.parse_args()
    plugin = args.plugin.resolve()
    spec = args.spec or (plugin / "screenshots.json" if plugin.is_dir() else plugin.with_name("screenshots.json"))
    try:
        if not plugin.exists():
            raise ShotsError(f"No plugin at {plugin}")
        shots = run(plugin, spec.resolve(), args.index.resolve() if args.index else None, args.browser, args.headed)
    except ShotsError as e:
        sys.exit(f"plugin_shots: {e}")
    finally:
        if DEMO_MODULE in sys.modules:
            shutil.rmtree(sys.modules[DEMO_MODULE].TMP, ignore_errors=True)
    if isinstance(sys.stdout, TextIOWrapper):  # captions with → or é, on a Windows console too
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps({"screenshots": shots}, indent=2, ensure_ascii=False))
    folder = ""  # a folder plugin inside the spec's folder (the repo's top): its class's paths start inside it
    top = spec.resolve().parent
    if plugin.is_dir() and plugin != top and plugin.is_relative_to(top):
        folder = plugin.relative_to(top).as_posix() + "/"
        for s in shots:
            if not s["image"].startswith(folder):
                print(f"plugin_shots: {s['image']} isn't in the plugin's folder ({folder}): the class can't show it",
                      file=sys.stderr)  # fmt: skip
    print("\n# or, in a folder plugin's class:\n" + as_python(shots, folder))


if __name__ == "__main__":
    main()
