"""Go through what the Linux app does with updates (issue #376), on Linux, with a data folder of its
own (your MangaVibe's data isn't touched):

    python3 linux/try-app.py                       # linux/build/MangaVibe
    python3 linux/try-app.py ~/.local/opt/MangaVibe
    python3 linux/try-app.py --appimage linux/build/MangaVibe-<version>-x86_64.AppImage
    python3 linux/try-app.py --tarball linux/build/MangaVibe-<version>-linux-x86_64.tar.gz

With --tarball it first installs it with its install.sh into a home folder of its own (0), and at
the end removes it again with install.sh --uninstall (15). With --appimage everything runs from the
AppImage, mounted as a person's double-click mounts it.

1. It starts (<folder>/mangavibe --headless) and answers, as a Linux app ("install": "linux").
2. An update: a downloaded version in DATA_DIR/code/<sha> with code/current pointing at it, as
   app/updater.py leaves it. After the app restarts, the launcher runs that version and the version
   marks itself started (.ok).
3. SIGTERM (logging out, `kill`, systemd) stops the app and the launcher cleanly; started again
   without code/current, it runs the code that came with the app (going back).
4. A broken version: it fails to start 3 times, then the launcher goes back to the one before it
   (code/failed, code/current).
5. Quit with SIGTERM. Nothing was written into the app's folder (it may be a read-only AppImage).

Then the window and the tray icon (step 2), on an X display and a D-Bus session of their own, with a
stand-in for the desktop's tray (StatusNotifierWatcher); screenshots in linux/build/screens:
6. It starts with its window and a tray icon whose menu has everything.
7. Started again: no second MangaVibe.
8. Closing the window hides it; starting MangaVibe again shows it.
9. "Start at login" in the tray menu writes and removes the autostart entry.
10. "Quit MangaVibe" in the tray menu stops the app the clean way, then everything closes.
11. Without a tray (GNOME without the extension), closing the window quits MangaVibe.
12. SIGTERM with the window open stops everything the clean way.
13. So does Ctrl+C (SIGINT).
14. The first start (no launcher.json) shows the first-run page and starts nothing until it is saved.
These need  dbus-run-session -- xvfb-run -a python3 linux/try-app.py  (--no-window leaves them out).

In step 2 the app is restarted the hard way (its process is killed), which the launcher treats like
a crash and starts it again; a real update exits with 75 instead, and the result is the same.
Exits non-zero at the first step that goes wrong.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
type Launcher = subprocess.Popen[bytes]
SHA_GOOD, SHA_BAD = "1" * 40, "2" * 40
UP_LINE = "[launcher] MangaVibe answers at "  # desktop/launcher.py supervise(), once it has seen the app answer


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port: int, path: str, timeout: float = 2) -> Any:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def wait_until(what: str, test: Callable[[], object], limit: float = 120) -> None:
    end = time.monotonic() + limit
    error = None
    while time.monotonic() < end:
        try:
            if test():
                return
        except Exception as e:  # noqa: BLE001 - not ready yet can fail in any way; the last error is said
            error = e
        time.sleep(0.5)
    raise SystemExit(f"FAILED: {what} (waited {limit} s)" + (f"; last error: {error!r}" if error else ""))


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def app_child(launcher: Launcher) -> int | None:
    """The app process the launcher started (python -m uvicorn), or None. The start script execs the
    launcher, so the launcher is the process that was started (an AppImage's too: its runtime execs
    AppRun after mounting, and the process that keeps the mount is a child as well, so by name)."""
    out = subprocess.run(["pgrep", "-P", str(launcher.pid), "-f", "uvicorn"], capture_output=True, text=True)
    pids = out.stdout.split()
    return int(pids[0]) if pids else None


class Target:
    """What is tried: the built folder, an AppImage, or a tarball installed with its install.sh.
    cmd starts MangaVibe; folder has its files (an AppImage's unpacked to read them); program is
    what menu and autostart entries run. Everything runs with a home folder of its own, so a
    MangaVibe of yours (its menu entry, a running one) is never touched."""

    def __init__(self, args: list[str], root: Path) -> None:
        self.kind, self.home, self.token = "folder", root / "home", str(root)
        self.home.mkdir()
        if "--appimage" in args:
            image = Path(args[args.index("--appimage") + 1]).resolve()
            unpacked = root / "unpacked"
            unpacked.mkdir()
            subprocess.run([str(image), "--appimage-extract"], cwd=unpacked, check=True, stdout=subprocess.DEVNULL)
            self.kind, self.cmd, self.program = "appimage", [str(image)], str(image)
            self.folder = unpacked / "squashfs-root"
            return
        if "--tarball" in args:
            self.kind = "tarball"
            install_tarball(Path(args[args.index("--tarball") + 1]).resolve(), root, self.home)
            self.folder = self.home / ".local" / "opt" / "MangaVibe"
        else:
            given = [a for a in args if not a.startswith("--")]
            self.folder = Path(given[0] if given else ROOT / "linux" / "build" / "MangaVibe").expanduser().resolve()
        self.program = str(self.folder / "mangavibe")
        self.cmd = [self.program]

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("APPIMAGE", "APPDIR", "WAYLAND_DISPLAY") and not k.startswith("XDG_")
        }
        env.update(HOME=str(self.home), MANGAVIBE_TRY=self.token)  # the token: launchers() finds ours
        if os.environ.get("XDG_RUNTIME_DIR"):
            env["XDG_RUNTIME_DIR"] = os.environ["XDG_RUNTIME_DIR"]  # D-Bus and FUSE live there
        env.update(extra)
        return env


def install_tarball(tarball: Path, root: Path, home: Path) -> None:
    """Unpack the tarball and run its install.sh as a person does, with a home folder of its own;
    check what it put where."""
    unpacked = root / "unpacked"
    unpacked.mkdir()
    subprocess.run(["tar", "-xzf", str(tarball), "-C", str(unpacked)], check=True)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("XDG_")}, "HOME": str(home)}
    out = subprocess.run([str(unpacked / "MangaVibe" / "install.sh")], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    dest = home / ".local" / "opt" / "MangaVibe"
    entry = home / ".local" / "share" / "applications" / "mangavibe.desktop"
    assert (dest / "base" / "sha").is_file() and os.access(dest / "mangavibe", os.X_OK)
    assert f"Exec={dest}/mangavibe\n" in entry.read_text(), entry.read_text()
    assert (home / ".local" / "share" / "icons" / "hicolor" / "512x512" / "apps" / "mangavibe.png").is_file()
    assert (home / ".local" / "bin" / "mangavibe").resolve() == (dest / "mangavibe").resolve()
    print(
        f"0. Installed from {tarball.name} with install.sh: ~/.local/opt/MangaVibe, the menu entry, "
        "its icon, ~/.local/bin/mangavibe"
    )


def uninstall_tarball(t: Target) -> None:
    """install.sh --uninstall while MangaVibe runs from the installed folder without a window
    (--headless, as a service would): it can't be asked to quit, so install.sh stops it with SIGTERM
    (the clean way), then removes everything but the data."""
    data = t.home / ".local" / "share" / "mangavibe"
    data.mkdir(parents=True, exist_ok=True)
    (data / "keep.txt").write_text("the library's data stays")
    port = free_port()  # not one of yours on 8090
    env = t.env(PORT=str(port), LIBRARY_PATHS=str(t.folder / "examples"), START_WORKERS="0")
    with open(t.home / "headless-output.txt", "w") as output:
        running = subprocess.Popen(
            [str(t.folder / "mangavibe"), "--headless"], env=env, stdout=output, stderr=subprocess.STDOUT
        )
        try:
            wait_until("the installed MangaVibe to answer", lambda: get(port, "/api/health")["ok"])
            wait_until("its launcher to see it", lambda: times_up(data) >= 1, 30)
            out = subprocess.run([str(t.folder / "install.sh"), "--uninstall"], env=env, capture_output=True, text=True)
            assert out.returncode == 0, out.stdout + out.stderr
            assert running.wait(timeout=10) == 0, "install.sh didn't stop the running MangaVibe"
        finally:
            if running.poll() is None:
                running.kill()
    log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
    assert "Application shutdown complete" in log.split("Stopping MangaVibe, as the system asked")[-1], (
        "install.sh didn't stop MangaVibe the clean way"
    )
    left = [
        p
        for p in (
            t.folder,
            t.home / ".local" / "share" / "applications" / "mangavibe.desktop",
            t.home / ".local" / "bin" / "mangavibe",
        )
        if p.exists() or p.is_symlink()
    ]
    assert not left, left
    assert (data / "keep.txt").is_file()
    print(
        "15. install.sh --uninstall stopped the MangaVibe running without a window (the clean way),\n"
        "    removed the app, its menu entry and link; the data stayed"
    )


def times_up(data: Path) -> int:
    """How often the launcher has seen the app answer, from its log."""
    try:
        return (data / "logs" / "mangavibe.log").read_text(errors="replace").count(UP_LINE)
    except OSError:
        return 0


def stopped_clean(data: Path) -> bool:
    """The app shut down the clean way after the launcher's last Quit, from its log."""
    log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
    return "Application shutdown complete" in log.split("Quitting MangaVibe")[-1]


def restart_app(launcher: Launcher, data: Path) -> None:
    """Kill the app; the launcher starts it again. Returns once the old one is gone."""
    # only an app the launcher has seen answer counts as crashed (started again); killed before
    # that, it counts as a failed start and the launcher stops
    wait_until("the launcher to see the app answer", lambda: times_up(data) >= 1, 30)
    pid = app_child(launcher)
    if pid is None:
        raise SystemExit("FAILED: the launcher has no app process")
    os.kill(pid, signal.SIGKILL)
    wait_until("the old app to go", lambda: app_child(launcher) != pid, 30)


def a_version(code: Path, folder: Path, sha: str, base_sha: str, broken: bool = False) -> Path:
    """DATA_DIR/code/<sha> as the updater leaves a download: the code and .image (the app it was made for)."""
    d = code / sha
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(folder / "app", d / "app", ignore=skip)
    shutil.copytree(folder / "examples", d / "examples", ignore=skip)
    (d / ".image").write_text(base_sha + "\n")
    if broken:
        (d / "app" / "main.py").write_text("raise SystemExit('a broken version')\n")
    return d


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Every path in the folder with its size and time: what running it must not change."""
    return {str(p.relative_to(folder)): (p.lstat().st_size, p.lstat().st_mtime_ns) for p in folder.rglob("*")}


def main() -> None:
    global SCREENS
    args = sys.argv[1:]
    root = Path(tempfile.mkdtemp(prefix="mangavibe-target-")).resolve()
    t = Target(args, root)
    SCREENS = SCREENS / t.kind
    folder = t.folder
    if not (folder / "mangavibe").is_file():
        sys.exit(f"No MangaVibe folder at {folder}. Build it with: python3 linux/make-app.py")
    base_sha = (folder / "base" / "sha").read_text().strip()
    before = snapshot(folder)
    data = Path(tempfile.mkdtemp(prefix="mangavibe-try-")).resolve()
    code = data / "code"
    port = free_port()
    env = t.env(
        DATA_DIR=str(data), PORT=str(port), LIBRARY_PATHS=str(folder / "examples"), AUTO_UPDATE="1", START_WORKERS="0"
    )
    print(f"Trying {t.program} ({t.kind}); data folder {data}, port {port}")
    output = open(data / "launcher-output.txt", "a")
    running: list[Launcher] = []

    def start() -> Launcher:
        running.append(subprocess.Popen([*t.cmd, "--headless"], env=env, stdout=output, stderr=subprocess.STDOUT))
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        return running[-1]

    def stop(launcher: Launcher) -> None:
        """What logging out, `kill` or systemd does: SIGTERM to the launcher, which stops the app first."""
        launcher.send_signal(signal.SIGTERM)
        rc = launcher.wait(timeout=60)
        assert rc == 0, f"the launcher ended with {rc}"
        wait_until("the port to be free", lambda: port_free(port), 20)

    ok = False
    try:
        launcher = start()
        u = get(port, "/api/update")
        assert u["install"] == "linux" and u["supported"], u
        assert u["current"]["builtin"], u
        print("1. Started: a Linux app, running the code that came with it")

        good = a_version(code, folder, SHA_GOOD, base_sha)
        (code / "current").write_text(SHA_GOOD + "\n")
        restart_app(launcher, data)  # while it runs, as after an update
        wait_until("the downloaded version to run", lambda: get(port, "/api/update")["current"]["sha"] == SHA_GOOD)
        wait_until("the downloaded version to mark itself started", lambda: (good / ".ok").exists(), 30)
        print("2. Updated: the downloaded version runs and is marked as started")

        stop(launcher)  # the launcher gives up after 3 crashes in 10 minutes: quit and start it again from here
        log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
        assert "Application shutdown complete" in log.split("Stopping MangaVibe, as the system asked")[-1], (
            "the app wasn't stopped the clean way"
        )
        print("   SIGTERM stopped the app the clean way, then the launcher")
        (code / "current").unlink()
        launcher = start()
        assert get(port, "/api/update")["current"]["builtin"]
        print("3. Went back to the code that came with the app")

        stop(launcher)
        a_version(code, folder, SHA_BAD, base_sha, broken=True)
        (code / "previous").write_text(SHA_GOOD + "\n")
        (code / "current").write_text(SHA_BAD + "\n")
        launcher = start()  # answers once the launcher has given up on the broken version
        assert get(port, "/api/update")["current"]["sha"] == SHA_GOOD
        assert (code / "failed").read_text().strip() == SHA_BAD
        assert (code / "current").read_text().strip() == SHA_GOOD
        assert (code / SHA_BAD / ".tries").read_text().strip() == "3"
        print("4. A broken version failed 3 times; the launcher went back to the one before it")

        stop(launcher)
        if t.kind == "appimage":
            print("5. Quit with SIGTERM (an AppImage can't be written into)")
        else:
            changed = sorted(k for k, v in snapshot(folder).items() if before.get(k) != v)
            assert not changed, f"running it wrote into the app's folder: {changed[:10]}"
            print("5. Quit with SIGTERM; nothing was written into the app's folder")
        ok = True
    finally:
        for launcher in running:  # SIGTERM: the launcher stops its app (a kill -9 would leave it running)
            if launcher.poll() is None:
                child = app_child(launcher)
                launcher.send_signal(signal.SIGTERM)
                try:
                    launcher.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    for pid in (child, launcher.pid):
                        if pid:
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except OSError:
                                pass
        output.close()
        if not ok:
            for name in ("launcher-output.txt", "logs/mangavibe.log"):
                f = data / name
                if f.is_file():
                    print(f"\n----- {name} (end) -----\n" + "\n".join(f.read_text(errors="replace").splitlines()[-80:]))
    shutil.rmtree(data, ignore_errors=True)
    if "--no-window" not in args:
        if not (os.environ.get("DISPLAY") and os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
            sys.exit(
                "The window rounds need a desktop: run it as\n  dbus-run-session -- xvfb-run -a "
                "python3 linux/try-app.py\n(or add --no-window)"
            )
        window_rounds(t)
        first_run_round(t)
    if t.kind == "tarball":
        uninstall_tarball(t)
    shutil.rmtree(root, ignore_errors=True)
    print("All good")


# ---------------- the window and the tray icon (step 2) ----------------
# Run under Xvfb (an X server without a screen) and a D-Bus session of their own. The helpers below
# run on the app's own Python, which has PyGObject and python-xlib.

# A stand-in for the desktop's StatusNotifierWatcher (what KDE's panel or GNOME's AppIndicator
# extension provide): it notes each tray icon that registers, in the file it is given.
WATCHER = r"""
import json, sys
from gi.repository import Gio, GLib
XML = '''<node><interface name="org.kde.StatusNotifierWatcher">
<method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
<method name="RegisterStatusNotifierHost"><arg type="s" direction="in"/></method>
<property name="RegisteredStatusNotifierItems" type="as" access="read"/>
<property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
<property name="ProtocolVersion" type="i" access="read"/>
<signal name="StatusNotifierItemRegistered"><arg type="s"/></signal>
<signal name="StatusNotifierItemUnregistered"><arg type="s"/></signal>
<signal name="StatusNotifierHostRegistered"/>
</interface></node>'''
items, out = [], open(sys.argv[1], "a")
def call(conn, sender, path, iface, name, params, inv):
    if name == "RegisterStatusNotifierItem":
        arg = params.unpack()[0]
        service, obj = (sender, arg) if arg.startswith("/") else (arg, "/StatusNotifierItem")
        items.append(service + obj)
        out.write(json.dumps({"service": service, "path": obj}) + "\n"); out.flush()
        conn.emit_signal(None, path, iface, "StatusNotifierItemRegistered", GLib.Variant("(s)", (service + obj,)))
    inv.return_value(None)
def prop(conn, sender, path, iface, name):
    return {"RegisteredStatusNotifierItems": GLib.Variant("as", items),
            "IsStatusNotifierHostRegistered": GLib.Variant("b", True), "ProtocolVersion": GLib.Variant("i", 0)}[name]
node = Gio.DBusNodeInfo.new_for_xml(XML)
def acquired(conn, name):
    conn.register_object("/StatusNotifierWatcher", node.interfaces[0], call, prop, None)
def owned(conn, name):
    out.write('{"ready": true}\n'); out.flush()
Gio.bus_own_name(Gio.BusType.SESSION, "org.kde.StatusNotifierWatcher", Gio.BusNameOwnerFlags.NONE,
                 acquired, owned, None)
GLib.MainLoop().run()
"""

# The tray icon's menu (com.canonical.dbusmenu): prints {label: [id, ticked]}; with a label, clicks it.
MENU = r"""
import json, sys
from gi.repository import Gio, GLib
service, path = sys.argv[1], sys.argv[2]
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
def call(obj, iface, name, args, out):
    return bus.call_sync(service, obj, iface, name, args, GLib.VariantType(out), Gio.DBusCallFlags.NONE, 5000,
                         None).unpack()
menu = call(path, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", ("org.kde.StatusNotifierItem", "Menu")), "(v)")[0]
found = {}
def walk(node):
    ident, props, children = node
    if props.get("label"):
        found[props["label"].replace("_", "")] = [ident, props.get("toggle-state") == 1]
    for child in children:
        walk(child)
walk(call(menu, "com.canonical.dbusmenu", "GetLayout", GLib.Variant("(iias)", (0, -1, [])), "(u(ia{sv}av))")[1])
if len(sys.argv) > 3:
    bus.call_sync(service, menu, "com.canonical.dbusmenu", "Event",
                  GLib.Variant("(isvu)", (found[sys.argv[3]][0], "clicked", GLib.Variant("i", 0), 0)),
                  None, Gio.DBusCallFlags.NONE, 5000, None)
print(json.dumps(found))
"""

# MangaVibe's windows on the X screen: prints [{id, viewable, width, height}]; with "close", asks
# each to close as a window's close button does (WM_DELETE_WINDOW).
X_WINDOWS = r"""
import json, sys
from Xlib import X, display, protocol
d = display.Display()
found = []
def walk(w):
    for child in w.query_tree().children:
        try:
            cls = child.get_wm_class()
        except Exception:
            cls = None
        if cls and cls[0] == "mangavibe" and child.get_wm_name() == "MangaVibe":
            g = child.get_geometry()
            if g.width > 50:
                found.append((child, {"id": child.id, "viewable": child.get_attributes().map_state == X.IsViewable,
                                      "width": g.width, "height": g.height, "class": list(cls)}))
        walk(child)
walk(d.screen().root)
if sys.argv[1:] == ["close"]:
    protocols, delete = d.intern_atom("WM_PROTOCOLS"), d.intern_atom("WM_DELETE_WINDOW")
    for w, _ in found:
        w.send_event(protocol.event.ClientMessage(window=w, client_type=protocols,
                                                  data=(32, [delete, X.CurrentTime, 0, 0, 0])))
    d.flush()
print(json.dumps([info for _, info in found]))
"""


# before a helper's own lines: PyGObject loads as the app loads it (desktop/linux.py), with the
# system's GObject introspection or the app's copy
PRELUDE = "import sys; sys.path.insert(0, sys.argv.pop(1)); import linux; linux.load_girepository()\n"


def helper_command(folder: Path, script: str, *args: object) -> list[str]:
    return [
        str(folder / "python" / "bin" / "python3"),
        "-s",
        "-B",
        "-c",
        PRELUDE + script,
        str(folder),
        *map(str, args),
    ]


def helper(folder: Path, script: str, *args: object) -> Any:
    """Run one of the helpers above on the app's Python; its JSON output."""
    out = subprocess.run(helper_command(folder, script, *args), capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[-500:])
    return json.loads(out.stdout)


def launchers(t: Target) -> list[int]:
    """The launchers this run started (the start script execs them): by the token in their
    environment, so a MangaVibe of yours running at the same time doesn't count."""
    out = subprocess.run(["pgrep", "-f", r"/launcher\.py"], capture_output=True, text=True)
    found: list[int] = []
    for pid in map(int, out.stdout.split()):
        try:
            if f"MANGAVIBE_TRY={t.token}".encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                found.append(pid)
        except OSError:
            pass
    return found


SCREENS = ROOT / "linux" / "build" / "screens"  # main() adds the kind: folder, appimage, tarball


def screenshot(name: str) -> None:
    shots = SCREENS
    shots.mkdir(parents=True, exist_ok=True)
    if shutil.which("import"):  # ImageMagick
        subprocess.run(["import", "-window", "root", str(shots / name)], capture_output=True)


def window_rounds(t: Target) -> None:
    """6-13: the window and the tray icon, as a person uses them."""
    folder = t.folder
    root = Path(tempfile.mkdtemp(prefix="mangavibe-window-")).resolve()
    data = root / "data"
    port = free_port()
    # GDK_BACKEND: the window must open on Xvfb, not on a real desktop (GTK finds WSLg's by itself)
    env = t.env(
        DATA_DIR=str(data),
        PORT=str(port),
        LIBRARY_PATHS=str(folder / "examples"),
        XDG_CONFIG_HOME=str(root / "config"),
        GDK_BACKEND="x11",
        START_WORKERS="0",
    )
    found = root / "tray.jsonl"
    output = open(root / "launcher-output.txt", "a")
    watcher = subprocess.Popen(helper_command(folder, WATCHER, found), stdout=output, stderr=subprocess.STDOUT)
    ok = False
    try:
        wait_until("the stand-in tray", lambda: '"ready"' in found.read_text(), 20)
        launcher = subprocess.Popen(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT)
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        wait_until("the launcher to load the page", lambda: times_up(data) >= 1, 30)
        wait_until(
            "the window", lambda: any(w["viewable"] and w["width"] >= 480 for w in helper(folder, X_WINDOWS)), 30
        )
        print("   its window:", helper(folder, X_WINDOWS))
        wait_until("the tray icon to register", lambda: '"service"' in found.read_text(), 30)
        item = json.loads([line for line in found.read_text().splitlines() if '"service"' in line][-1])
        menu = helper(folder, MENU, item["service"], item["path"])
        entries = {"Open MangaVibe", "Open in browser", "Start at login", "Open log folder", "Quit MangaVibe"}
        assert entries <= set(menu), menu
        print("6. Started: a window with MangaVibe in it, and a tray icon with its menu")
        time.sleep(3)  # the library page draws
        screenshot("window.png")

        subprocess.run(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT, timeout=30)
        assert launchers(t) == [launcher.pid], launchers(t)
        print("7. Started again: no second MangaVibe")

        helper(folder, X_WINDOWS, "close")
        wait_until("the window to hide", lambda: not any(w["viewable"] for w in helper(folder, X_WINDOWS)), 15)
        assert get(port, "/api/health")["ok"] and launcher.poll() is None
        subprocess.run(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT, timeout=30)
        wait_until("the window to come back", lambda: any(w["viewable"] for w in helper(folder, X_WINDOWS)), 15)
        print("8. Closing the window only hides it (the app keeps answering); starting MangaVibe shows it again")

        helper(folder, MENU, item["service"], item["path"], "Start at login")
        entry = root / "config" / "autostart" / "mangavibe.desktop"
        wait_until("the autostart entry", entry.is_file, 10)
        exec_line = next(line for line in entry.read_text().splitlines() if line.startswith("Exec="))
        # what starts it: the AppImage file itself (its folder is a new mount each time), else mangavibe
        assert exec_line[5:].endswith(" --tray") and t.program in exec_line, entry.read_text()
        wait_until("the tick", lambda: helper(folder, MENU, item["service"], item["path"])["Start at login"][1], 10)
        helper(folder, MENU, item["service"], item["path"], "Start at login")
        wait_until("the autostart entry to go", lambda: not entry.exists(), 10)
        print("9. Start at login writes and removes ~/.config/autostart/mangavibe.desktop")

        child = app_child(launcher)
        helper(folder, MENU, item["service"], item["path"], "Quit MangaVibe")
        assert launcher.wait(timeout=60) == 0
        wait_until("the port to be free", lambda: port_free(port), 20)
        assert stopped_clean(data), "the app wasn't stopped the clean way"
        assert child and subprocess.run(["kill", "-0", str(child)], capture_output=True).returncode != 0
        print("10. Quit in the tray menu: the app was stopped first, then everything closed")

        watcher.terminate()  # now a desktop without a tray (GNOME without the extension)
        watcher.wait(10)
        launcher = subprocess.Popen(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT)
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        wait_until("the window", lambda: any(w["viewable"] for w in helper(folder, X_WINDOWS)), 30)
        wait_until("the launcher to see it", lambda: times_up(data) >= 2, 30)  # rounds 12 and 13 count these
        assert "No tray icon on this desktop" in (data / "logs" / "mangavibe.log").read_text(errors="replace")
        helper(folder, X_WINDOWS, "close")
        assert launcher.wait(timeout=60) == 0
        wait_until("the port to be free", lambda: port_free(port), 20)
        assert stopped_clean(data), "the app wasn't stopped the clean way"
        print("11. Without a tray, closing the window quits MangaVibe (the app stopped the clean way)")

        launcher = subprocess.Popen(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT)
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        wait_until("the launcher to see it", lambda: times_up(data) >= 3, 30)
        launcher.send_signal(signal.SIGTERM)
        assert launcher.wait(timeout=60) == 0
        wait_until("the port to be free", lambda: port_free(port), 20)
        assert not helper(folder, X_WINDOWS)
        print("12. SIGTERM (logging out) with the window open: the app stopped, the window closed")

        launcher = subprocess.Popen(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT)
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        wait_until("the launcher to see it", lambda: times_up(data) >= 4, 30)
        launcher.send_signal(signal.SIGINT)  # Ctrl+C in the terminal it was started from
        assert launcher.wait(timeout=60) == 0
        wait_until("the port to be free", lambda: port_free(port), 20)
        assert stopped_clean(data), "the app wasn't stopped the clean way"
        print("13. Ctrl+C: the same clean stop")
        log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
        if "didn't end" in log:  # desktop/linux.py ended a process that hung after Quit: say where
            print("    NOTE: a quit MangaVibe had to be ended by its watchdog; where it hung:")
            print("\n".join((root / "launcher-output.txt").read_text(errors="replace").splitlines()[-60:]))
        ok = True
    finally:
        for pid in launchers(t):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if watcher.poll() is None:
            watcher.terminate()
        output.close()
        if not ok:
            screenshot("failed.png")
            for name in ("launcher-output.txt", "data/logs/mangavibe.log"):
                f = root / name
                if f.is_file():
                    print(f"\n----- {name} (end) -----\n" + "\n".join(f.read_text(errors="replace").splitlines()[-60:]))
    shutil.rmtree(root, ignore_errors=True)


def first_run_round(t: Target) -> None:
    """14: started the first time (no launcher.json, nothing from the environment), the window shows
    the first-run page and nothing starts until it is saved; quitting from there leaves nothing
    behind. Saving it is tested in tests/test_linux_app.py."""
    root = Path(tempfile.mkdtemp(prefix="mangavibe-first-")).resolve()
    data = root / "mangavibe"  # not there yet, as on a new computer
    env = t.env(DATA_DIR=str(data), XDG_CONFIG_HOME=str(root / "config"), GDK_BACKEND="x11")
    for name in ("PORT", "LIBRARY_PATHS"):
        env.pop(name, None)
    output = open(root / "launcher-output.txt", "a")
    ok, launcher = False, None
    try:
        launcher = subprocess.Popen(t.cmd, env=env, stdout=output, stderr=subprocess.STDOUT)
        wait_until(
            "the first-run window",
            lambda: any(w["viewable"] and w["width"] >= 480 for w in helper(t.folder, X_WINDOWS)),
            60,
        )
        time.sleep(3)
        screenshot("first-run.png")
        log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
        assert "first run: asking for the settings" in log, log
        assert app_child(launcher) is None, "the app started before the first-run page was saved"
        print("14. First start: the first-run page asks for the settings, nothing runs yet")
        launcher.send_signal(signal.SIGTERM)
        assert launcher.wait(timeout=30) == 0
        assert not (data / "launcher.json").exists()
        print("    Quit from the first-run page: nothing saved, nothing left running")
        ok = True
    finally:
        if launcher is not None and launcher.poll() is None:
            launcher.kill()
        output.close()
        if not ok:
            screenshot("first-run-failed.png")
            for f in (root / "launcher-output.txt", data / "logs" / "mangavibe.log"):
                if f.is_file():
                    end = "\n".join(f.read_text(errors="replace").splitlines()[-40:])
                    print(f"\n----- {f.name} (end) -----\n" + end)
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
