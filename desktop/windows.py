"""The MangaVibe window and tray icon of the Windows app (issue #365 step 3). launcher.py loads it
on Windows (its DESKTOP_MODULES); the Mac and Linux apps have their own module next to it, and what
the three have in common is in shared.py.

The window is pywebview on WebView2, the Chromium engine that comes with Windows 10/11, so no
browser is shipped. The tray icon is pystray. Closing the window only hides it: the server keeps
running for phones and other browsers until Quit in the tray menu.

Threads: pywebview's loop must own the main thread; the launcher's supervise() (which starts and
restarts the app) runs in its own thread, and so does the tray's message loop.

When pywebview or WebView2 is missing, the tray opens MangaVibe in the default browser instead, and
without pystray the launcher runs as before (see launcher.run()).
"""

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import shared
from shared import Log, Supervise
from shared import ask_running, ask_running_to_show  # noqa: F401 - launcher.py asks this module for them

APP_ID = "MangaVibe.App"  # the taskbar groups the window under this, with its own icon (not Python's)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WEBVIEW2_ID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"  # the WebView2 Runtime in EdgeUpdate's list
NO_WINDOW = "WebView2 isn't installed"  # launcher.py's log line when window_available() is False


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


# ---------------- the app ----------------


class Desktop(shared.DesktopBase):
    """Window (if WebView2 is there) + tray icon. run(supervise) blocks until Quit. The installer asks for
    the settings, so there is no first-run page."""

    def __init__(
        self, install: Path, data: Path, url: str, log: Log, start_hidden: bool = False, with_window: bool = True
    ) -> None:
        super().__init__(install, data, url, log, start_hidden, with_window)
        self.discarded: set[int] = set()  # ids of windows replaced after WebView2 failed: they may close
        self.maximized = False

    # ---- size and place: the window is asked for them ----
    def _remember_place(self) -> None:
        w = self.window
        if w is None:
            return
        try:
            self.prefs["maximized"] = self.maximized
            if not self.maximized and w.width >= shared.MIN_SIZE[0] and w.height >= shared.MIN_SIZE[1]:
                self.prefs.update(width=w.width, height=w.height, x=w.x, y=w.y)
        except Exception:  # noqa: BLE001 - a window already gone, however: the last size is kept
            pass
        self._save_prefs()

    def _on_a_screen(self, x: int, y: int, width: int) -> bool:
        return _on_a_screen(x, y, width)

    # ---- actions (from the tray, the window, a second start) ----
    def _bring_up(self) -> None:
        self.window.show()
        if self.maximized:
            self.window.maximize()
        else:
            self.window.restore()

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
        self._begin_quit()
        self._stop_proc()  # an app started after this ends with the launcher (its job object)
        self._close_window_and_icon()

    # ---- the window ----
    def _make_window(self, hidden: bool) -> Any:
        w = self._new_window(hidden, self.maximized)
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
        self._hide_soon()
        self._tell_about_tray()
        return False  # cancel the close: the window is only hidden

    def _on_maximized(self) -> None:
        self.maximized = True

    def _on_restored(self) -> None:
        self.maximized = False

    # ---- running ----
    def _tray(self) -> Any:
        picture = self.install / "mangavibe.ico"
        return self._tray_icon(
            "MangaVibe", picture, "Start with Windows", autostart_on, self.toggle_autostart, self.open_logs
        )

    def run(self, supervise: Supervise) -> int:
        _set_app_id()

        def quit_soon() -> None:  # quit() waits for the app: not on the listener's thread
            threading.Thread(target=self.quit, daemon=True).start()

        self.listener = shared.ShowListener(self.data, self.show, quit_soon)
        self.listener.start()
        self.icon = self._tray()
        try:
            if not self.with_window:  # the tray's loop owns the main thread until Quit

                def setup(icon: Any) -> None:
                    icon.visible = True
                    self._start_supervising(supervise)

                self.icon.run(setup)
                return self.rc
            import webview

            failures = _WebViewLog(self.log)
            shared.prepare_webview(failures)
            self.maximized = bool(self.prefs.get("maximized"))
            self.window = self._make_window(hidden=self.start_hidden)
            self.icon.run_detached()

            def started() -> None:
                self._start_supervising(supervise)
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
            return self.rc
        finally:
            self.listener.close()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                    pass


class _WebViewLog(shared.WebViewLog):
    """`failed` is set when WebView2 couldn't start in a window."""

    def __init__(self, log: Log) -> None:
        super().__init__(log)
        self.failed = threading.Event()

    def said(self, text: str) -> None:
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
