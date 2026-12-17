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

Start at login is ~/.config/autostart/mangavibe.desktop, which runs MangaVibe with --tray. The
applications menu entry (~/.local/share/applications/mangavibe.desktop) is written by the tarball's
install.sh, or by the first-run page when MangaVibe runs from an AppImage (step 3).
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
from collections.abc import Callable
from pathlib import Path
from typing import Any

# pywebview's window, pystray's icon and GTK's objects are Any: those come only with the app (not the dev venv)
type Supervise = Callable[[Callable[[str], None], dict[str, Any]], int]  # launcher.supervise, bound to its data
type Log = Callable[[str], None]
type Rect = tuple[int, int, int, int]  # a monitor: x, y, width, height

APP_ID = "mangavibe"  # the window's WM_CLASS / Wayland app id: the menu entry's StartupWMClass
NO_TRAY = "No window or tray icon on this desktop (GTK, WebKitGTK or AppIndicator is missing)"
NO_WINDOW = "WebKitGTK isn't installed"  # launcher.py's log line when window_available() is False
MIN_SIZE = (480, 360)
DEFAULT_SIZE = (1280, 860)
EXIT_WAIT = 10  # seconds after Quit has stopped everything: then the process is ended anyway
WATCHER = "org.kde.StatusNotifierWatcher"  # what shows tray icons (the "host"), on the session bus

LOADING = """<!doctype html><meta charset="utf-8"><title>MangaVibe</title>
<style>html,body{height:100%;margin:0;background:#141110;color:#c9c1bb;font:15px system-ui,sans-serif}
body{display:grid;place-items:center}p{margin:0;opacity:.8}</style><p>Starting MangaVibe…</p>"""

# ---------------- the first-run page (step 3) ----------------
# An AppImage or a tarball has no installer wizard: on the first start (no launcher.json) the window
# asks what the Windows installer asks, as the Mac app does. launcher.first_run_needed() decides;
# SetupApi saves the answers. From an AppImage it also offers the applications menu entry.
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
    <small>MangaVibe is a small web server on this computer. Change the port only if another program uses it.</small>
    <input id="port" type="number" min="1" max="65535">
  </section>
  <section>
    <label><input id="lan" type="checkbox"><span><b>Let phones and tablets on my network connect</b>
      <small>Off: only this computer can open MangaVibe. On: devices on the same Wi-Fi can too (a
      firewall, if there is one, may need the port opened).</small></span></label>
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
  $("menu-section").hidden = !d.offer_menu; $("menu").checked = d.offer_menu;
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


class SetupApi:
    """What the first-run page calls (window.pywebview.api). Each call runs in a thread of its own."""

    def __init__(self, desktop: "Desktop") -> None:
        self._desktop = desktop

    def defaults(self) -> dict:
        manga = Path.home() / "Manga"
        return {
            "folders": [str(manga)] if manga.is_dir() else [],
            "port": DEFAULT_PORT,
            "lan": False,
            "offer_menu": bool(os.environ.get("APPIMAGE", "").strip()) and not menu_entry_file().exists(),
        }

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
        if answers.get("menu"):
            try:
                add_to_menu(self._desktop.install)
            except OSError as e:
                self._desktop.log(f"MangaVibe couldn't be added to the applications menu: {e}")
        self._desktop.log(
            f"First run: {len(result['library_paths'])} folder(s), port {result['port']}, "
            f"{'phones and tablets too' if result['host'] == '0.0.0.0' else 'only this computer'}"
            + (", added to the menu" if answers.get("menu") else "")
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


# ---------------- "show the window" from a second start ----------------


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
    """Window (pywebview on WebKitGTK) and/or tray icon (pystray). run(supervise) blocks until Quit.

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
        self.with_window = with_window
        self.with_tray = indicator_available()
        self.first_run = first_run and with_window
        self.set_up = threading.Event()  # the first-run page was saved (set at once when there is none)
        if not self.first_run:
            self.set_up.set()
        # hidden (--tray, "open_browser": false) only with a tray icon to bring it back: without one
        # MangaVibe would run with nothing to see or quit
        self.start_hidden = start_hidden and (self.with_tray or not with_window)
        self.maximize_on_show = False  # made hidden while it was maximized last time
        self.window: Any = None
        self.icon: Any = None
        self.listener: _ShowListener | None = None
        self.loop: Any = None  # GLib's loop when there is neither a window nor a tray icon (--browser)
        self.control: dict[str, Any] = {"stopping": False, "proc": None}
        self.loaded = False
        self.up_url: str | None = None  # set once the app answers
        self.quitting = False  # Quit has begun: the app is being stopped
        self.supervisor: threading.Thread | None = None  # the thread running launcher.supervise()
        self.rc = 0  # what supervise() returned: the process's exit code
        self.screen_rects: list[Rect] = []  # the monitors, read on the main thread before the window opens
        self.running = False  # run() has begun: the process ends when it returns
        self.prefs_file = self.data / "window.json"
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

    def _on_resized(self, width: float, height: float) -> None:
        """pywebview's resized event: kept as it changes (not while maximized or fullscreen, or
        the next window would cover the whole screen)."""
        if self.prefs.get("maximized") or any(width >= w and height >= h for _, _, w, h in self.screen_rects):
            return
        if width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self.prefs.update(width=int(width), height=int(height))

    def _on_moved(self, x: float, y: float) -> None:
        if not self.prefs.get("maximized"):
            self.prefs.update(x=int(x), y=int(y))

    def _on_maximized(self) -> None:
        self.prefs["maximized"] = True

    def _on_restored(self) -> None:
        self.prefs["maximized"] = False

    def _place(self) -> tuple[int, int, int | None, int | None]:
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
                return width, height, None, None
            return width, height, int(x), int(y)
        except (TypeError, ValueError):
            return width, height, None, None

    # ---- actions (from the tray, a second start) ----
    def show(self) -> None:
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
        except Exception as e:  # noqa: BLE001 - the toolkit can fail in any way: said in the log
            self.log(f"Could not show the window: {e}")

    def open_in_browser(self) -> None:
        if not self.set_up.is_set():  # the first-run page is open: nothing runs yet
            self.show()
            return
        webbrowser.open(self.url)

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

    def _stop_proc(self) -> None:
        proc = self.control.get("proc")
        if proc is not None and proc.poll() is None:
            stop = self.control.get("stop_app")  # launcher.stop_app: asks first, kills only if it must
            if stop is not None:
                stop(proc)
            else:
                proc.terminate()

    def _stop_everything(self, wait: float = 30) -> None:
        """The process ends right after this (no job object here to take the app along), so
        supervise() must be done first: a Quit while it was starting the app again would otherwise
        leave that app running, holding the port."""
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
        if proc is not None and proc.poll() is None:  # supervise() logs "MangaVibe stopped" otherwise
            self.log("The app didn't stop; it may still be running")
        self._end_loops()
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

    def _end_loops(self) -> None:
        if self.window is not None:
            try:
                self.window.destroy()  # the last window: pywebview ends GTK's loop
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:  # noqa: BLE001 - quitting: whatever fails here, go on stopping
                pass
        if self.loop is not None:
            self.loop.quit()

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
        maximized = bool(self.prefs.get("maximized"))
        self.maximize_on_show = maximized and hidden  # a hidden window can't be made maximized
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
            maximized=maximized and not hidden,
            background_color="#141110",
            text_select=True,
            zoomable=True,
        )
        w.events.closing += self._on_closing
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
        self.listener = _ShowListener(self.data, self.show, self.quit)
        self.listener.start()
        self._on_signals()
        try:
            if refresh_menu_entry(self.install):
                self.log("The AppImage was moved: its menu and autostart entries now point to the new place")
        except OSError as e:
            self.log(f"The menu entry couldn't be updated: {e}")
        if self.with_tray:
            self.icon = self._tray()

        def work() -> None:
            try:
                while not self.set_up.wait(0.5):  # the first-run page is still open
                    if self.quitting:
                        return
                self.rc = supervise(self.on_up, self.control)
            finally:
                if not self.quitting:  # the app ended by itself (an error): close everything
                    self.quit()

        def start_supervising(icon: Any = None) -> None:
            if icon is not None:
                icon.visible = True
            self.supervisor = threading.Thread(target=work, daemon=True, name="supervise")
            self.supervisor.start()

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


class _WebViewLog(logging.Handler):
    """pywebview's warnings and errors go into MangaVibe's log (a menu entry has no terminal)."""

    def __init__(self, log: Log) -> None:
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage().strip()
        except Exception:  # noqa: BLE001 - a record whose arguments don't format: left out
            return
        self.log("pywebview: " + (text.splitlines()[0][:300] if text else "(empty)"))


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


def on_a_screen(x: int, y: int, width: int, rects: list[Rect]) -> bool:
    """True when the window's title bar would be on one of the screens (a monitor may be gone)."""
    if not rects:
        return True
    px, py = x + min(width, 200) // 2, y + 10
    return any(rx <= px < rx + rw and ry <= py < ry + rh for rx, ry, rw, rh in rects)
