"""The MangaVibe window and tray icon of the Linux app (issue #376 step 2). launcher.py loads it on
Linux (its desktop_module()); linux/make-app.py puts it in the app's folder.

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

Start at login is ~/.config/autostart/mangavibe.desktop, which runs MangaVibe with --tray.
"""
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

APP_ID = "mangavibe"  # the window's WM_CLASS / Wayland app id: the menu entry's StartupWMClass
NO_TRAY = "No window or tray icon on this desktop (GTK, WebKitGTK or AppIndicator is missing)"
NO_WINDOW = "WebKitGTK isn't installed"  # launcher.py's log line when window_available() is False
MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)
WATCHER = "org.kde.StatusNotifierWatcher"  # what shows tray icons (the "host"), on the session bus

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""


# ---------------- what this desktop has ----------------

def _has_display():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


_said = set()
GIREPOSITORY = "libgirepository-1.0.so.1"
# where distributions keep the GObject data (typelibs) of GTK, WebKitGTK and AppIndicator
TYPELIB_DIRS = ("/usr/lib64/girepository-1.0", "/usr/lib/x86_64-linux-gnu/girepository-1.0",
                "/usr/lib/aarch64-linux-gnu/girepository-1.0", "/usr/lib/girepository-1.0")


def load_girepository(cdll=None, fallback=None):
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
        fallback = Path(list(spec.submodule_search_locations)[0]) / "fallback" / GIREPOSITORY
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


def _require(namespace, *versions):
    """The first of `versions` of a GObject library the system has, or None (nothing is loaded)."""
    try:
        if "girepository" not in _said:
            _said.add("girepository")
            load_girepository()
        import gi
    except Exception as e:  # e.g. GLib older than 2.64 (RHEL 8): said once, in the log's stderr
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


def _gtk():
    """True when GTK 3 can be used: PyGObject, GTK and a desktop to show it on."""
    if not sys.platform.startswith("linux") or not _has_display() or not _require("Gtk", "3.0") \
            or not _require("Gdk", "3.0"):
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
    except Exception:
        return False


def window_available():
    """pywebview's GTK window needs WebKitGTK 4.1 (or 4.0) with its GObject data."""
    if not _gtk() or not _require("WebKit2", "4.1", "4.0"):
        return False
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    return True


def indicator_available():
    """A tray icon can be shown: an AppIndicator library and something on the desktop that shows
    them (without that host the icon would be there, but nowhere to be seen or clicked)."""
    if not _gtk() or not (_require("AyatanaAppIndicator3", "0.1") or _require("AppIndicator3", "0.1")):
        return False
    try:
        import pystray  # noqa: F401
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        found = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "NameHasOwner", GLib.Variant("(s)", (WATCHER,)), GLib.VariantType("(b)"),
                              Gio.DBusCallFlags.NONE, 2000, None)
        return bool(found.unpack()[0])
    except Exception:
        return False


def tray_available():
    """launcher.py asks this: True when there is a window or a tray icon to show (it then hands
    everything to Desktop); False and it opens the browser instead."""
    return window_available() or indicator_available()


# ---------------- start at login ----------------

def _config_home():
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"


def autostart_file():
    return _config_home() / "autostart" / "mangavibe.desktop"


def program(install):
    """What starts MangaVibe: the AppImage itself when it runs from one (its folder is a different
    temporary mount each time), else the folder's mangavibe."""
    appimage = os.environ.get("APPIMAGE", "").strip()
    return appimage if appimage else str(Path(install) / "mangavibe")


def autostart_entry(install):
    """The desktop entry that starts MangaVibe at login, in the tray (no window). Its icon: the
    folder's, except from an AppImage (mounted somewhere else each time), whose menu entry installs
    the icon under the name mangavibe."""
    icon = Path(install) / "mangavibe.png"
    icon = icon if icon.is_file() and not os.environ.get("APPIMAGE", "").strip() else APP_ID
    return ("[Desktop Entry]\nType=Application\nName=MangaVibe\nComment=Your manga library\n"
            f"Exec={_exec_quote(program(install))} --tray\nIcon={icon}\n"
            "Terminal=false\nX-GNOME-Autostart-enabled=true\n")


def _exec_quote(path):
    """A path for a desktop entry's Exec=, as the spec has it: in double quotes with \\ " ` $
    backslashed, then the value's own escaping on top (each backslash doubled, so a literal one
    becomes four) and % doubled (it starts a field code)."""
    if all(c.isalnum() or c in "/._-+" for c in path):
        return path
    quoted = '"' + "".join("\\" + c if c in '\\"`$' else c for c in path) + '"'
    return quoted.replace("\\", "\\\\").replace("%", "%%")


def autostart_on():
    return autostart_file().is_file()


def set_autostart(on, install):
    f = autostart_file()
    if on:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(autostart_entry(install), encoding="utf-8")
    else:
        f.unlink(missing_ok=True)


# ---------------- "show the window" from a second start ----------------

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
    """Window (pywebview on WebKitGTK) and/or tray icon (pystray). run(supervise) blocks until Quit.

    supervise(on_up, control) is launcher.supervise: it calls on_up(url) each time the app answers,
    and stops when control["stopping"] is set and the app has ended."""

    def __init__(self, install, data, url, log, start_hidden=False, with_window=True):
        self.install, self.data, self.url, self.log = Path(install), Path(data), url, log
        self.with_window = with_window
        self.with_tray = indicator_available()
        # hidden (--tray, "open_browser": false) only with a tray icon to bring it back: without one
        # MangaVibe would run with nothing to see or quit
        self.start_hidden = start_hidden and (self.with_tray or not with_window)
        self.maximize_on_show = False  # made hidden while it was maximized last time
        self.window = None
        self.icon = None
        self.listener = None
        self.loop = None  # GLib's loop when there is neither a window nor a tray icon (--browser)
        self.control = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url = None  # set once the app answers
        self.quitting = False  # Quit has begun: the app is being stopped
        self.supervisor = None  # the thread running launcher.supervise()
        self.rc = 0  # what supervise() returned: the process's exit code
        self.screen_rects = []  # the monitors, read on the main thread before the window opens
        self.prefs_file = self.data / "window.json"
        self.prefs = self._read_prefs()

    # ---- prefs: size, place, "told about the tray" ----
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
        """pywebview's resized event: kept as it changes (not while maximized or fullscreen, or
        the next window would cover the whole screen)."""
        if self.prefs.get("maximized") or any(width >= w and height >= h for _, _, w, h in self.screen_rects):
            return
        if width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self.prefs.update(width=int(width), height=int(height))

    def _on_moved(self, x, y):
        if not self.prefs.get("maximized"):
            self.prefs.update(x=int(x), y=int(y))

    def _on_maximized(self):
        self.prefs["maximized"] = True

    def _on_restored(self):
        self.prefs["maximized"] = False

    def _place(self):
        """Width, height, x, y for the new window; x/y only when they are on a screen now (on
        Wayland the desktop places windows itself and they are ignored)."""
        try:
            width = max(MIN_SIZE[0], int(self.prefs.get("width") or DEFAULT_SIZE[0]))
            height = max(MIN_SIZE[1], int(self.prefs.get("height") or DEFAULT_SIZE[1]))
        except (TypeError, ValueError):
            width, height = DEFAULT_SIZE
        x, y = self.prefs.get("x"), self.prefs.get("y")
        try:
            if x is None or y is None or not on_a_screen(int(x), int(y), width, self.screen_rects):
                x = y = None
            else:
                x, y = int(x), int(y)
        except (TypeError, ValueError):
            x = y = None
        return width, height, x, y

    # ---- actions (from the tray, a second start) ----
    def show(self):
        if self.window is None:
            webbrowser.open(self.url)
            return
        try:
            self.window.show()
            if self.maximize_on_show:
                self.maximize_on_show = False
                self.window.maximize()
            else:
                self.window.restore()  # from minimized, and to the front
        except Exception as e:
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self):
        webbrowser.open(self.url)

    def open_logs(self):
        folder = self.data / "logs"  # launcher.log_dir() on Linux
        try:
            subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.log(f"Could not open the log folder: {e}")

    def toggle_autostart(self):
        try:
            set_autostart(not autostart_on(), self.install)
        except OSError as e:
            self.log(f"Could not change Start at login: {e}")

    def quit(self):
        """Quit MangaVibe: the app is stopped the clean way in a thread of its own (GTK's loop keeps
        running meanwhile), then the window and the tray icon close. Safe from any thread."""
        if self.quitting:
            return
        self.quitting = True
        threading.Thread(target=self._stop_everything, daemon=True, name="quit").start()

    def _stop_proc(self):
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()

    def _stop_everything(self, wait=30):
        """The process ends right after this (no job object here to take the app along), so
        supervise() must be done first: a Quit while it was starting the app again would otherwise
        leave that app running, holding the port."""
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
        if proc is not None and proc.poll() is None:  # supervise() logs "MangaVibe stopped" otherwise
            self.log("The app didn't stop; it may still be running")
        self._end_loops()

    def _end_loops(self):
        if self.window is not None:
            try:
                self.window.destroy()  # the last window: pywebview ends GTK's loop
            except Exception:
                pass
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.loop is not None:
            self.loop.quit()

    # ---- the window ----
    def _make_window(self, hidden):
        import webview
        width, height, x, y = self._place()
        maximized = bool(self.prefs.get("maximized"))
        self.maximize_on_show = maximized and hidden  # a hidden window can't be made maximized
        w = webview.create_window(
            "MangaVibe", html=LOADING, width=width, height=height, x=x, y=y, min_size=MIN_SIZE,
            hidden=hidden, maximized=maximized and not hidden,
            background_color="#141110", text_select=True, zoomable=True)
        w.events.closing += self._on_closing
        w.events.resized += self._on_resized
        w.events.moved += self._on_moved
        w.events.maximized += self._on_maximized
        w.events.restored += self._on_restored
        return w

    def _on_closing(self, window=None):
        """The window's close button: hidden when there is a tray icon to bring it back (the server
        keeps running for phones and other browsers); without one MangaVibe quits."""
        if self.quitting:
            return True
        self._save_prefs()
        if not self.with_tray:
            self.quit()
            return False  # the window goes once the app has stopped
        threading.Thread(target=self.window.hide, daemon=True).start()
        if not self.prefs.get("told_tray") and self.icon is not None:
            self.prefs["told_tray"] = True
            self._save_prefs()
            try:
                self.icon.notify("MangaVibe keeps running in the tray, so phones can still read. "
                                 "Quit it from the tray icon's menu.", "MangaVibe")
            except Exception:
                pass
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
    def _tray(self):
        import pystray
        from PIL import Image
        pic = self.install / "mangavibe.png"
        if not pic.is_file():
            pic = self.install / "app" / "web" / "static" / "icons" / "icon-192.png"
        item = pystray.MenuItem
        menu = pystray.Menu(
            item("Open MangaVibe", lambda: self.show(), default=True),
            item("Open in browser", lambda: self.open_in_browser()),
            pystray.Menu.SEPARATOR,
            item("Start at login", lambda: self.toggle_autostart(), checked=lambda _: autostart_on()),
            item("Open log folder", lambda: self.open_logs()),
            pystray.Menu.SEPARATOR,
            item("Quit MangaVibe", lambda: self.quit()),
        )
        return pystray.Icon(APP_ID, Image.open(pic), "MangaVibe", menu)

    def _on_signals(self):
        """Logging out, `kill`, systemd (SIGTERM) and Ctrl+C in a terminal (SIGINT) quit the clean way.
        Through GLib's own signal source where there is one: Python's handlers don't run while GTK's
        loop waits in C. Without it, Python's handlers and a tick that lets them run."""
        from gi.repository import GLib

        def handler(*_):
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
            except Exception as e:  # a GLib whose signature differs: Python's handlers below
                self.log(f"GLib's signal handling can't be used ({e}); Python's is")
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda signum, frame: self.quit())
        GLib.timeout_add(500, lambda: True)  # Python code runs twice a second, and with it the handlers

    def run(self, supervise):
        from gi.repository import GLib
        self.listener = _ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        self._on_signals()
        if self.with_tray:
            self.icon = self._tray()

        def work():
            try:
                self.rc = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        def start_supervising(icon=None):
            if icon is not None:
                icon.visible = True
            self.supervisor = threading.Thread(target=work, daemon=True, name="supervise")
            self.supervisor.start()

        def main_loop(run):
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
                self.log("No window: MangaVibe opens in the browser"
                         + (", and its tray icon has the rest" if self.icon else ""))
                if self.icon is not None:  # pystray's GLib loop owns the main thread until Quit
                    return main_loop(lambda: self.icon.run(start_supervising))
                self.loop = GLib.MainLoop()  # --browser on a desktop without a tray: until SIGTERM or Ctrl+C
                start_supervising()
                return main_loop(self.loop.run)
            import webview
            webview.settings["ALLOW_DOWNLOADS"] = True  # Settings -> Backup downloads a file
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # AniList, MangaBaka, GitHub
            logging.getLogger("pywebview").addHandler(_WebViewLog(self.log))
            self.screen_rects = screens()
            self.window = self._make_window(hidden=self.start_hidden)
            if self.icon is not None:
                self.icon.run_detached(lambda icon: setattr(icon, "visible", True))  # on pywebview's GTK loop
            if not self.with_tray:
                self.log("No tray icon on this desktop: closing the window quits MangaVibe")
            icon = self.install / "mangavibe.png"
            return main_loop(lambda: webview.start(
                start_supervising, gui="gtk", private_mode=False, storage_path=str(self.data / "webview"),
                icon=str(icon) if icon.is_file() else None))
        finally:
            self.listener.close()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:
                    pass


class _WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (a menu entry has no terminal)."""

    def __init__(self, log):
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record):
        try:
            text = record.getMessage().strip()
        except Exception:
            return
        self.log("pywebview: " + (text.splitlines()[0][:300] if text else "(empty)"))


def unix_signal_add():
    """GLib's g_unix_signal_add, or None: GLib.unix_signal_add until GLib 2.86 or so, since then in
    the GLibUnix namespace (Ubuntu 26.04)."""
    from gi.repository import GLib
    if hasattr(GLib, "unix_signal_add"):
        return GLib.unix_signal_add
    if _require("GLibUnix", "2.0"):
        try:
            from gi.repository import GLibUnix
            return getattr(GLibUnix, "signal_add", None) or getattr(GLibUnix, "signal_add_full", None)
        except Exception:
            return None
    return None


def screens():
    """(x, y, width, height) of each monitor, from GDK; [] when it can't tell (then any place goes)."""
    try:
        from gi.repository import Gdk
        display = Gdk.Display.get_default()
        rects = []
        for i in range(display.get_n_monitors()):
            g = display.get_monitor(i).get_geometry()
            rects.append((g.x, g.y, g.width, g.height))
        return rects
    except Exception:
        return []


def on_a_screen(x, y, width, rects):
    """True when the window's title bar would be on one of the screens (a monitor may be gone)."""
    if not rects:
        return True
    px, py = x + min(width, 200) // 2, y + 10
    return any(rx <= px < rx + rw and ry <= py < ry + rh for rx, ry, rw, rh in rects)
