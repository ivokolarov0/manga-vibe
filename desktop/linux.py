"""The MangaVibe window and tray icon of the Linux app (issue #376 step 2). launcher.py loads it on
Linux (its desktop_module()); linux/make-app.py puts it in the app's folder. What it has in common with
the Windows and Mac ones is in shared.py.

Nothing of GTK is shipped: the window is pywebview on the system's WebKitGTK, the tray icon is
pystray's AppIndicator backend (a StatusNotifierItem: KDE, Cinnamon, XFCE, Budgie and others show
it; GNOME only with the AppIndicator extension). PyGObject, which both need, is built for the app's
own Python (linux/make-app.py) and loads the system's GTK, WebKitGTK and AppIndicator libraries.
Whatever the system lacks is left out quietly:
- no WebKitGTK (or its GObject data, gir1.2-webkit2-4.1 on Debian/Ubuntu): MangaVibe opens in the
  browser, and the tray icon has everything else;
- no tray (no AppIndicator library, or a desktop that shows no tray icons): closing the window
  quits MangaVibe, as most Linux apps do;
- neither, or no desktop at all (DISPLAY/WAYLAND_DISPLAY): tray_available() is False and the launcher
  opens the browser and runs until it is ended.

Threads: GTK's loop owns the main thread (pywebview's, or pystray's when there is no window); the
launcher's supervise() runs in its own thread. pywebview and pystray hand their calls to GTK's loop
themselves. Quit (the tray, a closed window without a tray, logging out, SIGTERM, Ctrl+C) stops the
app the clean way first and waits for supervise(): there is no job object here to take it along.

Start at login is ~/.config/autostart/mangavibe.desktop, which runs MangaVibe with --tray. The
applications menu entry (~/.local/share/applications/mangavibe.desktop) is written by the tarball's
install.sh, or by the first-run page when MangaVibe runs from an AppImage (step 3).
"""

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import shared
from shared import Log, Rect, Supervise
from shared import ask_running, ask_running_to_show  # noqa: F401 - launcher.py asks this module for them

APP_ID = "mangavibe"  # the window's WM_CLASS / Wayland app id: the menu entry's StartupWMClass
NO_TRAY = "No window or tray icon on this desktop (GTK, WebKitGTK or AppIndicator is missing)"
NO_WINDOW = "WebKitGTK isn't installed"  # launcher.py's log line when window_available() is False
EXIT_WAIT = 10  # seconds after Quit has stopped everything: then the process is ended anyway
WATCHER = "org.kde.StatusNotifierWatcher"  # what shows tray icons (the "host"), on the session bus
HAS_FIRST_RUN = True  # there's no installer wizard: the window asks for the settings (shared.SetupApi)


class SetupApi(shared.SetupApi):
    """From an AppImage, the first-run page also offers the applications menu entry."""

    def defaults(self) -> dict:
        appimage = os.environ.get("APPIMAGE", "").strip()
        return {**super().defaults(), "offer_menu": bool(appimage) and not menu_entry_file().exists()}

    def _also(self, answers: dict) -> str:
        if not answers.get("menu"):
            return ""
        try:
            add_to_menu(self._desktop.install)
        except OSError as e:
            self._desktop.log(f"MangaVibe couldn't be added to the applications menu: {e}")
            return ""
        return ", added to the menu"


# ---------------- what this desktop has ----------------


def _has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


_said: set[str] = set()
GIREPOSITORY = "libgirepository-1.0.so.1"
# where distributions keep the GObject data (typelibs) of GTK, WebKitGTK and AppIndicator
TYPELIB_DIRS = (
    "/usr/lib64/girepository-1.0",
    "/usr/lib/x86_64-linux-gnu/girepository-1.0",
    "/usr/lib/aarch64-linux-gnu/girepository-1.0",
    "/usr/lib/girepository-1.0",
)


def load_girepository(cdll: Callable[[str], object] | None = None, fallback: Path | str | None = None) -> str | None:
    """Before PyGObject loads: GObject introspection's library from the system if it has one (it
    matches the system's GLib), else the copy linux/make-app.py keeps in gi/fallback. The newest
    systems (Ubuntu 26.04) only have GLib's girepository-2.0 unless something asks for 1.0. The
    copy looks for the system's typelibs where it was built: GI_TYPELIB_PATH tells it the others.
    Returns which was loaded: "system", "fallback" or None."""
    import ctypes

    cdll = cdll or (lambda path: ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL))
    try:
        cdll(GIREPOSITORY)
        return "system"
    except OSError:
        pass
    if fallback is None:
        import importlib.util

        spec = importlib.util.find_spec("gi")
        if spec is None or not spec.submodule_search_locations:
            return None
        fallback = Path(next(iter(spec.submodule_search_locations))) / "fallback" / GIREPOSITORY
    if not Path(fallback).is_file():
        return None
    if not os.environ.get("GI_TYPELIB_PATH"):
        found = [d for d in TYPELIB_DIRS if Path(d).is_dir()]
        if found:
            os.environ["GI_TYPELIB_PATH"] = ":".join(found)
    try:
        cdll(str(fallback))  # loaded under its name, so PyGObject's _gi uses it
        return "fallback"
    except OSError:
        return None


def _require(namespace: str, *versions: str) -> str | None:
    """The first of `versions` of a GObject library the system has, or None (nothing is loaded)."""
    try:
        if "girepository" not in _said:
            _said.add("girepository")
            load_girepository()
        import gi
    except Exception as e:  # noqa: BLE001 - e.g. GLib older than 2.64 (RHEL 8): said once, in the log's stderr
        if "gi" not in _said:
            _said.add("gi")
            print(f"PyGObject can't be loaded, so there is no window or tray icon: {e}", file=sys.stderr)
        return None
    for version in versions:
        try:
            gi.require_version(namespace, version)
            return version
        except ValueError:
            continue
    return None


def _gtk() -> bool:
    """True when GTK 3 can be used: PyGObject, GTK and a desktop to show it on."""
    if (
        not sys.platform.startswith("linux")
        or not _has_display()
        or not _require("Gtk", "3.0")
        or not _require("Gdk", "3.0")
    ):
        return False
    try:
        from gi.repository import Gdk, GLib, Gtk

        # before GTK starts: the window's class (WM_CLASS, the Wayland app id) is the menu entry's
        # StartupWMClass, so the dock shows MangaVibe's icon and name, not "Launcher.py"
        if GLib.get_prgname() != APP_ID:  # once: GLib warns when the name is set again
            GLib.set_prgname(APP_ID)
            GLib.set_application_name("MangaVibe")
            Gdk.set_program_class("MangaVibe")
        ok = Gtk.init_check()  # (ok, argv) in older PyGObject
        return bool(ok[0] if isinstance(ok, tuple) else ok)
    except Exception:  # noqa: BLE001 - no display, or a GTK that won't start: no window
        return False


def window_available() -> bool:
    """pywebview's GTK window needs WebKitGTK 4.1 (or 4.0) with its GObject data."""
    if not _gtk() or not _require("WebKit2", "4.1", "4.0"):
        return False
    try:
        import webview  # noqa: F401
    except Exception:  # noqa: BLE001 - not only ImportError: a missing system library fails in other ways
        return False
    return True


def indicator_available() -> bool:
    """A tray icon can be shown: an AppIndicator library and something on the desktop that shows
    them (without that host the icon would be there, but nowhere to be seen or clicked)."""
    if not _gtk() or not (_require("AyatanaAppIndicator3", "0.1") or _require("AppIndicator3", "0.1")):
        return False
    try:
        import pystray  # noqa: F401
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        found = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (WATCHER,)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return bool(found.unpack()[0])
    except Exception:  # noqa: BLE001 - no session bus or no tray watcher, whatever D-Bus says: no tray
        return False


def tray_available() -> bool:
    """launcher.py asks this: True when there is a window or a tray icon to show (it then hands
    everything to Desktop); False and it opens the browser instead."""
    return window_available() or indicator_available()


# ---------------- the applications menu (install.sh, the AppImage's first run) ----------------


def _xdg(name: str, default: str) -> Path:
    base = os.environ.get(name, "").strip()  # a relative one is invalid (XDG spec): ignored
    return Path(base) if base and Path(base).is_absolute() else Path.home() / default


def _config_home() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def menu_entry_file() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "applications" / "mangavibe.desktop"


def menu_icon_file() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "icons" / "hicolor" / "512x512" / "apps" / f"{APP_ID}.png"


def menu_entry(install: Path | str) -> str:
    """The applications menu's entry: MangaVibe with its icon, grouped with its window in the dock
    (StartupWMClass is the window's class, see _gtk())."""
    return (
        "[Desktop Entry]\nType=Application\nName=MangaVibe\nGenericName=Manga reader\n"
        "Comment=Read your manga and comics library\n"
        f"Exec={_exec_quote(program(install))}\nIcon={APP_ID}\nTerminal=false\n"
        "Categories=Graphics;Viewer;\nKeywords=manga;comics;cbz;cbr;reader;library;\n"
        f"StartupWMClass={APP_ID}\nX-MangaVibe-Program={program(install)}\n"
    )


def add_to_menu(install: Path | str) -> None:
    """Write the menu entry and its icon (for this user: ~/.local/share), then tell the menu."""
    icon = Path(install) / "mangavibe.png"
    target = menu_icon_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    if icon.is_file():
        target.write_bytes(icon.read_bytes())
    f = menu_entry_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(menu_entry(install), encoding="utf-8")
    try:  # most menus notice by themselves; this makes sure where the tool is there
        subprocess.run(["update-desktop-database", str(f.parent)], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def entry_program(f: Path) -> str | None:
    """What a menu or autostart entry MangaVibe wrote starts (its X-MangaVibe-Program= line), or
    None: no such file, or an entry someone wrote by hand."""
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    return next((line.split("=", 1)[1] for line in lines if line.startswith("X-MangaVibe-Program=")), None)


def remove_from_menu(install: Path | str) -> None:
    """install.sh --uninstall: the menu and autostart entries of this install (not an AppImage's, nor
    ones written by hand), and the icon with the menu entry."""
    mine = program(install)
    if entry_program(menu_entry_file()) == mine:
        menu_entry_file().unlink(missing_ok=True)
        menu_icon_file().unlink(missing_ok=True)
    if entry_program(autostart_file()) == mine:
        autostart_file().unlink(missing_ok=True)


def _moved_appimage(old: str | None, new: str) -> bool:
    """An entry that ran an AppImage which isn't there any more, or another AppImage: the one
    running now takes it over. An entry of an installed folder that is still there is left alone."""
    if not old or old == new:
        return False
    return old.lower().endswith(".appimage") or not Path(old).exists()


def refresh_menu_entry(install: Path | str) -> bool:
    """An AppImage that was moved: its menu entry (and the autostart one) still name the old path.
    Each start from an AppImage writes them again, when they are MangaVibe's and ran an AppImage."""
    if not os.environ.get("APPIMAGE", "").strip():
        return False
    changed = False
    for f, make in ((menu_entry_file(), menu_entry), (autostart_file(), autostart_entry)):
        if _moved_appimage(entry_program(f), program(install)):
            f.write_text(make(install), encoding="utf-8")
            changed = True
    return changed


# ---------------- start at login ----------------


def autostart_file() -> Path:
    return _config_home() / "autostart" / "mangavibe.desktop"


def program(install: Path | str) -> str:
    """What starts MangaVibe: the AppImage itself when it runs from one (its folder is a different
    temporary mount each time), else the folder's mangavibe."""
    appimage = os.environ.get("APPIMAGE", "").strip()
    return appimage if appimage else str(Path(install) / "mangavibe")


def autostart_entry(install: Path | str) -> str:
    """The desktop entry that starts MangaVibe at login, in the tray (no window). Its icon: the
    folder's, except from an AppImage (mounted somewhere else each time), whose menu entry installs
    the icon under the name mangavibe."""
    icon = Path(install) / "mangavibe.png"
    appimage = os.environ.get("APPIMAGE", "").strip()
    icon = icon if icon.is_file() and not appimage and not menu_icon_file().is_file() else APP_ID
    return (
        "[Desktop Entry]\nType=Application\nName=MangaVibe\nComment=Your manga library\n"
        f"Exec={_exec_quote(program(install))} --tray\nIcon={icon}\n"
        f"Terminal=false\nX-GNOME-Autostart-enabled=true\nX-MangaVibe-Program={program(install)}\n"
    )


def _exec_quote(path: str) -> str:
    """A path for a desktop entry's Exec=, as the spec has it: in double quotes with \\ " ` $
    backslashed, then the value's own escaping on top (each backslash doubled, so a literal one
    becomes four) and % doubled (it starts a field code)."""
    if all(c.isalnum() or c in "/._-+" for c in path):
        return path
    quoted = '"' + "".join("\\" + c if c in '\\"`$' else c for c in path) + '"'
    return quoted.replace("\\", "\\\\").replace("%", "%%")


def autostart_on() -> bool:
    return autostart_file().is_file()


def set_autostart(on: bool, install: Path | str) -> None:
    f = autostart_file()
    if on:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(autostart_entry(install), encoding="utf-8")
    else:
        f.unlink(missing_ok=True)


# ---------------- the app ----------------


class Desktop(shared.DesktopBase):
    """Window (pywebview on WebKitGTK) and/or tray icon (pystray). run(supervise) blocks until Quit."""

    setup_page = shared.setup_page("this computer", "a firewall, if there is one, may need the port opened")
    setup_api = SetupApi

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
        super().__init__(install, data, url, log, start_hidden, with_window, first_run)
        self.with_tray = indicator_available()
        # hidden (--tray, "open_browser": false) only with a tray icon to bring it back: without one
        # MangaVibe would run with nothing to see or quit
        self.start_hidden = start_hidden and (self.with_tray or not with_window)
        self.maximize_on_show = False  # made hidden while it was maximized last time
        self.loop: Any = None  # GLib's loop when there is neither a window nor a tray icon (--browser)
        self.running = False  # run() has begun: the process ends when it returns

    def _on_maximized(self) -> None:
        self.prefs["maximized"] = True

    def _on_restored(self) -> None:
        self.prefs["maximized"] = False

    # ---- actions (from the tray, a second start) ----
    def _bring_up(self) -> None:
        self.window.show()
        if self.maximize_on_show:
            self.maximize_on_show = False
            self.window.maximize()
        else:
            self.window.restore()  # from minimized, and to the front

    def open_logs(self) -> None:
        folder = self.data / "logs"  # launcher.log_dir() on Linux
        try:
            subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.log(f"Could not open the log folder: {e}")

    def toggle_autostart(self) -> None:
        try:
            set_autostart(not autostart_on(), self.install)
        except OSError as e:
            self.log(f"Could not change Start at login: {e}")

    def quit(self) -> None:
        """Quit MangaVibe: the app is stopped the clean way in a thread of its own (GTK's loop keeps
        running meanwhile), then the window and the tray icon close. Safe from any thread."""
        if self.quitting:
            return
        self.quitting = True
        threading.Thread(target=self._stop_everything, daemon=True, name="quit").start()

    def _stop_everything(self, wait: float = 30) -> None:
        self._begin_quit()
        if not self._stop_server(wait):  # supervise() logs "MangaVibe stopped" otherwise
            self.log("The app didn't stop; it may still be running")
        self._close_window_and_icon()  # with the last window, pywebview ends GTK's loop
        if self.loop is not None:
            self.loop.quit()
        # The app has stopped and everything is saved: the process ends now. Once in a while GTK's
        # loop (or a thread of WebKit's or pywebview's) doesn't let it; then it is ended anyway,
        # with where it stuck in the log. (Only in run(): not under tests that call this directly.)
        if self.running:
            timer = threading.Timer(EXIT_WAIT, self._exit_anyway)
            timer.daemon = True  # a normal end doesn't wait for it
            timer.start()

    def _exit_anyway(self) -> None:
        import faulthandler

        self.log(f"MangaVibe didn't end {EXIT_WAIT} s after quitting, so it is ended now")
        if sys.__stderr__ is not None:  # None when started without a terminal
            try:
                faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        os._exit(self.rc if isinstance(self.rc, int) else 0)

    # ---- the window ----
    def _make_window(self, hidden: bool) -> Any:
        """(On Wayland the desktop places windows itself: the place is ignored there.)"""
        maximized = bool(self.prefs.get("maximized"))
        self.maximize_on_show = maximized and hidden  # a hidden window can't be made maximized
        w = self._new_window(hidden, maximized)
        w.events.resized += self._on_resized
        w.events.moved += self._on_moved
        w.events.maximized += self._on_maximized
        w.events.restored += self._on_restored
        return w

    def _on_closing(self, window: Any = None) -> bool:
        """The window's close button: hidden when there is a tray icon to bring it back (the server
        keeps running for phones and other browsers); without one MangaVibe quits."""
        if self.quitting:
            return True
        self._save_prefs()
        if not self.with_tray or not self.set_up.is_set():  # closing the first-run page: nothing runs yet
            self.quit()
            return False  # the window goes once the app has stopped
        self._hide_soon()
        self._tell_about_tray()
        return False  # cancel the close: the window is only hidden

    # ---- running ----
    def _tray(self) -> Any:
        picture = self.install / "mangavibe.png"
        return self._tray_icon(APP_ID, picture, "Start at login", autostart_on, self.toggle_autostart, self.open_logs)

    def _on_signals(self) -> None:
        """Logging out, `kill`, systemd (SIGTERM) and Ctrl+C in a terminal (SIGINT) quit the clean way.
        Through GLib's own signal source where there is one: Python's handlers don't run while GTK's
        loop waits in C. Without it, Python's handlers and a tick that lets them run."""
        from gi.repository import GLib

        def handler(*_: object) -> bool:
            self.quit()
            return True  # keep it: a second SIGTERM while stopping changes nothing

        # Python's own Ctrl+C handler first: while it is the default one, PyGObject's loops put a
        # fallback of their own over GLib's, which raises KeyboardInterrupt and skips the clean stop
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        add = unix_signal_add()
        if add is not None:
            try:
                for sig in (signal.SIGTERM, signal.SIGINT):
                    add(GLib.PRIORITY_HIGH, sig, handler)
                return
            except Exception as e:  # noqa: BLE001 - a GLib whose signature differs: Python's handlers below
                self.log(f"GLib's signal handling can't be used ({e}); Python's is")
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda signum, frame: self.quit())
        GLib.timeout_add(500, lambda: True)  # Python code runs twice a second, and with it the handlers

    def run(self, supervise: Supervise) -> int:
        from gi.repository import GLib

        self.running = True
        self.listener = shared.ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        self._on_signals()
        try:
            if refresh_menu_entry(self.install):
                self.log("The AppImage was moved: its menu and autostart entries now point to the new place")
        except OSError as e:
            self.log(f"The menu entry couldn't be updated: {e}")
        if self.with_tray:
            self.icon = self._tray()

        def start_supervising(icon: Any = None) -> None:
            if icon is not None:
                icon.visible = True
            self._start_supervising(supervise)

        def main_loop(run: Callable[[], object]) -> int:
            """Run GTK's loop until Quit; if it ends any other way (the session ends, a Ctrl+C that
            got past GLib), the app is still stopped the clean way."""
            try:
                run()
            except KeyboardInterrupt:
                pass
            if not self.quitting:
                self.quitting = True
                self._stop_everything()
            return self.rc

        try:
            if not self.with_window:
                self.log(
                    "No window: MangaVibe opens in the browser"
                    + (", and its tray icon has the rest" if self.icon else "")
                )
                icon = self.icon
                if icon is not None:  # pystray's GLib loop owns the main thread until Quit
                    return main_loop(lambda: icon.run(start_supervising))
                self.loop = GLib.MainLoop()  # --browser on a desktop without a tray: until SIGTERM or Ctrl+C
                start_supervising()
                return main_loop(self.loop.run)
            import webview

            shared.prepare_webview(shared.WebViewLog(self.log))
            self.screen_rects = screens()
            self.window = self._make_window(hidden=self.start_hidden)
            if self.icon is not None:
                self.icon.run_detached(lambda icon: setattr(icon, "visible", True))  # on pywebview's GTK loop
            if not self.with_tray:
                self.log("No tray icon on this desktop: closing the window quits MangaVibe")
            icon = self.install / "mangavibe.png"
            return main_loop(
                lambda: webview.start(
                    start_supervising,
                    gui="gtk",
                    private_mode=False,
                    storage_path=str(self.data / "webview"),
                    icon=str(icon) if icon.is_file() else None,
                )
            )
        finally:
            self.listener.close()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                    pass


def unix_signal_add() -> Callable[..., Any] | None:
    """GLib's g_unix_signal_add, or None: GLib.unix_signal_add until GLib 2.86 or so, since then in
    the GLibUnix namespace (Ubuntu 26.04)."""
    from gi.repository import GLib

    if hasattr(GLib, "unix_signal_add"):
        return GLib.unix_signal_add
    if _require("GLibUnix", "2.0"):
        try:
            from gi.repository import GLibUnix

            return getattr(GLibUnix, "signal_add", None) or getattr(GLibUnix, "signal_add_full", None)
        except Exception:  # noqa: BLE001 - no GLibUnix, however gi says it: Python's handlers
            return None
    return None


def screens() -> list[Rect]:
    """(x, y, width, height) of each monitor, from GDK; [] when it can't tell (then any place goes)."""
    try:
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        rects: list[Rect] = []
        for i in range(display.get_n_monitors()):
            g = display.get_monitor(i).get_geometry()
            rects.append((g.x, g.y, g.width, g.height))
        return rects
    except Exception:  # noqa: BLE001 - no display, or GDK fails in any way: no screens known
        return []
