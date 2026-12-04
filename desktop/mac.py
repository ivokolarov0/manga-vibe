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
from pathlib import Path

LOGIN_LABEL = "io.github.ivokolarov0.mangavibe"  # the LaunchAgent; the same as the app's bundle id
NO_TRAY = "pywebview or PyObjC can't be loaded"  # launcher.py logs it when tray_available() is False
MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""


def tray_available():
    """The menu bar icon needs PyObjC (AppKit); without it the launcher opens the browser."""
    if sys.platform != "darwin":
        return False
    try:
        import AppKit  # noqa: F401
        from PyObjCTools import AppHelper  # noqa: F401
    except Exception:
        return False
    return True


def window_available():
    """WKWebView is part of every macOS; the window needs pywebview on top of PyObjC."""
    if not tray_available():
        return False
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    return True


# ---------------- start at login ----------------

def login_agent():
    return Path.home() / "Library" / "LaunchAgents" / f"{LOGIN_LABEL}.plist"


def login_plist():
    """What launchd runs at login: `open` starts the app through LaunchServices, in the background,
    with only the menu bar icon. By its bundle id, not its path: the app may have been ticked while it
    ran from the .dmg or a Gatekeeper copy (AppTranslocation), or be moved to Applications later."""
    return {"Label": LOGIN_LABEL, "RunAtLoad": True, "LimitLoadToSessionType": "Aqua",
            "ProcessType": "Interactive",
            "ProgramArguments": ["/usr/bin/open", "-g", "-b", LOGIN_LABEL, "--args", "--tray"]}


def autostart_on():
    return login_agent().is_file()


def set_autostart(on, install=None):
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

def ask_running(data, command="show"):
    """Ask the running launcher to "show" its window or to "quit". False when nothing answers."""
    try:
        port = int(json.loads((data / "launcher.port").read_text())["port"])
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(command.encode() + b"\n")
            return s.recv(16).startswith(b"ok")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ask_running_to_show(data):
    return ask_running(data, "show")


class _ShowListener(threading.Thread):
    """Listens on 127.0.0.1 (a random port, written to DATA_DIR/launcher.port) for "show" and "quit"."""

    def __init__(self, data, on_show, on_quit=None):
        super().__init__(daemon=True, name="show-listener")
        self.file = data / "launcher.port"
        self.on_show = on_show
        self.on_quit = on_quit
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.file.write_text(json.dumps({"port": self.sock.getsockname()[1], "pid": os.getpid()}))

    def run(self):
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

    def close(self):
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

    def __init__(self, install, data, url, log, start_hidden=False, with_window=True):
        self.install, self.data, self.url, self.log = Path(install), Path(data), url, log
        self.start_hidden = start_hidden
        self.with_window = with_window
        self.window = None
        self.status_item = None
        self.listener = None
        self.control = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url = None  # set once the app answers
        self.quitting = False  # Quit has begun: the app is being stopped
        self.supervisor = None  # the thread running launcher.supervise()
        self.rc = 0  # what supervise() returned: the process's exit code
        self.screen_sizes = []  # (width, height) of each screen, read on the main thread
        self.prefs_file = self.data / "window.json"
        self.prefs = self._read_prefs()

    # ---- prefs: size and place ----
    def _read_prefs(self):
        try:
            p = json.loads(self.prefs_file.read_text(encoding="utf-8"))
            return p if isinstance(p, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_prefs(self):
        try:
            self.prefs_file.write_text(json.dumps(self.prefs), encoding="utf-8")
        except OSError:
            pass

    def _on_resized(self, width, height):
        """pywebview's resized event. The size is kept as it changes: asking the window for it while
        quitting would need the main thread, which may be the one waiting. A screen-sized one is
        full screen (the green button, Ctrl+Cmd+F): not kept, or the next window would cover it all."""
        if any(width >= w and height >= h for w, h in self.screen_sizes):
            return
        if width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self.prefs.update(width=int(width), height=int(height))

    def _on_moved(self, x, y):
        self.prefs.update(x=int(x), y=int(y))

    def _place(self):
        """Width, height, x, y for the new window; x/y only when they are on a screen now."""
        try:
            width = max(MIN_SIZE[0], int(self.prefs.get("width") or DEFAULT_SIZE[0]))
            height = max(MIN_SIZE[1], int(self.prefs.get("height") or DEFAULT_SIZE[1]))
        except (TypeError, ValueError):
            width, height = DEFAULT_SIZE
        x, y = self.prefs.get("x"), self.prefs.get("y")
        try:
            if x is None or y is None or not on_a_screen(int(x), int(y), width, screens()):
                x = y = None
            else:
                x, y = int(x), int(y)
        except (TypeError, ValueError):
            x = y = None
        return width, height, x, y

    # ---- actions (from the menu bar icon, the Dock, a second start) ----
    def show(self):
        if self.window is None:
            webbrowser.open(self.url)
            return
        try:
            self.window.show()  # also brings MangaVibe to the front
        except Exception as e:
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self):
        webbrowser.open(self.url)

    def open_logs(self):
        folder = self.data / "logs" if os.environ.get("DATA_DIR", "").strip() else \
            Path.home() / "Library" / "Logs" / "MangaVibe"  # launcher.log_dir()
        try:
            subprocess.run(["open", str(folder)], check=False)
        except OSError as e:
            self.log(f"Could not open the log folder: {e}")

    def toggle_autostart(self):
        try:
            set_autostart(not autostart_on(), self.install)
        except OSError as e:
            self.log(f"Could not change Start at login: {e}")

    def quit(self):
        """Quit MangaVibe: AppKit asks _AppDelegate, which stops the app before the process ends.
        Safe from any thread (and from a signal handler)."""
        from PyObjCTools import AppHelper
        import AppKit
        # NSApp is only there once AppKit has started: looked up on the main thread, when it runs
        AppHelper.callAfter(lambda: AppKit.NSApplication.sharedApplication().terminate_(None))

    def _stop_proc(self):
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()

    def stop_everything(self, wait=30):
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
            except Exception:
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
    def _make_window(self, hidden):
        import webview
        width, height, x, y = self._place()
        w = webview.create_window(
            "MangaVibe", html=LOADING, width=width, height=height, x=x, y=y, min_size=MIN_SIZE,
            hidden=hidden, background_color="#141110", text_select=True, zoomable=True)
        w.events.closing += self._on_closing
        w.events.resized += self._on_resized
        w.events.moved += self._on_moved
        w.events.loaded += self._allow_page_fullscreen
        return w

    def _allow_page_fullscreen(self, window):
        """The reader's Fullscreen button: WKWebView only allows a page to go fullscreen when told
        (element fullscreen, macOS 12.3+); then the page fills the screen in its own space, Esc ends it."""
        if getattr(self, "_fullscreen_allowed", False):
            return
        self._fullscreen_allowed = True
        from PyObjCTools import AppHelper

        def allow():
            try:
                from webview.platforms.cocoa import BrowserView
                prefs = BrowserView.instances[window.uid].webview.configuration().preferences()
                if hasattr(prefs, "setElementFullscreenEnabled_"):
                    prefs.setElementFullscreenEnabled_(True)
                else:
                    prefs.setValue_forKey_(True, "fullScreenEnabled")
            except Exception as e:
                self.log(f"Fullscreen will only fill the window: {e}")

        AppHelper.callAfter(allow)

    def _on_closing(self, window=None):
        """The window's close button or Cmd+W: only hidden, the server keeps running. Runs on the
        main thread, so nothing here may wait for it."""
        if self.quitting:
            return True
        self._save_prefs()
        threading.Thread(target=self.window.hide, daemon=True).start()
        return False  # cancel the close: the window is only hidden

    def on_up(self, url):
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
    def _setup_app(self):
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
                0.5, self._delegate, "tick:", None, True)
            self.status_item = _status_item(self)
        except Exception:
            import traceback
            self.log("The menu bar icon could not be made:\n" + traceback.format_exc().rstrip())

    def run(self, supervise):
        _name_the_app()
        import AppKit
        from PyObjCTools import AppHelper
        self.listener = _ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        signal.signal(signal.SIGTERM, lambda signum, frame: self.quit())  # logging out, kill

        def work():
            try:
                self.rc = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        def start_supervising():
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

            def started():
                AppHelper.callAfter(self._setup_app)  # after pywebview has set up the app
                start_supervising()

            webview.start(started, gui="cocoa", private_mode=False,
                          icon=str(icon) if icon.is_file() else None)
            if not self.quitting:  # the window loop ended some other way
                self.stop_everything()
            return self.rc
        finally:
            self.listener.close()


# ---------------- AppKit parts (made only on a Mac) ----------------

def _name_the_app():
    """MangaVibe.app's own program (mac/stub.c) makes the app's bundle the process's, with its name.
    Started any other way (python3 desktop/launcher.py from a checkout) the process has no bundle and
    the menus would say "Python": the name is set before AppKit reads it."""
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "MangaVibe"
            info["CFBundleDisplayName"] = "MangaVibe"
    except Exception:
        pass


def screens():
    """The screens as (x, y, width, height) with y from the top of the main screen (pywebview's)."""
    try:
        import AppKit
        frames = [s.frame() for s in AppKit.NSScreen.screens()]
    except Exception:
        return []
    if not frames:
        return []
    top = frames[0].origin.y + frames[0].size.height
    return [(f.origin.x, top - (f.origin.y + f.size.height), f.size.width, f.size.height) for f in frames]


def on_a_screen(x, y, width, rects):
    """True when the window's title bar would be on one of the screens (a display may be gone).
    No screens known: True, the window goes where it was."""
    if not rects:
        return True
    px, py = x + min(width, 200) / 2, y + 10
    return any(sx <= px < sx + sw and sy <= py < sy + sh for sx, sy, sw, sh in rects)


def _menu_bar_image():
    """The book from the app's icon as a template image: macOS colors it for the light or dark menu bar."""
    import AppKit

    def draw(rect):
        AppKit.NSColor.blackColor().set()
        for x in (3.5, 9.4):  # two pages with the spine between them
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                AppKit.NSMakeRect(x, 2.5, 5.1, 13.0), 1.2, 1.2).fill()
        return True

    image = AppKit.NSImage.imageWithSize_flipped_drawingHandler_((18.0, 18.0), False, draw)
    image.setTemplate_(True)
    return image


_classes = {}


def _menu_target_class():
    """The object the menu's items call (an Objective-C class, made once per process)."""
    if "target" in _classes:
        return _classes["target"]
    import AppKit
    import objc

    class MangaVibeMenuTarget(AppKit.NSObject):
        def initWithDesktop_(self, desktop):
            self = objc.super(MangaVibeMenuTarget, self).init()
            if self is not None:
                self.desktop = desktop
            return self

        def openWindow_(self, sender):
            self.desktop.show()

        def openBrowser_(self, sender):
            self.desktop.open_in_browser()

        def toggleLogin_(self, sender):
            self.desktop.toggle_autostart()

        def openLogs_(self, sender):
            self.desktop.open_logs()

        def quit_(self, sender):
            self.desktop.quit()

        def menuNeedsUpdate_(self, menu):  # NSMenuDelegate: the tick on Start at login
            item = menu.itemWithTag_(1)
            if item is not None:
                item.setState_(AppKit.NSControlStateValueOn if autostart_on() else AppKit.NSControlStateValueOff)

    _classes["target"] = MangaVibeMenuTarget
    return MangaVibeMenuTarget


def _status_item(desktop):
    """The menu bar icon and its menu. On the main thread."""
    import AppKit
    item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSSquareStatusItemLength)
    item.setBehavior_(0)  # the person can't drag it out of the menu bar by accident
    button = item.button()
    try:
        button.setImage_(_menu_bar_image())
    except Exception as e:
        desktop.log(f"The menu bar icon has no picture ({e}), so it says MV")
        button.setTitle_("MV")
    button.setToolTip_("MangaVibe")
    target = _menu_target_class().alloc().initWithDesktop_(desktop)
    menu = AppKit.NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)
    for title, action, tag in (("Open MangaVibe", "openWindow:", 0), ("Open in browser", "openBrowser:", 0),
                               (None, None, 0), ("Start at login", "toggleLogin:", 1),
                               ("Open log folder", "openLogs:", 0), (None, None, 0),
                               ("Quit MangaVibe", "quit:", 0)):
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


def _app_delegate_class():
    if "delegate" in _classes:
        return _classes["delegate"]
    import AppKit
    import objc

    class MangaVibeAppDelegate(AppKit.NSObject):
        def initWithDesktop_(self, desktop):
            self = objc.super(MangaVibeAppDelegate, self).init()
            if self is not None:
                self.desktop = desktop
            return self

        def applicationShouldTerminate_(self, app):
            """Cmd+Q, Quit in the Dock or the menu bar icon, logging out: stop the app first (in a
            thread), then tell AppKit it may end the process. AppKit then exits with 0, so when the
            app ended with an error (supervise() gave up) the process ends with that code itself."""
            if self.desktop.quitting and getattr(self.desktop, "_stopped", False):
                return AppKit.NSTerminateNow

            def stop():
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

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
            """The Dock icon clicked, or the app opened again in Finder: show the window."""
            self.desktop.show()
            return True

        def applicationSupportsSecureRestorableState_(self, app):
            return True

        def tick_(self, timer):
            pass  # see Desktop._setup_app

    _classes["delegate"] = MangaVibeAppDelegate
    return MangaVibeAppDelegate


class _AppDelegateProxy:
    """_AppDelegate.alloc() without making the Objective-C class at import (this file loads anywhere)."""

    def alloc(self):
        return _app_delegate_class().alloc()


_AppDelegate = _AppDelegateProxy()


class _WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (a Mac app has no console)."""

    def __init__(self, log):
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record):
        try:
            text = record.getMessage().strip()
        except Exception:
            return
        self.log("pywebview: " + (text.splitlines()[0][:300] if text else "(empty)"))
