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
for the class's `screenshots`. Pictures over 1 MB are refused as PNG: name them .webp instead.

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
from io import BytesIO
from pathlib import Path
from types import ModuleType
from collections.abc import Callable
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAX_IMAGE = 1_000_000  # app/plugin_screenshots.py MAX_IMAGE
MAX_SHOTS = 6
MAX_BOXES = 8
DEMO_MODULE = "mangavibe_demo_build"
PLACEHOLDER = re.compile(r"\{(series|book):([^}]+)\}")

# the rectangles of what the selectors find, in CSS pixels of the window. An element with display: contents
# (the boxes plugin markup goes in) has none of its own: its children's count. Hidden ones are left out.
RECTS_JS = """(sels) => {
  const out = [];
  const add = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "contents") { [...el.children].forEach(add); return; }
    if (cs.visibility === "hidden" || Number(cs.opacity) === 0) return;
    const r = el.getBoundingClientRect();
    if (r.width >= 1 && r.height >= 1) out.push([r.left, r.top, r.width, r.height]);
  };
  for (const s of sels) document.querySelectorAll(s).forEach(add);
  return out;
}"""

# the first thing found, brought into view when it's outside the window
SCROLL_JS = """(sels) => {
  for (const s of sels) for (const el of document.querySelectorAll(s)) {
    const r = el.getBoundingClientRect();
    if (!r.width && !r.height) continue;
    if (r.top < 0 || r.bottom > innerHeight) el.scrollIntoView({ block: "center" });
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
    for n, s in enumerate(shots, 1):
        if not isinstance(s, dict) or not isinstance(s.get("page"), str):
            raise ShotsError(f'Shot {n} needs "page": the app\'s address, e.g. "#/library"')
        image = s.get("image")
        if not isinstance(image, str) or not image.lower().endswith((".png", ".webp")) or ".." in image.split("/"):
            raise ShotsError(f'Shot {n} needs "image": a .png or .webp path inside the spec\'s folder')
    return spec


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


def as_python(shots: list[dict]) -> str:
    """The list as the Plugin class's `screenshots`, to paste."""
    lines = ["screenshots = ["]
    for s in shots:
        lines.append(f"    Screenshot({s['image']!r}, N_({s['caption']!r}), {s['highlight']!r}),")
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


def _private(hide: Callable[[bytes], bytes]) -> Callable[[Any], None]:
    """A Playwright route handler: the app's text answers with the temporary folders shown as /manga, /data...
    (demo/build.py hide_paths), so no picture shows where, or by whom, it was taken."""

    def handle(route: Any) -> None:
        r = route.fetch()
        kind = r.headers.get("content-type", "")
        if any(k in kind for k in ("json", "html", "javascript", "text/")):
            route.fulfill(response=r, body=hide(r.body()))
        else:
            route.fulfill(response=r)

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
        context = b.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
        context.route("**/*", _private(hide))
        for n, s in enumerate(spec["shots"], 1):
            page = context.new_page()
            page.goto(base + "/" + fill_page(s["page"], *ids).lstrip("/"))
            page.wait_for_load_state("networkidle")
            for step in s.get("steps") or []:
                try:
                    _step(page, step)
                except ShotsError:
                    raise
                except Exception as e:
                    raise ShotsError(f"Shot {n} ({s['page']}): the step {step} failed: {str(e).splitlines()[0]}") from e
            sels = s.get("highlight") or [f'[data-plugin="{pid}"]']
            try:
                page.wait_for_function(f"(sels) => ({RECTS_JS})(sels).length > 0", arg=sels, timeout=15000)
            except Exception as e:
                raise ShotsError(f"Shot {n} ({s['page']}): nothing visible on the page matches {sels}") from e
            page.evaluate(SCROLL_JS, sels)
            page.wait_for_timeout(int(s.get("settle", 700)))  # animations, pictures, the scroll
            rects = page.evaluate(RECTS_JS, sels)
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

    demo.make_library(demo.TMP / "library")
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
        if c.put(f"/api/plugins/{pid}", json={"enabled": True}).status_code >= 400:
            raise ShotsError(f"The plugin {pid!r} can't be switched on")
        if spec.get("settings"):
            r = c.put(f"/api/plugins/{pid}/settings", json=spec["settings"])
            if r.status_code >= 400:
                raise ShotsError(f"Its settings weren't taken: {r.text}")
        if spec.get("theme"):
            c.put("/api/settings", json={"theme": spec["theme"]})
        ids = _ids(c)
        # the same app, served for the browser while the test client keeps it started
        port = _free_port()
        server = uvicorn.Server(
            uvicorn.Config(demo.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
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
    print(json.dumps({"screenshots": shots}, indent=2, ensure_ascii=False))
    print("\n# or, in a folder plugin's class:\n" + as_python(shots))


if __name__ == "__main__":
    main()
