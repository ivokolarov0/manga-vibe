"""Go through what MangaVibe.app does with updates (issue #375 step 2), on a Mac, with a data
folder of its own (your MangaVibe's data isn't touched):

    python3 mac/try-app.py                       # mac/build/MangaVibe.app
    python3 mac/try-app.py /Applications/MangaVibe.app

1. It starts (Contents/MacOS/MangaVibe --headless) and answers, as a Mac app ("install": "mac").
2. An update: a downloaded version in DATA_DIR/code/<sha> with code/current pointing at it, as
   app/updater.py leaves it. After the app restarts, the launcher runs that version and the version
   marks itself started (.ok).
3. SIGTERM (logging out, `kill`) stops the app and the launcher cleanly; opened again without
   code/current, it runs the code that came with the app (going back).
4. A broken version: it fails to start 3 times, then the launcher goes back to the one before it
   (code/failed, code/current).
5. Quit with SIGTERM.
6. Opened as Finder opens it (`open`, LaunchServices): MangaVibe in the Dock, its window and the menu
   bar icon (screenshots in mac/build/screens).
7. Opened again: no second MangaVibe starts, the window comes forward.
8. Quit (SIGTERM, as logging out): the app is stopped first, then everything closes.
9. Opened the first time (no launcher.json): the first-run page, nothing running yet.
10. Quit from there: nothing saved, nothing left running.
--no-window leaves out 6-10. With --dmg and a .dmg instead of an app, it first opens the .dmg
(0: screenshot of its window), copies the app out as a person does, and tries that copy.

In step 2 the app is restarted the hard way (its process is killed), which the launcher treats like
a crash and starts it again; a real update exits with 75 instead, and the result is the same.
Also used by .github/workflows/mac.yml. Exits non-zero at the first step that goes wrong.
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
SHA_GOOD, SHA_BAD = "1" * 40, "2" * 40
type Launcher = subprocess.Popen[bytes]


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


def app_child(launcher: Launcher) -> int | None:
    """The app process the launcher started (python -m uvicorn), or None."""
    out = subprocess.run(["pgrep", "-P", str(launcher.pid)], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


UP_LINE = "[launcher] MangaVibe answers at "  # desktop/launcher.py supervise(), once it has seen the app answer


def times_up(data: Path) -> int:
    """How often the launcher has seen the app answer, from its log."""
    try:
        return (data / "logs" / "mangavibe.log").read_text(errors="replace").count(UP_LINE)
    except OSError:
        return 0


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


def a_version(code: Path, res: Path, sha: str, base_sha: str, broken: bool = False) -> Path:
    """DATA_DIR/code/<sha> as the updater leaves a download: the code and .image (the app it was made for)."""
    d = code / sha
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(res / "app", d / "app", ignore=skip)
    shutil.copytree(res / "examples", d / "examples", ignore=skip)
    (d / ".image").write_text(base_sha + "\n")
    if broken:
        (d / "app" / "main.py").write_text("raise SystemExit('a broken version')\n")
    return d


def from_dmg(dmg: Path) -> Path:
    """Install from the .dmg as a person does: open it (a screenshot of its Finder window), check it
    holds the app and an Applications shortcut, copy the app out, eject. Returns the copied app."""
    shots = ROOT / "mac" / "build" / "screens"
    shots.mkdir(parents=True, exist_ok=True)
    out = subprocess.run(["hdiutil", "attach", str(dmg)], capture_output=True, text=True, check=True).stdout
    volume = Path(out.strip().splitlines()[-1].split("\t")[-1].strip())
    try:
        assert (volume / "MangaVibe.app" / "Contents" / "MacOS" / "MangaVibe").is_file(), "no MangaVibe.app"
        assert os.readlink(volume / "Applications") == "/Applications", "no Applications shortcut"
        hidden = [p.name for p in volume.iterdir() if p.name.startswith(".")]
        # dmgbuild's .background.tiff
        assert any(n.startswith(".background") for n in hidden), f"no background: {hidden}"
        subprocess.run(["open", str(volume)], check=True)
        time.sleep(4)
        subprocess.run(["screencapture", "-x", str(shots / "dmg.png")], check=False)
        apps = Path(tempfile.mkdtemp(prefix="mangavibe-apps-")).resolve()
        subprocess.run(["ditto", str(volume / "MangaVibe.app"), str(apps / "MangaVibe.app")], check=True)
    finally:
        close = f'tell application "Finder" to close (every window whose name is "{volume.name}")'
        subprocess.run(["osascript", "-e", close], capture_output=True)
        subprocess.run(["hdiutil", "detach", str(volume), "-force"], capture_output=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(apps / "MangaVibe.app")], check=True)
    print(f"0. The .dmg has the app and an Applications shortcut; copied to {apps}")
    return apps / "MangaVibe.app"


def main() -> None:
    given = [a for a in sys.argv[1:] if not a.startswith("--")]
    copied = None
    if "--dmg" in sys.argv:
        dmgs = [Path(given[0])] if given else sorted((ROOT / "mac" / "build").glob("MangaVibe-*.dmg"))
        if not dmgs:
            sys.exit("No .dmg given or in mac/build. Build one with: python3 mac/make-app.py --dmg")
        app = copied = from_dmg(dmgs[-1].resolve())
    else:
        app = Path(given[0] if given else ROOT / "mac" / "build" / "MangaVibe.app").resolve()
    res = app / "Contents" / "Resources"
    program = app / "Contents" / "MacOS" / "MangaVibe"
    if not program.is_file():
        sys.exit(f"No MangaVibe.app at {app}. Build it with: python3 mac/make-app.py")
    base_sha = (res / "base" / "sha").read_text().strip()
    data = Path(tempfile.mkdtemp(prefix="mangavibe-try-")).resolve()
    code = data / "code"
    port = free_port()
    env = {
        **os.environ,
        "DATA_DIR": str(data),
        "PORT": str(port),
        "LIBRARY_PATHS": str(res / "examples"),
        "AUTO_UPDATE": "1",
        "START_WORKERS": "0",
    }
    print(f"Data folder {data}, port {port}")
    output = open(data / "launcher-output.txt", "a")
    running: list[Launcher] = []

    def start() -> Launcher:
        running.append(subprocess.Popen([str(program), "--headless"], env=env, stdout=output, stderr=subprocess.STDOUT))
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        return running[-1]

    def stop(launcher: Launcher) -> None:
        """What logging out or `kill` does: SIGTERM to the launcher, which stops the app first."""
        launcher.send_signal(signal.SIGTERM)
        rc = launcher.wait(timeout=60)
        assert rc == 0, f"the launcher ended with {rc}"
        wait_until("the port to be free", lambda: socket.socket().connect_ex(("127.0.0.1", port)) != 0, 20)

    ok = False
    try:
        launcher = start()
        u = get(port, "/api/update")
        assert u["install"] == "mac" and u["supported"], u
        assert u["current"]["builtin"], u
        print("1. Started: a Mac app, running the code that came with it")

        good = a_version(code, res, SHA_GOOD, base_sha)
        (code / "current").write_text(SHA_GOOD + "\n")
        restart_app(launcher, data)  # while it runs, as after an update
        wait_until("the downloaded version to run", lambda: get(port, "/api/update")["current"]["sha"] == SHA_GOOD)
        wait_until("the downloaded version to mark itself started", lambda: (good / ".ok").exists(), 30)
        print("2. Updated: the downloaded version runs and is marked as started")

        stop(launcher)  # the launcher gives up after 3 crashes in 10 minutes: quit and open it again from here
        print("   SIGTERM stopped the app and the launcher")
        (code / "current").unlink()
        launcher = start()
        assert get(port, "/api/update")["current"]["builtin"]
        print("3. Went back to the code that came with the app")

        stop(launcher)
        a_version(code, res, SHA_BAD, base_sha, broken=True)
        (code / "previous").write_text(SHA_GOOD + "\n")
        (code / "current").write_text(SHA_BAD + "\n")
        launcher = start()  # answers once the launcher has given up on the broken version
        assert get(port, "/api/update")["current"]["sha"] == SHA_GOOD
        assert (code / "failed").read_text().strip() == SHA_BAD
        assert (code / "current").read_text().strip() == SHA_GOOD
        assert (code / SHA_BAD / ".tries").read_text().strip() == "3"
        print("4. A broken version failed 3 times; the launcher went back to the one before it")

        stop(launcher)
        print("5. Quit with SIGTERM")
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
    if "--no-window" not in sys.argv:
        window_round(app, res)
        first_run_round(app, res)
    # running it wrote nothing into the app: its signature still holds (Gatekeeper checks it)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    if copied is not None:
        shutil.rmtree(copied.parent, ignore_errors=True)
    print("All good")


# ---------------- the window and the menu bar icon (step 3) ----------------

BUNDLE_ID = "io.github.ivokolarov0.mangavibe"
MENU_BAR_LAYER = 25  # kCGStatusWindowLevel: menu bar icons
# run with the app's own Python (it has PyObjC): every window on the screen, as JSON
WINDOWS = """import json, Quartz
found = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID)
print(json.dumps([{"owner": w.get("kCGWindowOwnerName"), "pid": int(w["kCGWindowOwnerPID"]),
                   "number": int(w["kCGWindowNumber"]), "layer": int(w["kCGWindowLayer"]),
                   "onscreen": bool(w.get("kCGWindowIsOnscreen", 0)),
                   "width": int(w["kCGWindowBounds"]["Width"]), "height": int(w["kCGWindowBounds"]["Height"])}
                  for w in found]))
"""


def launcher_pids(app: Path) -> list[int]:
    """The launchers running from this app: its program runs the launcher in its own process."""
    out = subprocess.run(["pgrep", "-f", f"{app}/Contents/MacOS/MangaVibe"], capture_output=True, text=True)
    return [int(p) for p in out.stdout.split()]


def all_windows(res: Path) -> list[dict[str, Any]]:
    """Every window, asked with the app's Python, which must not write bytecode into the signed app."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}  # no conda/pyenv PYTHONHOME
    out = subprocess.run(
        [str(res / "python" / "bin" / "python3"), "-s", "-B", "-c", WINDOWS],
        capture_output=True,
        text=True,
        check=True,
        env={**env, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    return json.loads(out.stdout)


def windows_of(res: Path, pid: int) -> list[dict[str, Any]]:
    return [w for w in all_windows(res) if w["pid"] == pid]


def menu_bar_icons(res: Path) -> dict[int, dict[str, Any]]:
    """The menu bar icons' windows on the screen: up to macOS 15 the app's own, since macOS 26 Control
    Center's (which keeps an icon's window, off the screen, after the app has quit)."""
    return {w["number"]: w for w in all_windows(res) if w["layer"] == MENU_BAR_LAYER and w["onscreen"]}


def window_round(app: Path, res: Path) -> None:
    """Open the app as Finder does (LaunchServices), with a data folder of its own; check the Dock
    name, the window, the menu bar icon and a second open; quit with SIGTERM. Screenshots go to
    mac/build/screens (the workflow keeps them)."""
    shots = ROOT / "mac" / "build" / "screens"
    shots.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="mangavibe-window-")).resolve()
    port = free_port()
    env = {"DATA_DIR": str(data), "PORT": str(port), "LIBRARY_PATHS": str(res / "examples")}
    opened = ["open", "-a", str(app), *[a for k, v in env.items() for a in ("--env", f"{k}={v}")]]
    ok = False
    pid = None
    icons_before = set(menu_bar_icons(res))
    try:
        subprocess.run(opened, check=True)
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        wait_until("the launcher to load the page", lambda: times_up(data) >= 1, 30)
        pids = launcher_pids(app)
        assert len(pids) == 1, pids
        pid = pids[0]
        info = subprocess.run(
            ["lsappinfo", "info", "-only", "name", "-only", "bundlepath", "-app", BUNDLE_ID],
            capture_output=True,
            text=True,
        ).stdout
        print("LaunchServices:", " ".join(info.split()))
        assert '"LSDisplayName"="MangaVibe"' in info, info  # not "Python"
        print("macOS", subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True).stdout.strip())
        wait_until(
            "the window",
            lambda: any(w["layer"] == 0 and w["onscreen"] and w["width"] >= 480 for w in windows_of(res, pid)),
            30,
        )
        wait_until("the menu bar icon", lambda: set(menu_bar_icons(res)) - icons_before, 30)
        icons = menu_bar_icons(res)
        print("   its menu bar icon:", [(icons[n]["owner"], icons[n]["width"]) for n in set(icons) - icons_before])
        print("6. Opened as MangaVibe: a window and a menu bar icon")
        time.sleep(4)  # the library page draws its covers
        subprocess.run(["screencapture", "-x", str(shots / "window.png")], check=False)

        subprocess.run(["open", "-a", str(app)], check=True)  # opened again: the same MangaVibe comes forward
        time.sleep(3)
        assert launcher_pids(app) == [pid], launcher_pids(app)
        assert any(w["layer"] == 0 and w["onscreen"] for w in windows_of(res, pid))
        print("7. Opened again: no second MangaVibe, its window comes forward")

        child = int(subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()[0])
        os.kill(pid, signal.SIGTERM)  # logging out sends the same Quit (applicationShouldTerminate)
        wait_until("MangaVibe to quit", lambda: not launcher_pids(app), 60)
        wait_until("the port to be free", lambda: socket.socket().connect_ex(("127.0.0.1", port)) != 0, 20)
        log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
        assert "MangaVibe stopped" in log and "Application shutdown complete" in log.split("Quitting MangaVibe")[-1], (
            "the app wasn't stopped the clean way"
        )
        assert subprocess.run(["kill", "-0", str(child)], capture_output=True).returncode != 0, "the app still runs"
        wait_until("the menu bar icon to go", lambda: not set(menu_bar_icons(res)) - icons_before, 20)
        print("8. Quit: the app was stopped first, then the window and the menu bar icon went")
        ok = True
    finally:
        for p in launcher_pids(app):
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        if not ok:
            subprocess.run(["screencapture", "-x", str(shots / "failed.png")], check=False)
            f = data / "logs" / "mangavibe.log"
            if f.is_file():
                end = "\n".join(f.read_text(errors="replace").splitlines()[-80:])
                print("\n----- logs/mangavibe.log (end) -----\n" + end)
    shutil.rmtree(data, ignore_errors=True)


def first_run_round(app: Path, res: Path) -> None:
    """Opened for the first time (no launcher.json, nothing from the environment): the window shows
    the first-run page (screenshot first-run.png) and nothing starts until it is saved; quitting from
    there leaves nothing behind. Saving it is tested in tests/test_mac_app.py."""
    shots = ROOT / "mac" / "build" / "screens"
    root = Path(tempfile.mkdtemp(prefix="mangavibe-first-")).resolve()
    data = root / "MangaVibe"  # not there yet, as on a new Mac
    ok = False
    try:
        subprocess.run(["open", "-a", str(app), "--env", f"DATA_DIR={data}"], check=True)
        wait_until("the launcher to start", lambda: launcher_pids(app), 30)
        pid = launcher_pids(app)[0]
        wait_until(
            "the first-run window",
            lambda: any(w["layer"] == 0 and w["onscreen"] and w["width"] >= 480 for w in windows_of(res, pid)),
            30,
        )
        time.sleep(3)
        subprocess.run(["screencapture", "-x", str(shots / "first-run.png")], check=False)
        log = (data / "logs" / "mangavibe.log").read_text(errors="replace")
        assert "first run: asking for the settings" in log, log
        assert not subprocess.run(["pgrep", "-P", str(pid)], capture_output=True).stdout.strip(), (
            "the app started before the first-run page was saved"
        )
        print("9. First start: the first-run page asks for the settings, nothing runs yet")
        os.kill(pid, signal.SIGTERM)
        wait_until("MangaVibe to quit", lambda: not launcher_pids(app), 30)
        assert not (data / "launcher.json").exists()
        print("10. Quit from the first-run page: nothing saved, nothing left running")
        ok = True
    finally:
        for p in launcher_pids(app):
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        if not ok:
            subprocess.run(["screencapture", "-x", str(shots / "first-run-failed.png")], check=False)
            f = data / "logs" / "mangavibe.log"
            if f.is_file():
                end = "\n".join(f.read_text(errors="replace").splitlines()[-40:])
                print("\n----- logs/mangavibe.log (end) -----\n" + end)
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
