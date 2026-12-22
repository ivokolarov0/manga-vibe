"""The MangaVibe window and menu bar icon of the Mac app (issue #375 step 3). launcher.py loads it on
a Mac (its desktop_module()); mac/make-app.py puts it in MangaVibe.app/Contents/Resources. What it has
in common with the Windows and Linux ones is in shared.py.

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

import os
import plistlib
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import shared
from shared import Rect, Supervise
from shared import ask_running, ask_running_to_show  # noqa: F401 - launcher.py asks this module for them

LOGIN_LABEL = "io.github.ivokolarov0.mangavibe"  # the LaunchAgent; the same as the app's bundle id
NO_TRAY = "pywebview or PyObjC can't be loaded"  # launcher.py logs it when tray_available() is False
HAS_FIRST_RUN = True  # there's no installer wizard: the window asks for the settings (shared.SetupApi)


class SetupApi(shared.SetupApi):
    this = "this Mac"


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


# ---------------- the app ----------------
# A second start through Finder or the Dock doesn't start a second process (LaunchServices sends the
# running one "reopen" instead, see _AppDelegate). shared.ShowListener is for the rest: `open -n`, the terminal.


class Desktop(shared.DesktopBase):
    """Window (pywebview) + menu bar icon. run(supervise) blocks until Quit."""

    setup_page = shared.setup_page("this Mac", "macOS may ask whether to accept incoming connections")
    setup_api = SetupApi
    status_item: Any = None
    _menu_target: Any = None  # the menu bar icon's target: AppKit doesn't keep it alive
    _stopped = False  # stop_everything() is done: AppKit may end the process

    # ---- actions (from the menu bar icon, the Dock, a second start) ----
    def _bring_up(self) -> None:
        self.window.show()  # also brings MangaVibe to the front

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

    def stop_everything(self, wait: float = 30) -> None:
        """Stop the app the clean way and tidy up; then AppKit may end the process. Runs in a thread
        of its own (the main thread keeps the window responsive meanwhile)."""
        if self.quitting:
            return
        self.quitting = True
        self._begin_quit()
        if self._stop_server(wait):
            self.log("MangaVibe stopped")
        else:
            self.log("The app didn't stop; it may still be running")

    # ---- the window ----
    def _make_window(self, hidden: bool) -> Any:
        w = self._new_window(hidden)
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
        self._hide_soon()
        return False  # cancel the close: the window is only hidden

    # ---- running ----
    def _setup_app(self) -> None:
        """On the main thread, once AppKit runs: the menu bar icon, the app's delegate (Quit, Dock
        clicks), and a timer that lets Python's signal handlers (SIGTERM) run."""
        import AppKit

        self.screen_rects = screens()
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

        self.listener = shared.ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        signal.signal(signal.SIGTERM, lambda signum, frame: self.quit())  # logging out, kill
        icon = self.install / "MangaVibe.icns"
        try:
            if not self.with_window:  # --browser: only the menu bar icon, on AppKit's own loop
                app = AppKit.NSApplication.sharedApplication()
                app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
                self._setup_app()
                self._start_supervising(supervise)
                AppHelper.runEventLoop(installInterrupt=True)
                return self.rc
            import webview

            shared.prepare_webview(shared.WebViewLog(self.log))
            self.screen_rects = screens()
            self.window = self._make_window(hidden=self.start_hidden)

            def started() -> None:
                AppHelper.callAfter(self._setup_app)  # after pywebview has set up the app
                self._start_supervising(supervise)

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
