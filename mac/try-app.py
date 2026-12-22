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
What it has in common with the Linux one, with steps 1-5, is in desktop/trying.py.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "desktop"))
from trying import (  # noqa: E402 - from desktop/, put on the path above
    app_child,
    app_log,
    end_all,
    free_port,
    get,
    port_free,
    print_ends,
    stopped_clean,
    times_up,
    update_rounds,
    wait_until,
)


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
    update_rounds("mac", [str(program)], res, lambda **extra: {**os.environ, **extra})
    print("5. Quit with SIGTERM")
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

        child = app_child(pid)
        assert child, "the launcher has no app process"
        os.kill(pid, signal.SIGTERM)  # logging out sends the same Quit (applicationShouldTerminate)
        wait_until("MangaVibe to quit", lambda: not launcher_pids(app), 60)
        wait_until("the port to be free", lambda: port_free(port), 20)
        assert "MangaVibe stopped" in app_log(data) and stopped_clean(data), "the app wasn't stopped the clean way"
        assert subprocess.run(["kill", "-0", str(child)], capture_output=True).returncode != 0, "the app still runs"
        wait_until("the menu bar icon to go", lambda: not set(menu_bar_icons(res)) - icons_before, 20)
        print("8. Quit: the app was stopped first, then the window and the menu bar icon went")
        ok = True
    finally:
        end_all(launcher_pids(app))
        if not ok:
            subprocess.run(["screencapture", "-x", str(shots / "failed.png")], check=False)
            print_ends([data / "logs" / "mangavibe.log"])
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
        log = app_log(data)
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
        end_all(launcher_pids(app))
        if not ok:
            subprocess.run(["screencapture", "-x", str(shots / "first-run-failed.png")], check=False)
            print_ends([data / "logs" / "mangavibe.log"], 40)
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
