"""mac/make-app.py and desktop/mac.py (issue #375 step 2), the parts that run anywhere. The app itself
is built and tried on macOS runners (.github/workflows/mac.yml, mac/try-app.py)."""

import json
import plistlib
from pathlib import Path

import pytest

from app import updater
from tests.conftest import load_file

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    return load_file(name, ROOT / path)


make_app = _load("mv_make_app", "mac/make-app.py")
mac = _load("mv_mac_desktop", "desktop/mac.py")


def test_app_files_are_what_the_updater_compares():
    """Resources/base has copies of what INSTALLER_FILES["mac"] names, under the same names."""
    files = updater.INSTALLER_FILES["mac"]
    assert make_app.BASE_FILES == files
    for name in make_app.INSTALL_FILES:
        assert files[f"desktop/{name}"] == name and (ROOT / "desktop" / name).is_file()
    assert files["mac/make-app.py"] == "make-app.py" and files["mac/stub.c"] == "stub.c"
    assert (ROOT / "mac" / "stub.c") == make_app.STUB


def test_info_plist():
    p = make_app.info_plist("3.19.0-4-gabc1234")
    assert p["CFBundleShortVersionString"] == p["CFBundleVersion"] == "3.19.0"  # numbers only
    assert p["CFBundleExecutable"] == "MangaVibe" and p["CFBundleIconFile"] == "MangaVibe"
    assert p["CFBundleIdentifier"] == make_app.BUNDLE_ID and p["CFBundlePackageType"] == "APPL"
    assert plistlib.loads(plistlib.dumps(p)) == p  # writes as a real plist
    assert make_app.info_plist("abc1234")["CFBundleVersion"] == "0.0.0"  # a checkout without tags
    assert make_app.info_plist("3.20.0")["CFBundleVersion"] == "3.20.0"


@pytest.mark.parametrize(
    "machine, arch", [("arm64", "arm64"), ("aarch64", "arm64"), ("x86_64", "x86_64"), ("AMD64", "x86_64")]
)
def test_arch(machine, arch):
    assert make_app.arch_name(machine) == arch
    assert arch in make_app.PYTHON and arch in make_app.UV and arch in make_app.SEVENZIP


def test_downloads_are_pinned():
    for url, sha in (*make_app.PYTHON.values(), *make_app.UV.values(), *make_app.SEVENZIP.values()):
        assert url.startswith("https://github.com/") and len(sha) == 64


def test_the_apps_program():
    """MacOS/MangaVibe (mac/stub.c) runs the launcher on the app's Python in its own process, drops
    Finder's -psn_ argument, keeps bytecode out of the signed app and a terminal's PYTHONPATH out."""
    s = make_app.STUB.read_text()
    assert '"%s/python/lib/libpython3.12.dylib"' in s and "Py_BytesMain" in s
    assert '"%s/launcher.py"' in s and 'args[n++] = "-s"' in s
    assert '"-psn_", 5' in s and "PYTHONPYCACHEPREFIX" in s and "Library/Caches/MangaVibe" in s
    assert 'setenv("PYTHONHOME"' in s and 'unsetenv("PYTHONPATH")' in s
    cmd = make_app.stub_command("out", "arm64")
    assert cmd[0] == "clang" and ["-arch", "arm64"] == cmd[cmd.index("-arch") : cmd.index("-arch") + 2]
    assert f"-mmacosx-version-min={make_app.MIN_MACOS}" in cmd and "-Werror" in cmd


def test_the_app_runs_on_its_own_python(tmp_path, monkeypatch):
    """Inside the Mac app's program sys.executable is that program: the app itself runs on python3."""
    launcher = _load("mv_launcher_exe", "desktop/launcher.py")
    (tmp_path / "python" / "bin").mkdir(parents=True)
    (tmp_path / "python" / "bin" / "python3").write_text("")
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    monkeypatch.setattr(launcher.sys, "executable", str(tmp_path / "MacOS" / "MangaVibe"))
    assert launcher.python_exe(tmp_path) == str(tmp_path / "python" / "bin" / "python3")
    monkeypatch.setattr(launcher.sys, "executable", str(tmp_path / "python" / "bin" / "python3.12"))
    assert launcher.python_exe(tmp_path) == str(tmp_path / "python" / "bin" / "python3.12")  # already Python


def test_clear_refuses_other_folders(tmp_path):
    (tmp_path / "Documents").mkdir()
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path / "Documents")
    other = tmp_path / "Other.app" / "Contents"
    other.mkdir(parents=True)
    (other / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.other"}))
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path / "Other.app")
    assert other.exists()


def test_clear_removes_an_earlier_build(tmp_path):
    app = tmp_path / "MangaVibe.app"
    (app / "Contents" / "Resources" / "python").mkdir(parents=True)  # a build that stopped half way
    make_app.clear(app)
    assert not app.exists()
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(make_app.info_plist("1.0.0")))
    make_app.clear(app)
    assert not app.exists()


def test_is_macho(tmp_path):
    for magic in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):  # 64-bit, universal
        (tmp_path / "bin").write_bytes(magic + b"\0" * 12)
        assert make_app.is_macho(tmp_path / "bin")
    (tmp_path / "x.py").write_text("print(1)")
    assert not make_app.is_macho(tmp_path / "x.py")
    assert not make_app.is_macho(tmp_path / "missing")


def test_without_pyobjc_the_browser_opens(monkeypatch):
    """Anywhere but a Mac with PyObjC (here: this test's system), the launcher opens the browser and says why."""
    import sys

    if sys.platform == "darwin":
        pytest.skip("a Mac may have PyObjC")
    assert mac.tray_available() is False and mac.window_available() is False
    launcher = _load("mv_launcher_mac", "desktop/launcher.py")
    said = []
    monkeypatch.setattr(launcher, "log", said.append)
    monkeypatch.setattr(launcher, "INSTALL", ROOT / "desktop")
    assert launcher._desktop("darwin") is None
    assert said and said[-1].startswith(mac.NO_TRAY)
    sys.modules.pop("mac", None)


# ---------------- desktop/mac.py: the window and menu bar icon (step 3), without a screen ----------------


class FakeWindow:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):  # show, hide, load_url, destroy
        return lambda *a: self.calls.append((name, *a))


class FakeProc:
    def __init__(self):
        self.stopped = False

    def poll(self):
        return 0 if self.stopped else None


@pytest.fixture
def app(tmp_path):
    d = mac.Desktop(
        tmp_path / "MangaVibe.app" / "Contents" / "Resources", tmp_path, "http://localhost:8090/", lambda m: None
    )
    d.window = FakeWindow()
    return d


def test_closing_only_hides_the_window(app):
    assert app._on_closing() is False  # the close is cancelled
    import time

    for _ in range(50):
        if ("hide",) in app.window.calls:
            break
        time.sleep(0.02)
    assert ("hide",) in app.window.calls
    app.quitting = True
    assert app._on_closing() is True  # Quit: it may close


def test_page_is_loaded_once(app):
    app.on_up("http://localhost:8090/")
    app.on_up("http://localhost:8090/")  # after an update's restart: the page reconnects by itself
    assert app.window.calls == [("load_url", "http://localhost:8090/")]


def test_stop_everything_stops_the_app_the_clean_way(app):
    proc, asked = FakeProc(), []

    def stop_app(p):
        asked.append(p)
        p.stopped = True

    app.control.update(proc=proc, stop_app=stop_app)
    app._on_resized(1000, 700)
    app.stop_everything()
    assert asked == [proc] and app.control["stopping"] and app.quitting
    assert json.loads((app.data / "window.json").read_text())["width"] == 1000  # the size is kept
    app.stop_everything()  # a second Quit does nothing more
    assert asked == [proc]


def test_quit_while_the_app_restarts_leaves_nothing_running(app):
    """Quit while supervise() is starting the app again (after an update): the process ends right
    after, so stop_everything() waits for supervise() and stops the app it started."""
    import threading

    old, new, stopped = FakeProc(), FakeProc(), []
    old.stopped = True  # exited with 75 for the update
    app.control.update(proc=old, stop_app=lambda p: (stopped.append(p), setattr(p, "stopped", True)))
    started = threading.Event()

    def supervise():  # starts the new app just after Quit came, as launcher.supervise() would
        started.wait(5)
        app.control["proc"] = new

    app.supervisor = threading.Thread(target=supervise)
    app.supervisor.start()
    threading.Timer(0.1, started.set).start()
    app.stop_everything(wait=5)
    assert stopped == [new] and new.stopped


def test_full_screen_size_isnt_kept(app):
    app.screen_rects = [(0, 0, 1728, 1117)]
    app._on_resized(1200, 800)
    app._on_resized(1728, 1117)  # the green button: full screen
    assert (app.prefs["width"], app.prefs["height"]) == (1200, 800)


def test_size_and_place_are_remembered(app):
    app.screen_rects = [(0, 0, 1920, 1080)]
    app._on_resized(1000, 700)
    app._on_moved(40, 50)
    app._on_resized(200, 100)  # smaller than the window may be: not kept
    assert app._place() == (1000, 700, 40, 50)
    app._on_moved(5000, 50)  # on a display that is gone
    assert app._place() == (1000, 700, None, None)


def test_on_a_screen():
    rects = [(0, 0, 1440, 900), (1440, -200, 2560, 1440)]  # a second display, higher up
    assert mac.shared.on_a_screen(100, 100, 1000, rects)
    assert mac.shared.on_a_screen(2000, -150, 1000, rects)
    assert not mac.shared.on_a_screen(5000, 100, 1000, rects)
    assert mac.shared.on_a_screen(5000, 100, 1000, [])  # no screens known: where it was


def test_start_at_login(tmp_path, monkeypatch):
    """A LaunchAgent that opens the app through LaunchServices, in the menu bar only."""
    monkeypatch.setattr(mac.Path, "home", classmethod(lambda cls: tmp_path))
    res = tmp_path / "Applications" / "MangaVibe.app" / "Contents" / "Resources"
    assert not mac.autostart_on()
    mac.set_autostart(True, res)
    agent = tmp_path / "Library" / "LaunchAgents" / f"{mac.LOGIN_LABEL}.plist"
    p = plistlib.loads(agent.read_bytes())
    assert p["Label"] == mac.LOGIN_LABEL == make_app.BUNDLE_ID and p["RunAtLoad"]
    # by bundle id: the app may have run from the .dmg or a Gatekeeper copy when it was ticked
    assert p["ProgramArguments"] == ["/usr/bin/open", "-g", "-b", make_app.BUNDLE_ID, "--args", "--tray"]
    assert mac.autostart_on()
    mac.set_autostart(False, res)
    assert not mac.autostart_on() and not agent.exists()
    mac.set_autostart(False, res)  # already off


def test_second_start_shows_the_window(tmp_path):
    shown, quit_ = [], []
    listener = mac.shared.ShowListener(tmp_path, lambda: shown.append(1), lambda: quit_.append(1))
    listener.start()
    try:
        assert mac.ask_running_to_show(tmp_path) and shown == [1]
        assert mac.ask_running(tmp_path, "quit") and quit_ == [1]
    finally:
        listener.close()
    assert not (tmp_path / "launcher.port").exists()
    assert not mac.ask_running_to_show(tmp_path)  # nothing runs


# ---------------- the .dmg and the first-run page (step 4) ----------------


def test_dmg_layout_matches_its_background():
    """The icons sit where mac/dmg-background.py draws the arrow between them."""
    pytest.importorskip("PIL")
    bg = _load("mv_dmg_background", "mac/dmg-background.py")
    assert make_app.DMG_WINDOW == (bg.WIDTH, bg.HEIGHT) and make_app.DMG_ICON_SIZE == bg.ICON_SIZE
    assert make_app.DMG_ICONS == {"MangaVibe.app": bg.APP, "Applications": bg.APPLICATIONS}
    from PIL import Image

    for name, scale in (("dmg-background.png", 1), ("dmg-background@2x.png", 2)):
        assert Image.open(ROOT / "mac" / name).size == (bg.WIDTH * scale, bg.HEIGHT * scale)


def test_dmg_tools_are_pinned_with_hashes():
    lines = make_app.DMG_REQUIREMENTS.read_text().replace("\\\n", " ").splitlines()
    pins = [line for line in lines if line.strip() and not line.startswith("#")]
    assert {p.split("==")[0] for p in pins} == {"dmgbuild", "ds-store", "mac-alias"}
    assert all("--hash=sha256:" in p for p in pins)


def test_dmg_settings(tmp_path):
    s = make_app.dmg_settings(tmp_path / "MangaVibe.app")
    assert s["files"] == [str(tmp_path / "MangaVibe.app")] and s["symlinks"] == {"Applications": "/Applications"}
    assert s["background"].endswith("dmg-background.png") and s["window_rect"][1] == make_app.DMG_WINDOW
    assert json.loads(json.dumps(s))  # handed to dmgbuild as JSON
    assert make_app.dmg_name("3.20.0", "arm64") == "MangaVibe-3.20.0-mac-arm64.dmg"
    assert make_app.dmg_name("3.20.0", "x86_64") == "MangaVibe-3.20.0-mac-intel.dmg"


def test_first_run_is_asked_only_without_settings(tmp_path, monkeypatch):
    launcher = _load("mv_launcher_first", "desktop/launcher.py")
    for name in ("PORT", "LIBRARY_PATHS"):
        monkeypatch.delenv(name, raising=False)
    assert launcher.first_run_needed(tmp_path, mac)
    monkeypatch.setenv("PORT", "9000")  # a second MangaVibe, a test: the environment says it all
    assert not launcher.first_run_needed(tmp_path, mac)
    monkeypatch.delenv("PORT")
    (tmp_path / "mangavibe.db").write_text("")  # ran before with the defaults (--headless): may run now
    assert not launcher.first_run_needed(tmp_path, mac)
    (tmp_path / "mangavibe.db").unlink()
    (tmp_path / "launcher.json").write_text("{}")
    assert not launcher.first_run_needed(tmp_path, mac)
    import types

    assert not launcher.first_run_needed(tmp_path / "x", types.SimpleNamespace())  # Windows: the installer asks


def test_check_setup(tmp_path):
    free = lambda port: port != 8090  # 8090 is taken here
    ok = mac.shared.check_setup({"folders": [str(tmp_path), " "], "port": "9000", "lan": True}, free)
    assert ok == {"port": 9000, "library_paths": [str(tmp_path)], "host": "0.0.0.0"}
    assert mac.shared.check_setup({"folders": [], "port": 9000}, free)["host"] == "127.0.0.1"  # only this Mac
    assert "used by another program" in mac.shared.check_setup({"port": 8090}, free)["error"]
    assert "1 to 65535" in mac.shared.check_setup({"port": "x"}, free)["error"]
    assert "1 to 65535" in mac.shared.check_setup({"port": 70000}, free)["error"]
    assert "isn't there" in mac.shared.check_setup({"port": 9000, "folders": [str(tmp_path / "gone")]}, free)["error"]


def test_first_run_saves_once_then_starts(app, monkeypatch, tmp_path):
    app.first_run = True
    app.set_up.clear()
    app.data = tmp_path / "Application Support" / "MangaVibe"  # a new Mac: not there yet
    monkeypatch.setattr(mac.shared, "_port_free", lambda port: True)
    api = mac.SetupApi(app)
    assert api.save({"port": "nope"})["error"] and not app.set_up.is_set()
    assert api.save({"folders": [str(tmp_path)], "port": 9100, "lan": False}) == {"ok": True}
    assert app.url == "http://localhost:9100/"  # Open in browser: the chosen port, before it answers
    saved = json.loads((app.data / "launcher.json").read_text())
    assert saved == {"port": 9100, "library_paths": [str(tmp_path)], "host": "127.0.0.1"}
    assert app.set_up.is_set() and ("load_html", mac.shared.LOADING) in app.window.calls  # "Starting MangaVibe…"
    # the app's own pages get the same window.pywebview.api: they can't change the settings with it
    assert "error" in api.save({"folders": [], "port": 9200})
    assert json.loads((app.data / "launcher.json").read_text())["port"] == 9100
    assert api.choose_folders() == []


def test_closing_the_first_run_page_quits(app, monkeypatch):
    quits = []
    monkeypatch.setattr(app, "quit", lambda: quits.append(1))
    app.set_up.clear()
    assert app._on_closing() is False and quits == [1]


def test_try_app_waits_for_the_launchers_line():
    """desktop/trying.py waits for the lines the launcher logs: when it has seen the app answer, and when it stops."""
    trying = _load("mv_trying", "desktop/trying.py")
    for script in ("mac/try-app.py", "linux/try-app.py"):  # they find it, and all they import from it
        assert _load("mv_try_app", script).update_rounds
    assert 'log("Stopping MangaVibe, as the system asked")' in (ROOT / "desktop" / "launcher.py").read_text()
    message = trying.UP_LINE.removeprefix("[launcher] ")  # log() puts "[launcher] " before each message
    assert f'log(f"{message}' in (ROOT / "desktop" / "launcher.py").read_text()
