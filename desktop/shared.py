"""What the windows of the desktop apps have in common (issue #553): windows.py, mac.py and linux.py build on
this, and each keeps only what its own system needs. It ships next to them in every app, so a change here
needs a new installer on all three (app/updater.py INSTALLER_FILES).

- the pages shown before MangaVibe answers: LOADING, and the first-run page with its SetupApi
- a second start asking the running one to show itself: ask_running(), ShowListener
- DesktopBase: the window's place, loading MangaVibe in it, the tray icon's menu, stopping the server

Like the launcher it only imports the standard library at the top: pywebview and pystray come with the app
and are imported where they're used.
"""

import json
import logging
import os
import socket
import threading
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# pywebview's window and pystray's icon are Any: those packages come only with the app (not the dev venv)
type Supervise = Callable[[Callable[[str], None], dict[str, Any]], int]  # launcher.supervise, bound to its data
type Log = Callable[[str], None]
type Rect = tuple[float, float, float, float]  # a screen: x, y (from the top), width, height

MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)
DEFAULT_PORT = 8090

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""


# ---------------- the first-run page ----------------
# The Mac and Linux apps have no installer wizard: on the first start (no launcher.json) the window asks
# what the Windows installer asks. launcher.first_run_needed() decides; SetupApi saves the answers.

_SETUP_PAGE = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>
:root{color-scheme:dark;--bg:#141110;--card:#1e1a18;--line:#3a322e;--text:#ece6e1;--soft:#a8a09a;--accent:#ff7a59}
html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,sans-serif}
main{max-width:560px;margin:0 auto;padding:40px 24px}
h1{font-size:24px;margin:0 0 4px}p{margin:0 0 20px;color:var(--soft)}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:14px}
h2{font-size:15px;margin:0 0 4px}small{display:block;color:var(--soft);margin-bottom:10px}
ul{list-style:none;margin:0 0 10px;padding:0}li{display:flex;gap:8px;align-items:center;padding:6px 0}
li+li{border-top:1px solid var(--line)}li span{flex:1;overflow-wrap:anywhere}
button{font:inherit;border-radius:8px;border:1px solid var(--line);background:#2a2421;color:var(--text);
  padding:6px 12px;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:#1b120e;font-weight:600;padding:8px 18px}
button.link{border:0;background:none;color:var(--soft);padding:2px 6px}
input[type=number]{font:inherit;width:90px;background:#2a2421;color:var(--text);border:1px solid var(--line);
  border-radius:8px;padding:6px 8px}
label{display:flex;gap:10px;align-items:flex-start}
.error{color:#ff8f7a;min-height:1.4em;margin:8px 0}.end{display:flex;justify-content:flex-end}
</style>
<main>
  <h1>Welcome to MangaVibe</h1>
  <p>A few choices before it starts. You can change all of them later in Settings.</p>
  <section>
    <h2>Your manga folders</h2>
    <small>The folders with your manga and comics (CBZ, CBR, PDF, EPUB, folders of pictures).</small>
    <ul id="folders"></ul>
    <button id="add">Add a folder…</button>
  </section>
  <section>
    <h2>Port</h2>
    <small>MangaVibe is a small web server on [[this]]. Change the port only if another program uses it.</small>
    <input id="port" type="number" min="1" max="65535">
  </section>
  <section>
    <label><input id="lan" type="checkbox"><span><b>Let phones and tablets on my network connect</b>
      <small>Off: only [[this]] can open MangaVibe. On: devices on the same Wi-Fi can too
      ([[lan]]).</small></span></label>
  </section>
  <section id="menu-section" hidden>
    <label><input id="menu" type="checkbox"><span><b>Add MangaVibe to the applications menu</b>
      <small>So you can start it like any other app. Keep the AppImage where it is now, or start it
      once after moving it.</small></span></label>
  </section>
  <div class="error" id="error" role="alert"></div>
  <div class="end"><button class="primary" id="start">Start MangaVibe</button></div>
</main>
<script>
const $ = (id) => document.getElementById(id);
let folders = [];
function show() {
  $("folders").replaceChildren(...folders.map((f, i) => {
    const li = document.createElement("li"), name = document.createElement("span"),
      rm = document.createElement("button");
    name.textContent = f; rm.textContent = "Remove"; rm.className = "link";
    rm.onclick = () => { folders.splice(i, 1); show(); };
    li.append(name, rm); return li;
  }));
}
window.addEventListener("pywebviewready", async () => {
  const d = await window.pywebview.api.defaults();
  folders = d.folders; $("port").value = d.port; $("lan").checked = d.lan; show();
  $("menu-section").hidden = !d.offer_menu; $("menu").checked = !!d.offer_menu;
  $("add").onclick = async () => {
    for (const f of await window.pywebview.api.choose_folders()) if (!folders.includes(f)) folders.push(f);
    show();
  };
  $("start").onclick = async () => {
    $("start").disabled = true; $("error").textContent = "";
    const r = await window.pywebview.api.save({folders, port: $("port").value, lan: $("lan").checked,
                                               menu: !$("menu-section").hidden && $("menu").checked});
    if (r.error) { $("error").textContent = r.error; $("start").disabled = false; }
  };
});
</script>"""


def setup_page(this: str, lan: str) -> str:
    """The first-run page. `this`: what it calls the computer ("this Mac"); `lan`: what else opening it to
    the network may need there. The applications menu's part shows only when defaults() offers it."""
    return _SETUP_PAGE.replace("[[this]]", this).replace("[[lan]]", lan)


class SetupApi:
    """What the first-run page calls (window.pywebview.api). Each call runs in a thread of its own."""

    this = "this computer"

    def __init__(self, desktop: "DesktopBase") -> None:
        self._desktop = desktop

    def defaults(self) -> dict:
        manga = Path.home() / "Manga"
        return {"folders": [str(manga)] if manga.is_dir() else [], "port": DEFAULT_PORT, "lan": False}

    def choose_folders(self) -> list[str]:
        if self._desktop.set_up.is_set():  # pywebview keeps the api for the app's pages too: not theirs
            return []
        import webview

        try:
            chosen = self._desktop.window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=True)
        except Exception as e:  # noqa: BLE001 - the toolkit's dialog can fail in any way: said, no folder
            self._desktop.log(f"The folder picker didn't open: {e}")
            return []
        return [str(p) for p in chosen or []]

    def save(self, answers: object) -> dict:
        """Check the answers and write launcher.json; then MangaVibe starts. {"error": text} when not.
        Only once: afterwards the app's own pages could call it too, and Settings is the place for that."""
        if self._desktop.set_up.is_set():
            return {"error": "MangaVibe is set up already. Change it in Settings."}
        answers = answers if isinstance(answers, dict) else {}
        result = check_setup(answers)
        if "error" in result:
            return result
        try:
            self._desktop.data.mkdir(parents=True, exist_ok=True)
            (self._desktop.data / "launcher.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        except OSError as e:
            return {"error": f"The settings couldn't be saved in {self._desktop.data}: {e}"}
        more = self._also(answers)
        self._desktop.log(
            f"First run: {len(result['library_paths'])} folder(s), port {result['port']}, "
            f"{'phones and tablets too' if result['host'] == '0.0.0.0' else 'only ' + self.this}{more}"
        )
        self._desktop.setup_done(result)
        return {"ok": True}

    def _also(self, answers: dict) -> str:
        """What a system does with answers of its own once the settings are saved, and what the log says of it."""
        return ""


def check_setup(answers: dict, port_free: Callable[[int], bool] | None = None) -> dict:
    """launcher.json from the first-run page's answers, or {"error": what to fix}."""
    port_free = port_free or _port_free
    try:
        port = int(str(answers.get("port", "")).strip())
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        return {"error": "The port is a number from 1 to 65535, for example 8090."}
    if not port_free(port):
        other = port + 1 if port < 65535 else port - 1
        return {"error": f"Port {port} is used by another program. Choose another one, for example {other}."}
    folders = [str(f).strip() for f in answers.get("folders") or [] if str(f).strip()]
    missing = [f for f in folders if not Path(f).is_dir()]
    if missing:
        return {"error": f"This folder isn't there (any more): {missing[0]}"}
    return {"port": port, "library_paths": folders, "host": "0.0.0.0" if answers.get("lan") else "127.0.0.1"}


def _port_free(port: int) -> bool:
    """Nothing answers on the port (on this computer or on the network: 0.0.0.0 may be chosen)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return False
    except OSError:
        pass
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn: old TIME_WAIT connections don't count
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


# ---------------- "show the window" from a second start ----------------


def ask_running(data: Path, command: str = "show") -> bool:
    """Ask the running launcher to "show" its window (a second start) or to "quit" (the installer and
    uninstaller). False when nothing answers (no window or tray, or nothing runs)."""
    try:
        port = int(json.loads((data / "launcher.port").read_text())["port"])
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(command.encode() + b"\n")
            return s.recv(16).startswith(b"ok")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ask_running_to_show(data: Path) -> bool:
    return ask_running(data, "show")


class ShowListener(threading.Thread):
    """Listens on 127.0.0.1 (a random port, written to DATA_DIR/launcher.port) for "show" and "quit".
    Both are called on this thread, so they mustn't wait for anything."""

    def __init__(self, data: Path, on_show: Callable[[], object], on_quit: Callable[[], object] | None = None) -> None:
        super().__init__(daemon=True, name="show-listener")
        self.file = data / "launcher.port"
        self.on_show = on_show
        self.on_quit = on_quit
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.file.write_text(json.dumps({"port": self.sock.getsockname()[1], "pid": os.getpid()}))

    def run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(2)
                    asked = conn.recv(16)
                    if asked.startswith(b"show"):
                        self.on_show()
                        conn.sendall(b"ok\n")
                    elif asked.startswith(b"quit") and self.on_quit is not None:
                        conn.sendall(b"ok\n")
                        self.on_quit()
                except OSError:
                    pass

    def close(self) -> None:
        try:
            self.sock.close()
            self.file.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------- the app ----------------


def on_a_screen(x: float, y: float, width: float, rects: Sequence[Rect]) -> bool:
    """True when the window's title bar would be on one of the screens (a display may be gone).
    No screens known: True, the window goes where it was."""
    if not rects:
        return True
    px, py = x + min(width, 200) / 2, y + 10
    return any(sx <= px < sx + sw and sy <= py < sy + sh for sx, sy, sw, sh in rects)


class DesktopBase:
    """The window (pywebview) and the icon, without what differs between the systems. A platform's Desktop has
    run(supervise), which blocks until Quit, quit(), _bring_up() and _on_closing().

    supervise(on_up, control) is launcher.supervise: it calls on_up(url) each time the app answers,
    and stops when control["stopping"] is set and the app has ended."""

    setup_page = ""  # the first-run page and its api (a system whose installer asks has none)
    setup_api: type[SetupApi] = SetupApi

    def __init__(
        self,
        install: Path,
        data: Path,
        url: str,
        log: Log,
        start_hidden: bool = False,
        with_window: bool = True,
        first_run: bool = False,
    ) -> None:
        self.install, self.data, self.url, self.log = Path(install), Path(data), url, log
        self.start_hidden = start_hidden
        self.with_window = with_window
        self.first_run = first_run and with_window
        self.set_up = threading.Event()  # the first-run page was saved (set at once when there is none)
        if not self.first_run:
            self.set_up.set()
        self.window: Any = None
        self.icon: Any = None  # pystray's (the Mac has its own menu bar icon)
        self.listener: ShowListener | None = None
        self.control: dict[str, Any] = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url: str | None = None  # set once the app answers
        self.quitting = False  # Quit has begun: the app is being stopped
        self.supervisor: threading.Thread | None = None  # the thread running launcher.supervise()
        self.rc = 0  # what supervise() returned: the process's exit code
        self.screen_rects: list[Rect] = []  # the screens, read on the main thread before the window opens
        self.prefs_file = self.data / "window.json"
        self.prefs = self._read_prefs()

    # ---- what each system has its own of ----
    def quit(self) -> None:
        raise NotImplementedError

    def _bring_up(self) -> None:
        """Show the window, in front of the others."""
        raise NotImplementedError

    def _on_closing(self, window: Any = None) -> bool:
        """The window's close button. True lets it close."""
        raise NotImplementedError

    # ---- prefs: size, place, "told about the tray" ----
    def _read_prefs(self) -> dict:
        try:
            p = json.loads(self.prefs_file.read_text(encoding="utf-8"))
            return p if isinstance(p, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_prefs(self) -> None:
        try:
            self.prefs_file.write_text(json.dumps(self.prefs), encoding="utf-8")
        except OSError:
            pass

    def _remember_place(self) -> None:
        self._save_prefs()  # size and place are in prefs already, kept as they change

    def _on_resized(self, width: float, height: float) -> None:
        """pywebview's resized event. The size is kept as it changes: asking the window for it while quitting
        would need the main thread, which may be the one waiting. Not while maximized or full screen (a
        screen-sized one), or the next window would cover the whole screen."""
        if self.prefs.get("maximized") or any(width >= w and height >= h for _, _, w, h in self.screen_rects):
            return
        if width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self.prefs.update(width=int(width), height=int(height))

    def _on_moved(self, x: float, y: float) -> None:
        if not self.prefs.get("maximized"):
            self.prefs.update(x=int(x), y=int(y))

    def _on_a_screen(self, x: int, y: int, width: int) -> bool:
        return on_a_screen(x, y, width, self.screen_rects)

    def _place(self) -> tuple[int, int, int | None, int | None]:
        """Width, height, x, y for the new window; x/y only when they are on a screen now."""
        try:
            width = max(MIN_SIZE[0], int(self.prefs.get("width") or DEFAULT_SIZE[0]))
            height = max(MIN_SIZE[1], int(self.prefs.get("height") or DEFAULT_SIZE[1]))
        except (TypeError, ValueError):
            width, height = DEFAULT_SIZE
        x, y = self.prefs.get("x"), self.prefs.get("y")
        try:
            if x is None or y is None or not self._on_a_screen(int(x), int(y), width):
                return width, height, None, None
            return width, height, int(x), int(y)
        except (TypeError, ValueError):
            return width, height, None, None

    # ---- actions (from the icon, a second start) ----
    def show(self) -> None:
        if self.window is None:
            webbrowser.open(self.url)
            return
        try:
            self._bring_up()
        except Exception as e:  # noqa: BLE001 - the toolkit can fail in any way: said in the log
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self) -> None:
        if not self.set_up.is_set():  # the first-run page is open: nothing runs yet
            self.show()
            return
        webbrowser.open(self.url)

    # ---- quitting ----
    def _begin_quit(self) -> None:
        self.log("Quitting MangaVibe")
        self._remember_place()
        self.control["stopping"] = True
        if self.window is not None:  # gone at once; the app may take a few seconds to finish
            try:
                self.window.hide()
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass

    def _stop_proc(self) -> None:
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()

    def _stop_server(self, wait: float) -> bool:
        """Stop the app the clean way; True when it has ended. For a system without a job object (Mac, Linux):
        the process ends right after this and nothing takes the app along, so supervise() must be done first.
        A Quit while it was starting the app again would otherwise leave that app running, holding the port."""
        self._stop_proc()
        if self.supervisor is not None and self.supervisor is not threading.current_thread():
            self.supervisor.join(wait)  # it ends an app that started after "stopping" was set
        self._stop_proc()  # still running after all that: stop it now
        if self.listener is not None:
            self.listener.close()
        proc = self.control.get("proc")
        return proc is None or proc.poll() is not None

    def _close_window_and_icon(self) -> None:
        for part, end in ((self.window, "destroy"), (self.icon, "stop")):
            if part is not None:
                try:
                    getattr(part, end)()
                except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                    pass

    # ---- the window ----
    def setup_done(self, saved: dict) -> None:
        """The first-run page saved launcher.json: MangaVibe starts (supervise() reads it). Until it
        answers, "Open in browser" goes to the port just chosen, not the default one."""
        self.url = f"http://localhost:{saved['port']}/"
        if self.window is not None:
            self.window.load_html(LOADING)
        self.set_up.set()

    def _new_window(self, hidden: bool, maximized: bool = False) -> Any:
        """The window with the loading page, or the first-run page while that is still to be answered."""
        import webview

        width, height, x, y = self._place()
        first = self.first_run and not self.set_up.is_set()
        w = webview.create_window(
            "MangaVibe",
            html=self.setup_page if first else LOADING,
            js_api=self.setup_api(self) if first else None,
            width=width,
            height=height,
            x=x,
            y=y,
            min_size=MIN_SIZE,
            hidden=hidden,
            maximized=maximized and not hidden,
            background_color="#141110",
            text_select=True,
            zoomable=True,
        )
        w.events.closing += self._on_closing
        return w

    def _hide_soon(self) -> None:
        """Hide the window from its closing event, which mustn't wait for the main thread (it may be on it)."""
        if self.window is not None:  # always: it's the window that is closing
            threading.Thread(target=self.window.hide, daemon=True).start()

    def on_up(self, url: str) -> None:
        """The app answers (first start or after a restart): load it in the window once."""
        self.url = self.up_url = url
        if self.window is not None and not self.loaded:
            self.loaded = True
            self.window.load_url(url)
        elif self.window is None and not self.loaded:
            self.loaded = True
            if not self.start_hidden:
                webbrowser.open(url)

    # ---- the tray icon (Windows, Linux) ----
    def _tray_icon(
        self,
        name: str,
        picture: Path,
        at_login: str,
        autostart_on: Callable[[], bool],
        toggle_autostart: Callable[[], None],
        open_logs: Callable[[], None],
    ) -> Any:
        """pystray's icon and its menu; at_login: what the system calls starting by itself."""
        import pystray
        from PIL import Image

        if not picture.is_file():
            picture = self.install / "app" / "web" / "static" / "icons" / "icon-192.png"
        item = pystray.MenuItem
        menu = pystray.Menu(
            item("Open MangaVibe", lambda: self.show(), default=True),
            item("Open in browser", lambda: self.open_in_browser()),
            pystray.Menu.SEPARATOR,
            item(at_login, lambda: toggle_autostart(), checked=lambda _: autostart_on()),
            item("Open log folder", lambda: open_logs()),
            pystray.Menu.SEPARATOR,
            item("Quit MangaVibe", lambda: self.quit()),
        )
        return pystray.Icon(name, Image.open(picture), "MangaVibe", menu)

    def _tell_about_tray(self) -> None:
        """Once, when the window is closed the first time: MangaVibe is still there."""
        if self.prefs.get("told_tray") or self.icon is None:
            return
        self.prefs["told_tray"] = True
        self._save_prefs()
        try:
            self.icon.notify(
                "MangaVibe keeps running in the tray, so phones can still read. Quit it from the tray icon's menu.",
                "MangaVibe",
            )
        except Exception:  # noqa: BLE001 - a notification that can't be shown: none
            pass

    # ---- running ----
    def _start_supervising(self, supervise: Supervise) -> None:
        """launcher.supervise() in a thread of its own, once the first-run page (if any) is saved."""

        def work() -> None:
            try:
                while not self.set_up.wait(0.5):  # the first-run page is still open
                    if self.quitting:
                        return
                self.rc = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        self.supervisor = threading.Thread(target=work, daemon=True, name="supervise")
        self.supervisor.start()


# ---------------- pywebview ----------------


def prepare_webview(handler: logging.Handler) -> None:
    """pywebview's settings, before its window opens, and where its warnings go."""
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True  # Settings -> Backup downloads a file
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # AniList, MangaBaka, GitHub
    logging.getLogger("pywebview").addHandler(handler)


class WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (an app has no console)."""

    def __init__(self, log: Log) -> None:
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage().strip()
        except Exception:  # noqa: BLE001 - a record whose arguments don't format: left out
            return
        self.log("pywebview: " + (text.splitlines()[0][:300] if text else "(empty)"))
        self.said(text)

    def said(self, text: str) -> None:
        """A message, for a system that acts on some."""
