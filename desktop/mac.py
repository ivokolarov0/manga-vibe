"""The MangaVibe window and menu bar icon of the Mac app (issue #375 step 3). launcher.py loads it on
a Mac (its desktop_module()); mac/make-app.py puts it in MangaVibe.app/Contents/Resources.

The window is pywebview on WKWebView, the Safari engine that is part of macOS, so no browser is
shipped. The menu bar icon is an NSStatusItem (PyObjC) on the same main thread and run loop as the
window: AppKit allows only one, so pystray's own loop can't be used here. Closing the window only
hides it: the server keeps running for phones and other browsers, and clicking the Dock icon or
opening the app again shows it. Quit (the menu bar icon, Cmd+Q, the Dock, logging out, SIGTERM)
stops the app the clean way first.

Threads: AppKit's loop owns the main thread; the launcher's supervise() (which starts and restarts
the app) runs in its own thread, and everything that touches AppKit is handed to the main thread
with AppHelper.callAfter.

Start at login is a LaunchAgent (~/Library/LaunchAgents) that opens the app with --tray: the menu
bar icon, no window. Without pywebview or PyObjC the launcher opens the browser instead.
"""

import json
import logging
import os
import plistlib
import signal
import socket
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

# pywebview's window and AppKit's objects are Any: those packages come only with the app (not the dev venv)
type Supervise = Callable[[Callable[[str], None], dict[str, Any]], int]  # launcher.supervise, bound to its data
type Log = Callable[[str], None]
type Rect = tuple[float, float, float, float]  # a screen: x, y (from the top), width, height

LOGIN_LABEL = "io.github.ivokolarov0.mangavibe"  # the LaunchAgent; the same as the app's bundle id
NO_TRAY = "pywebview or PyObjC can't be loaded"  # launcher.py logs it when tray_available() is False
MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""

# ---------------- the first-run page (step 4) ----------------
# A Mac app has no installer wizard: on the first start (no launcher.json) the window asks what the
# Windows installer asks. launcher.first_run_needed() decides; SetupApi saves the answers.
HAS_FIRST_RUN = True
DEFAULT_PORT = 8090

SETUP_PAGE = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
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
    <small>MangaVibe is a small web server on this Mac. Change the port only if another program uses it.</small>
    <input id="port" type="number" min="1" max="65535">
  </section>
  <section>
    <label><input id="lan" type="checkbox"><span><b>Let phones and tablets on my network connect</b>
      <small>Off: only this Mac can open MangaVibe. On: devices on the same Wi-Fi can too (macOS may ask
      whether to accept incoming connections).</small></span></label>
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
  $("add").onclick = async () => {
    for (const f of await window.pywebview.api.choose_folders()) if (!folders.includes(f)) folders.push(f);
    show();
  };
  $("start").onclick = async () => {
    $("start").disabled = true; $("error").textContent = "";
    const r = await window.pywebview.api.save({folders, port: $("port").value, lan: $("lan").checked});
    if (r.error) { $("error").textContent = r.error; $("start").disabled = false; }
  };
});
</script>"""


class SetupApi:
    """What the first-run page calls (window.pywebview.api). Each call runs in a thread of its own."""

    def __init__(self, desktop: "Desktop") -> None:
        self._desktop = desktop

    def defaults(self) -> dict:
        manga = Path.home() / "Manga"
        return {"folders": [str(manga)] if manga.is_dir() else [], "port": DEFAULT_PORT, "lan": False}

    def choose_folders(self) -> list[str]:
        if self._desktop.set_up.is_set():  # pywebview keeps the api for the app's pages too: not theirs
            return []
        import webview

        window = self._desktop.window
        try:
            chosen = window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=True)
        except Exception as e:  # noqa: BLE001 - the toolkit's dialog can fail in any way: said, no folder
            self._desktop.log(f"The folder picker didn't open: {e}")
            return []
        return [str(p) for p in chosen or []]

    def save(self, answers: object) -> dict:
        """Check the answers and write launcher.json; then MangaVibe starts. {"error": text} when not.
        Only once: afterwards the app's own pages could call it too, and Settings is the place for that."""
        if self._desktop.set_up.is_set():
            return {"error": "MangaVibe is set up already. Change it in Settings."}
        result = check_setup(answers if isinstance(answers, dict) else {})
        if "error" in result:
            return result
        try:
            self._desktop.data.mkdir(parents=True, exist_ok=True)
            (self._desktop.data / "launcher.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        except OSError as e:
            return {"error": f"The settings couldn't be saved in {self._desktop.data}: {e}"}
        self._desktop.log(
            f"First run: {len(result['library_paths'])} folder(s), port {result['port']}, "
            f"{'phones and tablets too' if result['host'] == '0.0.0.0' else 'only this Mac'}"
        )
        self._desktop.setup_done(result)
        return {"ok": True}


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
        return {"error": f"Port {port} is used by another program. Choose another one, for example {port + 1}."}
    folders = [str(f).strip() for f in answers.get("folders") or [] if str(f).strip()]
    missing = [f for f in folders if not Path(f).is_dir()]
    if missing:
        return {"error": f"This folder isn't there (any more): {missing[0]}"}
    return {"port": port, "library_paths": folders, "host": "0.0.0.0" if answers.get("lan") else "127.0.0.1"}


def _port_free(port: int) -> bool:
    """Nothing answers on the port (on this Mac or on the network: 0.0.0.0 may be chosen)."""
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


def tray_available() -> bool:
    """The menu bar icon needs PyObjC (AppKit); without it the launcher opens the browser."""
    if sys.platform != "darwin":
        return False
    try:
        import AppKit  # noqa: F401
        from PyObjCTools import AppHelper  # noqa: F401
    except Exception:  # noqa: BLE001 - not only ImportError: PyObjC can fail in other ways as it loads
        return False
    return True


def window_available() -> bool:
    """WKWebView is part of every macOS; the window needs pywebview on top of PyObjC."""
    if not tray_available():
        return False
    try:
        import webview  # noqa: F401
    except Exception:  # noqa: BLE001 - not only ImportError: a missing system library fails in other ways
        return False
    return True


# ---------------- start at login ----------------


def login_agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LOGIN_LABEL}.plist"


def login_plist() -> dict:
    """What launchd runs at login: `open` starts the app through LaunchServices, in the background,
    with only the menu bar icon. By its bundle id, not its path: the app may have been ticked while it
    ran from the .dmg or a Gatekeeper copy (AppTranslocation), or be moved to Applications later."""
    return {
        "Label": LOGIN_LABEL,
        "RunAtLoad": True,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "ProgramArguments": ["/usr/bin/open", "-g", "-b", LOGIN_LABEL, "--args", "--tray"],
    }


def autostart_on() -> bool:
    return login_agent().is_file()


def set_autostart(on: bool, install: Path | None = None) -> None:
    """Write or remove the LaunchAgent; launchd reads it at the next login. (`install` as in the
    Windows module, which writes its path into the Run key; the Mac one needs no path.)"""
    agent = login_agent()
    if on:
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_bytes(plistlib.dumps(login_plist()))
    else:
        agent.unlink(missing_ok=True)


# ---------------- "show the window" from a second start ----------------
# A second start through Finder or the Dock doesn't start a second process (LaunchServices sends the
# running one "reopen" instead, see _AppDelegate). This is for the rest: `open -n`, the terminal.


def ask_running(data: Path, command: str = "show") -> bool:
    """Ask the running launcher to "show" its window or to "quit". False when nothing answers."""
    try:
        port = int(json.loads((data / "launcher.port").read_text())["port"])
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(command.encode() + b"\n")
            return s.recv(16).startswith(b"ok")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ask_running_to_show(data: Path) -> bool:
    return ask_running(data, "show")


class _ShowListener(threading.Thread):
    """Listens on 127.0.0.1 (a random port, written to DATA_DIR/launcher.port) for "show" and "quit"."""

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


class Desktop:
    """Window (pywebview) + menu bar icon. run(supervise) blocks until Quit.

    supervise(on_up, control) is launcher.supervise: it calls on_up(url) each time the app answers,
    and stops when control["stopping"] is set and the app has ended."""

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
        self.status_item: Any = None
        self.listener: _ShowListener | None = None
        self.control: dict[str, Any] = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url: str | None = None  # set once the app answers
        self.quitting = False  # Quit has begun: the app is being stopped
        self.supervisor: threading.Thread | None = None  # the thread running launcher.supervise()
        self.rc = 0  # what supervise() returned: the process's exit code
        self.screen_sizes: list[tuple[float, float]] = []  # (width, height) of each screen, read on the main thread
        self._menu_target: Any = None  # the menu bar icon's target: AppKit doesn't keep it alive
        self._stopped = False  # stop_everything() is done: AppKit may end the process
        self.prefs_file = self.data / "window.json"
        self.prefs = self._read_prefs()

    # ---- prefs: size and place ----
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

    def _on_resized(self, width: float, height: float) -> None:
        """pywebview's resized event. The size is kept as it changes: asking the window for it while
        quitting would need the main thread, which may be the one waiting. A screen-sized one is
        full screen (the green button, Ctrl+Cmd+F): not kept, or the next window would cover it all."""
        if any(width >= w and height >= h for w, h in self.screen_sizes):
            return
        if width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self.prefs.update(width=int(width), height=int(height))

    def _on_moved(self, x: float, y: float) -> None:
        self.prefs.update(x=int(x), y=int(y))

    def _place(self) -> tuple[int, int, int | None, int | None]:
        """Width, height, x, y for the new window; x/y only when they are on a screen now."""
        try:
            width = max(MIN_SIZE[0], int(self.prefs.get("width") or DEFAULT_SIZE[0]))
            height = max(MIN_SIZE[1], int(self.prefs.get("height") or DEFAULT_SIZE[1]))
        except (TypeError, ValueError):
            width, height = DEFAULT_SIZE
        x, y = self.prefs.get("x"), self.prefs.get("y")
        try:
            if x is None or y is None or not on_a_screen(int(x), int(y), width, screens()):
                return width, height, None, None
            return width, height, int(x), int(y)
        except (TypeError, ValueError):
            return width, height, None, None

    # ---- actions (from the menu bar icon, the Dock, a second start) ----
    def show(self) -> None:
        if self.window is None:
            webbrowser.open(self.url)
            return
        try:
            self.window.show()  # also brings MangaVibe to the front
        except Exception as e:  # noqa: BLE001 - the toolkit can fail in any way: said in the log
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self) -> None:
        if not self.set_up.is_set():  # the first-run page is open: nothing runs yet
            self.show()
            return
        webbrowser.open(self.url)

    def open_logs(self) -> None:
        folder = (
            self.data / "logs"
            if os.environ.get("DATA_DIR", "").strip()
            else Path.home() / "Library" / "Logs" / "MangaVibe"
        )  # launcher.log_dir()
        try:
            subprocess.run(["open", str(folder)], check=False)
        except OSError as e:
            self.log(f"Could not open the log folder: {e}")

    def toggle_autostart(self) -> None:
        try:
            set_autostart(not autostart_on(), self.install)
        except OSError as e:
            self.log(f"Could not change Start at login: {e}")

    def quit(self) -> None:
        """Quit MangaVibe: AppKit asks _AppDelegate, which stops the app before the process ends.
        Safe from any thread (and from a signal handler)."""
        from PyObjCTools import AppHelper
        import AppKit

        # NSApp is only there once AppKit has started: looked up on the main thread, when it runs
        AppHelper.callAfter(lambda: AppKit.NSApplication.sharedApplication().terminate_(None))

    def _stop_proc(self) -> None:
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()

    def stop_everything(self, wait: float = 30) -> None:
        """Stop the app the clean way and tidy up; then AppKit may end the process. Runs in a thread
        of its own (the main thread keeps the window responsive meanwhile). The process ends right
        after (no job object here to take the app along), so supervise() must be done first: a Quit
        while it was starting the app again would otherwise leave that app running, holding the port."""
        if self.quitting:
            return
        self.quitting = True
        self.log("Quitting MangaVibe")
        self._save_prefs()
        self.control["stopping"] = True
        if self.window is not None:  # gone at once; the app may take a few seconds to finish
            try:
                self.window.hide()
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        self._stop_proc()
        if self.supervisor is not None and self.supervisor is not threading.current_thread():
            self.supervisor.join(wait)  # it ends an app that started after "stopping" was set
        self._stop_proc()  # still running after all that: stop it now
        if self.listener is not None:
            self.listener.close()
        proc = self.control.get("proc")
        if proc is None or proc.poll() is not None:
            self.log("MangaVibe stopped")
        else:
            self.log("The app didn't stop; it may still be running")

    # ---- the window ----
    def setup_done(self, saved: dict) -> None:
        """The first-run page saved launcher.json: MangaVibe starts (supervise() reads it). Until it
        answers, "Open in browser" goes to the port just chosen, not the default one."""
        self.url = f"http://localhost:{saved['port']}/"
        if self.window is not None:
            self.window.load_html(LOADING)
        self.set_up.set()

    def _make_window(self, hidden: bool) -> Any:
        import webview

        width, height, x, y = self._place()
        first = self.first_run and not self.set_up.is_set()
        w = webview.create_window(
            "MangaVibe",
            html=SETUP_PAGE if first else LOADING,
            js_api=SetupApi(self) if first else None,
            width=width,
            height=height,
            x=x,
            y=y,
            min_size=MIN_SIZE,
            hidden=hidden,
            background_color="#141110",
            text_select=True,
            zoomable=True,
        )
        w.events.closing += self._on_closing
        w.events.resized += self._on_resized
        w.events.moved += self._on_moved
        w.events.loaded += self._allow_page_fullscreen
        return w

    def _allow_page_fullscreen(self, window: Any) -> None:
        """The reader's Fullscreen button: WKWebView only allows a page to go fullscreen when told
        (element fullscreen, macOS 12.3+); then the page fills the screen in its own space, Esc ends it."""
        if getattr(self, "_fullscreen_allowed", False):
            return
        self._fullscreen_allowed = True
        from PyObjCTools import AppHelper

        def allow() -> None:
            try:
                from webview.platforms.cocoa import BrowserView

                prefs = BrowserView.instances[window.uid].webview.configuration().preferences()
                if hasattr(prefs, "setElementFullscreenEnabled_"):
                    prefs.setElementFullscreenEnabled_(True)
                else:
                    prefs.setValue_forKey_(True, "fullScreenEnabled")
            except Exception as e:  # noqa: BLE001 - WebKit's private API can fail in any way: said
                self.log(f"Fullscreen will only fill the window: {e}")

        AppHelper.callAfter(allow)

    def _on_closing(self, window: Any = None) -> bool:
        """The window's close button or Cmd+W: only hidden, the server keeps running. Runs on the
        main thread, so nothing here may wait for it."""
        if self.quitting:
            return True
        self._save_prefs()
        if not self.set_up.is_set():  # closing the first-run page: nothing runs yet, so MangaVibe quits
            self.quit()
            return False
        if self.window is not None:  # always: it's the window that is closing
            threading.Thread(target=self.window.hide, daemon=True).start()
        return False  # cancel the close: the window is only hidden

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

    # ---- running ----
    def _setup_app(self) -> None:
        """On the main thread, once AppKit runs: the menu bar icon, the app's delegate (Quit, Dock
        clicks), and a timer that lets Python's signal handlers (SIGTERM) run."""
        import AppKit

        self.screen_sizes = [(w, h) for _, _, w, h in screens()]
        try:
            app = AppKit.NSApp()
            self._delegate = _AppDelegate.alloc().initWithDesktop_(self)
            app.setDelegate_(self._delegate)
            # AppKit's loop runs no Python code by itself, and Python only runs signal handlers
            # between its own lines: a tick every half second lets a SIGTERM get through
            self._tick = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                0.5, self._delegate, "tick:", None, True
            )
            self.status_item = _status_item(self)
        except Exception:  # noqa: BLE001 - AppKit can fail in any way: the app runs without the icon
            import traceback

            self.log("The menu bar icon could not be made:\n" + traceback.format_exc().rstrip())

    def run(self, supervise: Supervise) -> int:
        _name_the_app()
        import AppKit
        from PyObjCTools import AppHelper

        self.listener = _ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        signal.signal(signal.SIGTERM, lambda signum, frame: self.quit())  # logging out, kill

        def work() -> None:
            try:
                while not self.set_up.wait(0.5):  # the first-run page is still open
                    if self.quitting:
                        return
                self.rc = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        def start_supervising() -> None:
            self.supervisor = threading.Thread(target=work, daemon=True, name="supervise")
            self.supervisor.start()

        icon = self.install / "MangaVibe.icns"
        try:
            if not self.with_window:  # --browser: only the menu bar icon, on AppKit's own loop
                app = AppKit.NSApplication.sharedApplication()
                app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
                self._setup_app()
                start_supervising()
                AppHelper.runEventLoop(installInterrupt=True)
                return self.rc
            import webview

            webview.settings["ALLOW_DOWNLOADS"] = True  # Settings -> Backup downloads a file
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # AniList, MangaBaka, GitHub
            logging.getLogger("pywebview").addHandler(_WebViewLog(self.log))
            self.window = self._make_window(hidden=self.start_hidden)

            def started() -> None:
                AppHelper.callAfter(self._setup_app)  # after pywebview has set up the app
                start_supervising()

            webview.start(started, gui="cocoa", private_mode=False, icon=str(icon) if icon.is_file() else None)
            if not self.quitting:  # the window loop ended some other way
                self.stop_everything()
            return self.rc
        finally:
            self.listener.close()


# ---------------- AppKit parts (made only on a Mac) ----------------


def _name_the_app() -> None:
    """MangaVibe.app's own program (mac/stub.c) makes the app's bundle the process's, with its name.
    Started any other way (python3 desktop/launcher.py from a checkout) the process has no bundle and
    the menus would say "Python": the name is set before AppKit reads it."""
    try:
        from Foundation import NSBundle

        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "MangaVibe"
            info["CFBundleDisplayName"] = "MangaVibe"
    except Exception:  # noqa: BLE001 - only the name in the menu: it stays "Python" then
        pass


def screens() -> list[Rect]:
    """The screens as (x, y, width, height) with y from the top of the main screen (pywebview's)."""
    try:
        import AppKit

        frames = [s.frame() for s in AppKit.NSScreen.screens()]
    except Exception:  # noqa: BLE001 - no AppKit or no screens, however it fails: no screens known
        return []
    if not frames:
        return []
    top = frames[0].origin.y + frames[0].size.height
    return [(f.origin.x, top - (f.origin.y + f.size.height), f.size.width, f.size.height) for f in frames]


def on_a_screen(x: float, y: float, width: float, rects: list[Rect]) -> bool:
    """True when the window's title bar would be on one of the screens (a display may be gone).
    No screens known: True, the window goes where it was."""
    if not rects:
        return True
    px, py = x + min(width, 200) / 2, y + 10
    return any(sx <= px < sx + sw and sy <= py < sy + sh for sx, sy, sw, sh in rects)


def _menu_bar_image() -> Any:
    """The book from the app's icon as a template image: macOS colors it for the light or dark menu bar."""
    import AppKit

    def draw(rect: object) -> bool:
        AppKit.NSColor.blackColor().set()
        for x in (3.5, 9.4):  # two pages with the spine between them
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                AppKit.NSMakeRect(x, 2.5, 5.1, 13.0), 1.2, 1.2
            ).fill()
        return True

    image = AppKit.NSImage.imageWithSize_flipped_drawingHandler_((18.0, 18.0), False, draw)
    image.setTemplate_(True)
    return image


_classes: dict[str, Any] = {}


def _menu_target_class() -> Any:
    """The object the menu's items call (an Objective-C class, made once per process)."""
    if "target" in _classes:
        return _classes["target"]
    import AppKit
    import objc

    class MangaVibeMenuTarget(AppKit.NSObject):
        def initWithDesktop_(self, desktop: Desktop) -> Any:
            self = objc.super(MangaVibeMenuTarget, self).init()  # noqa: PLW0642 - PyObjC's init pattern
            if self is not None:
                self.desktop = desktop
            return self

        def openWindow_(self, sender: object) -> None:
            self.desktop.show()

        def openBrowser_(self, sender: object) -> None:
            self.desktop.open_in_browser()

        def toggleLogin_(self, sender: object) -> None:
            self.desktop.toggle_autostart()

        def openLogs_(self, sender: object) -> None:
            self.desktop.open_logs()

        def quit_(self, sender: object) -> None:
            self.desktop.quit()

        def menuNeedsUpdate_(self, menu: Any) -> None:  # NSMenuDelegate: the tick on Start at login
            item = menu.itemWithTag_(1)
            if item is not None:
                item.setState_(AppKit.NSControlStateValueOn if autostart_on() else AppKit.NSControlStateValueOff)

    _classes["target"] = MangaVibeMenuTarget
    return MangaVibeMenuTarget


def _status_item(desktop: Desktop) -> Any:
    """The menu bar icon and its menu. On the main thread."""
    import AppKit

    item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSSquareStatusItemLength)
    item.setBehavior_(0)  # the person can't drag it out of the menu bar by accident
    button = item.button()
    try:
        button.setImage_(_menu_bar_image())
    except Exception as e:  # noqa: BLE001 - a picture AppKit won't take, however: the icon says MV
        desktop.log(f"The menu bar icon has no picture ({e}), so it says MV")
        button.setTitle_("MV")
    button.setToolTip_("MangaVibe")
    target = _menu_target_class().alloc().initWithDesktop_(desktop)
    menu = AppKit.NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)
    for title, action, tag in (
        ("Open MangaVibe", "openWindow:", 0),
        ("Open in browser", "openBrowser:", 0),
        (None, None, 0),
        ("Start at login", "toggleLogin:", 1),
        ("Open log folder", "openLogs:", 0),
        (None, None, 0),
        ("Quit MangaVibe", "quit:", 0),
    ):
        if title is None:
            menu.addItem_(AppKit.NSMenuItem.separatorItem())
            continue
        entry = menu.addItemWithTitle_action_keyEquivalent_(title, action, "")
        entry.setTarget_(target)
        entry.setTag_(tag)
    if desktop.window is None:  # --browser: no window to open
        menu.itemAtIndex_(0).setHidden_(True)
    menu.setDelegate_(target)
    item.setMenu_(menu)
    desktop._menu_target = target  # AppKit doesn't keep the target alive
    return item


def _app_delegate_class() -> Any:
    if "delegate" in _classes:
        return _classes["delegate"]
    import AppKit
    import objc

    class MangaVibeAppDelegate(AppKit.NSObject):
        def initWithDesktop_(self, desktop: Desktop) -> Any:
            self = objc.super(MangaVibeAppDelegate, self).init()  # noqa: PLW0642 - PyObjC's init pattern
            if self is not None:
                self.desktop = desktop
            return self

        def applicationShouldTerminate_(self, app: Any) -> int:
            """Cmd+Q, Quit in the Dock or the menu bar icon, logging out: stop the app first (in a
            thread), then tell AppKit it may end the process. AppKit then exits with 0, so when the
            app ended with an error (supervise() gave up) the process ends with that code itself."""
            if self.desktop.quitting and self.desktop._stopped:
                return AppKit.NSTerminateNow

            def stop() -> None:
                try:
                    self.desktop.stop_everything()
                finally:
                    self.desktop._stopped = True
                    if self.desktop.rc:
                        os._exit(self.desktop.rc)
                    from PyObjCTools import AppHelper

                    AppHelper.callAfter(app.replyToApplicationShouldTerminate_, True)

            if not self.desktop.quitting:
                threading.Thread(target=stop, daemon=True, name="quit").start()
            return AppKit.NSTerminateLater

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app: object, visible: bool) -> bool:
            """The Dock icon clicked, or the app opened again in Finder: show the window."""
            self.desktop.show()
            return True

        def applicationSupportsSecureRestorableState_(self, app: object) -> bool:
            return True

        def tick_(self, timer: object) -> None:
            pass  # see Desktop._setup_app

    _classes["delegate"] = MangaVibeAppDelegate
    return MangaVibeAppDelegate


class _AppDelegateProxy:
    """_AppDelegate.alloc() without making the Objective-C class at import (this file loads anywhere)."""

    def alloc(self) -> Any:
        return _app_delegate_class().alloc()


_AppDelegate = _AppDelegateProxy()


class _WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (a Mac app has no console)."""

    def __init__(self, log: Log) -> None:
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage().strip()
        except Exception:  # noqa: BLE001 - a record whose arguments don't format: left out
            return
        self.log("pywebview: " + (text.splitlines()[0][:300] if text else "(empty)"))
