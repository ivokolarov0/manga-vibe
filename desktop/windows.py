"""The MangaVibe window and tray icon of the Windows app (issue #365 step 3). launcher.py loads it
on Windows (its DESKTOP_MODULES); the Mac and Linux apps have their own module next to it.

The window is pywebview on WebView2, the Chromium engine that comes with Windows 10/11, so no
browser is shipped. The tray icon is pystray. Closing the window only hides it: the server keeps
running for phones and other browsers until Quit in the tray menu.

Threads: pywebview's loop must own the main thread; the launcher's supervise() (which starts and
restarts the app) runs in its own thread, and so does the tray's message loop.

When pywebview or WebView2 is missing, the tray opens MangaVibe in the default browser instead, and
without pystray the launcher runs as before (see launcher.run()).
"""

import json
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

# pywebview's window and pystray's icon are Any: those packages come only with the app (not the dev venv)
type Supervise = Callable[[Callable[[str], None], dict[str, Any]], int]  # launcher.supervise, bound to its data
type Log = Callable[[str], None]

APP_ID = "MangaVibe.App"  # the taskbar groups the window under this, with its own icon (not Python's)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WEBVIEW2_ID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"  # the WebView2 Runtime in EdgeUpdate's list
NO_WINDOW = "WebView2 isn't installed"  # launcher.py's log line when window_available() is False
MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""


def tray_available() -> bool:
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
    except Exception:  # noqa: BLE001 - not only ImportError: a broken install fails in other ways
        return False
    return sys.platform == "win32"


def webview2_installed() -> bool:
    """True when the WebView2 Runtime is there (always on Windows 11; Windows 10 gets it with Edge).
    Without it pywebview would fall back to Internet Explorer's engine, which can't run MangaVibe."""
    if sys.platform != "win32":
        return False
    import winreg

    places = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_ID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_ID}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_ID}"),
    ]
    for root, key in places:
        try:
            with winreg.OpenKey(root, key) as k:
                version = winreg.QueryValueEx(k, "pv")[0]
            if version and version != "0.0.0.0":
                return True
        except OSError:
            continue
    return False


def window_available() -> bool:
    if not webview2_installed():
        return False
    try:
        import webview  # noqa: F401
    except Exception:  # noqa: BLE001 - not only ImportError: pythonnet or WebView2 fail in other ways
        return False
    return True


# ---------------- Start with Windows ----------------


def autostart_command(install: Path) -> str:
    """What Windows runs at sign-in: the app in the tray, no window."""
    pythonw = install / "python" / "pythonw.exe"
    return f'"{pythonw}" "{install / "launcher.py"}" --tray'


def autostart_on() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, "MangaVibe")[0])
    except OSError:
        return False


def set_autostart(on: bool, install: Path) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, "MangaVibe", 0, winreg.REG_SZ, autostart_command(install))
        else:
            try:
                winreg.DeleteValue(k, "MangaVibe")
            except FileNotFoundError:
                pass


# ---------------- "show the window" from a second start ----------------


def ask_running(data: Path, command: str = "show") -> bool:
    """Ask the running launcher to "show" its window (a second start) or to "quit" (the installer
    and uninstaller). False when nothing answers (no window or tray, or nothing runs)."""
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
    """Listens on 127.0.0.1 (a random port, written to DATA_DIR\\launcher.port) for "show" and "quit"."""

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
                        threading.Thread(target=self.on_quit, daemon=True).start()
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
    """Window (if WebView2 is there) + tray icon. run(supervise) blocks until Quit.

    supervise(on_up, control) is launcher.supervise: it calls on_up(url) each time the app answers,
    and stops when control["stopping"] is set and the app has ended."""

    def __init__(
        self, install: Path, data: Path, url: str, log: Log, start_hidden: bool = False, with_window: bool = True
    ) -> None:
        self.install, self.data, self.url, self.log = install, data, url, log
        self.start_hidden = start_hidden
        self.with_window = with_window
        self.window: Any = None
        self.icon: Any = None
        self.control: dict[str, Any] = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url: str | None = None  # set once the app answers
        self.discarded: set[int] = set()  # ids of windows replaced after WebView2 failed: they may close
        self.quitting = False
        self.maximized = False
        self.prefs_file = data / "window.json"
        self.prefs = self._read_prefs()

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
        w = self.window
        if w is None:
            return
        try:
            self.prefs["maximized"] = self.maximized
            if not self.maximized and w.width >= MIN_SIZE[0] and w.height >= MIN_SIZE[1]:
                self.prefs.update(width=w.width, height=w.height, x=w.x, y=w.y)
        except Exception:  # noqa: BLE001 - a window already gone, however: the last size is kept
            pass
        self._save_prefs()

    def _place(self) -> tuple[int, int, int | None, int | None]:
        """Width, height, x, y for the new window; x/y only when they are on a screen now."""
        width = int(self.prefs.get("width") or DEFAULT_SIZE[0])
        height = int(self.prefs.get("height") or DEFAULT_SIZE[1])
        x, y = self.prefs.get("x"), self.prefs.get("y")
        if x is None or y is None or not _on_a_screen(int(x), int(y), width):
            return width, height, None, None
        return width, height, int(x), int(y)

    # ---- actions (from the tray, the window, a second start) ----
    def show(self) -> None:
        if self.window is None:
            webbrowser.open(self.url)
            return
        try:
            self.window.show()
            if self.maximized:
                self.window.maximize()
            else:
                self.window.restore()
        except Exception as e:  # noqa: BLE001 - the toolkit can fail in any way: said in the log
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self) -> None:
        webbrowser.open(self.url)

    def open_logs(self) -> None:
        try:
            os.startfile(self.data / "logs")
        except OSError as e:
            self.log(f"Could not open the log folder: {e}")

    def toggle_autostart(self) -> None:
        try:
            set_autostart(not autostart_on(), self.install)
        except OSError as e:
            self.log(f"Could not change Start with Windows: {e}")

    def quit(self) -> None:
        """Stop the app, then the window and the tray."""
        if self.quitting:
            return
        self.quitting = True
        self.log("Quitting MangaVibe")
        self._remember_place()
        self.control["stopping"] = True
        if self.window is not None:  # gone at once; the app may take a few seconds to finish
            try:
                self.window.hide()
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        if self.icon is not None:
            self.icon.stop()

    # ---- the window ----
    def _make_window(self, hidden: bool) -> Any:
        import webview

        width, height, x, y = self._place()
        w = webview.create_window(
            "MangaVibe",
            html=LOADING,
            width=width,
            height=height,
            x=x,
            y=y,
            min_size=MIN_SIZE,
            hidden=hidden,
            maximized=self.maximized and not hidden,
            background_color="#141110",
            text_select=True,
            zoomable=True,
        )
        w.events.closing += self._on_closing
        w.events.maximized += self._on_maximized
        w.events.restored += self._on_restored
        w.events.loaded += self._follow_page_fullscreen
        return w

    def _follow_page_fullscreen(self, window: Any) -> None:
        """The reader's Fullscreen button: WebView2 only fills the window with the page and leaves the
        window to the app, so the window goes fullscreen (and back on Esc) with the page."""
        if getattr(window, "_mv_fullscreen_hooked", False) or window.native is None:
            return
        form = window.native

        def hook() -> None:
            def changed(sender: Any, args: object) -> None:
                if bool(sender.ContainsFullScreenElement) != bool(form.is_fullscreen):
                    threading.Thread(target=window.toggle_fullscreen, daemon=True).start()

            form.webview.CoreWebView2.ContainsFullScreenElementChanged += changed
            window._mv_fullscreen_hooked = True

        try:
            from System import Action  # pythonnet: WebView2 must be touched on the window's thread

            form.Invoke(Action(hook))
        except Exception as e:  # noqa: BLE001 - .NET errors come in any type: said in the log
            self.log(f"Fullscreen will only fill the window: {e}")

    def _retry_failed_window(self, failed: threading.Event, tries: int = 3, wait: float = 3) -> None:
        """WebView2 can fail to start, e.g. "resource in use" while the WebView2 of a MangaVibe that
        was just ended still holds DATA_DIR\\webview. Then the window stays empty: make a new one a
        few seconds later. After `tries` failures MangaVibe opens in the browser instead."""
        n = 0
        while not self.quitting:
            if not failed.wait(1):
                continue
            failed.clear()
            n += 1
            old = self.window
            if n > tries:
                self.log(
                    "The window's WebView2 didn't start, so MangaVibe opens in the browser. "
                    "The tray icon still has everything else."
                )
                self.window, self.loaded = None, False
                self._discard(old)
                if self.up_url:
                    self.on_up(self.up_url)
                return
            self.log(f"The window's WebView2 didn't start, trying again ({n} of {tries})")
            time.sleep(wait)
            if self.quitting:
                return
            self.window, self.loaded = self._make_window(hidden=self.start_hidden and not self.up_url), False
            self._discard(old)
            if self.up_url:
                self.on_up(self.up_url)

    def _discard(self, window: Any) -> None:
        if window is None:
            return
        self.discarded.add(id(window))
        try:
            window.destroy()
        except Exception:  # noqa: BLE001 - a window that's already going: nothing to do
            pass

    # ---- window events ----
    def _on_closing(self, window: Any = None) -> bool:
        if self.quitting or (window is not None and id(window) in self.discarded):
            return True
        self._remember_place()
        if self.window is not None:  # always: it's the window that is closing
            threading.Thread(target=self.window.hide, daemon=True).start()
        if not self.prefs.get("told_tray") and self.icon is not None:
            self.prefs["told_tray"] = True
            self._save_prefs()
            try:
                self.icon.notify(
                    "MangaVibe keeps running in the tray, so phones can still read. Quit it from the tray icon's menu.",
                    "MangaVibe",
                )
            except Exception:  # noqa: BLE001 - a notification that can't be shown: none
                pass
        return False  # cancel the close: the window is only hidden

    def _on_maximized(self) -> None:
        self.maximized = True

    def _on_restored(self) -> None:
        self.maximized = False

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
    def _tray(self) -> Any:
        import pystray
        from PIL import Image

        pic = self.install / "mangavibe.ico"
        if not pic.is_file():
            pic = self.install / "app" / "web" / "static" / "icons" / "icon-192.png"
        item = pystray.MenuItem
        menu = pystray.Menu(
            item("Open MangaVibe", lambda: self.show(), default=True),
            item("Open in browser", lambda: self.open_in_browser()),
            pystray.Menu.SEPARATOR,
            item("Start with Windows", lambda: self.toggle_autostart(), checked=lambda _: autostart_on()),
            item("Open log folder", lambda: self.open_logs()),
            pystray.Menu.SEPARATOR,
            item("Quit MangaVibe", lambda: self.quit()),
        )
        return pystray.Icon("MangaVibe", Image.open(pic), "MangaVibe", menu)

    def run(self, supervise: Supervise) -> int:
        _set_app_id()
        result = {"rc": 0}
        listener = _ShowListener(self.data, self.show, self.quit)
        listener.start()
        self.icon = self._tray()

        def work() -> None:
            try:
                result["rc"] = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        try:
            if not self.with_window:  # the tray's loop owns the main thread until Quit

                def setup(icon: Any) -> None:
                    icon.visible = True
                    threading.Thread(target=work, daemon=True, name="supervise").start()

                self.icon.run(setup)
                return result["rc"]
            import webview

            webview.settings["ALLOW_DOWNLOADS"] = True  # Settings -> Backup downloads a file
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # AniList, MangaBaka, GitHub
            failures = _WebViewLog(self.log)
            logging.getLogger("pywebview").addHandler(failures)
            self.maximized = bool(self.prefs.get("maximized"))
            self.window = self._make_window(hidden=self.start_hidden)
            self.icon.run_detached()

            def started() -> None:
                threading.Thread(target=work, daemon=True, name="supervise").start()
                threading.Thread(
                    target=self._retry_failed_window, args=(failures.failed,), daemon=True, name="webview-watch"
                ).start()

            ico = self.install / "mangavibe.ico"
            webview.start(
                started,
                gui="edgechromium",
                private_mode=False,
                storage_path=str(self.data / "webview"),
                icon=str(ico) if ico.is_file() else None,
            )
            if not self.quitting:  # the window loop ended some other way (e.g. Windows signs out)
                self.quit()
            return result["rc"]
        finally:
            listener.close()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                    pass


class _WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (pythonw.exe has no console), and
    `failed` is set when WebView2 couldn't start in a window."""

    def __init__(self, log: Log) -> None:
        super().__init__(logging.WARNING)
        self.log = log
        self.failed = threading.Event()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
        except Exception:  # noqa: BLE001 - a record whose arguments don't format: left out
            return
        self.log("pywebview: " + text.strip().splitlines()[0][:300] if text.strip() else "pywebview: (empty)")
        if "WebView2 initialization failed" in text:
            self.failed.set()


def _set_app_id() -> None:
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001 - only the taskbar grouping: it groups as Python then
        pass


def _on_a_screen(x: int, y: int, width: int) -> bool:
    """True when the window's title bar would be on one of the screens (a monitor may be gone)."""
    try:
        import ctypes
        from ctypes import wintypes

        point = wintypes.POINT(x + min(width, 200) // 2, y + 10)
        return bool(ctypes.windll.user32.MonitorFromPoint(point, 0))  # 0: MONITOR_DEFAULTTONULL
    except Exception:  # noqa: BLE001 - can't ask Windows, however it fails: take the place as it is
        return True


def ico_from_png(png: Path, ico: Path) -> None:
    """Make the window and tray icon (.ico, several sizes) from the app's PNG icon."""
    from PIL import Image

    Image.open(png).save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":  # make-folder.py: python windows.py --ico <png> <ico>
    if len(sys.argv) == 4 and sys.argv[1] == "--ico":
        ico_from_png(Path(sys.argv[2]), Path(sys.argv[3]))
