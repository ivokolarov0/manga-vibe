"""mac/make-app.py and desktop/mac.py (issue #375 step 2), the parts that run anywhere. The app itself
is built and tried on macOS runners (.github/workflows/mac.yml, mac/try-app.py)."""
import importlib.util
import json
import plistlib
from pathlib import Path

import pytest

from app import updater

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


make_app = _load("mv_make_app", "mac/make-app.py")
mac = _load("mv_mac_desktop", "desktop/mac.py")


def test_app_files_are_what_the_updater_compares():
    """Resources/base has copies of what INSTALLER_FILES["mac"] names, under the same names."""
    files = updater.INSTALLER_FILES["mac"]
    for name in make_app.INSTALL_FILES:
        assert files[f"desktop/{name}"] == name and (ROOT / "desktop" / name).is_file()
    assert files["mac/make-app.py"] == "make-app.py" and files["mac/stub.c"] == "stub.c"
    assert set(files.values()) == {*make_app.INSTALL_FILES, "make-app.py", "stub.c"}
    assert (ROOT / "mac" / "stub.c") == make_app.STUB


def test_info_plist():
    p = make_app.info_plist("3.19.0-4-gabc1234")
    assert p["CFBundleShortVersionString"] == p["CFBundleVersion"] == "3.19.0"  # numbers only
    assert p["CFBundleExecutable"] == "MangaVibe" and p["CFBundleIconFile"] == "MangaVibe"
    assert p["CFBundleIdentifier"] == make_app.BUNDLE_ID and p["CFBundlePackageType"] == "APPL"
    assert plistlib.loads(plistlib.dumps(p)) == p  # writes as a real plist
    assert make_app.info_plist("abc1234")["CFBundleVersion"] == "0.0.0"  # a checkout without tags
    assert make_app.info_plist("3.20.0")["CFBundleVersion"] == "3.20.0"


@pytest.mark.parametrize("machine, arch", [("arm64", "arm64"), ("aarch64", "arm64"), ("x86_64", "x86_64"),
                                           ("AMD64", "x86_64")])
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
    assert cmd[0] == "clang" and ["-arch", "arm64"] == cmd[cmd.index("-arch"):cmd.index("-arch") + 2]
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
    d = mac.Desktop(tmp_path / "MangaVibe.app" / "Contents" / "Resources", tmp_path, "http://localhost:8090/",
                    lambda m: None)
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
    app.screen_sizes = [(1728, 1117)]
    app._on_resized(1200, 800)
    app._on_resized(1728, 1117)  # the green button: full screen
    assert (app.prefs["width"], app.prefs["height"]) == (1200, 800)


def test_size_and_place_are_remembered(app, monkeypatch):
    monkeypatch.setattr(mac, "screens", lambda: [(0, 0, 1920, 1080)])
    app._on_resized(1000, 700)
    app._on_moved(40, 50)
    app._on_resized(200, 100)  # smaller than the window may be: not kept
    assert app._place() == (1000, 700, 40, 50)
    app._on_moved(5000, 50)  # on a display that is gone
    assert app._place() == (1000, 700, None, None)


def test_on_a_screen():
    rects = [(0, 0, 1440, 900), (1440, -200, 2560, 1440)]  # a second display, higher up
    assert mac.on_a_screen(100, 100, 1000, rects)
    assert mac.on_a_screen(2000, -150, 1000, rects)
    assert not mac.on_a_screen(5000, 100, 1000, rects)
    assert mac.on_a_screen(5000, 100, 1000, [])  # no screens known: where it was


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
    listener = mac._ShowListener(tmp_path, lambda: shown.append(1), lambda: quit_.append(1))
    listener.start()
    try:
        assert mac.ask_running_to_show(tmp_path) and shown == [1]
        assert mac.ask_running(tmp_path, "quit") and quit_ == [1]
    finally:
        listener.close()
    assert not (tmp_path / "launcher.port").exists()
    assert not mac.ask_running_to_show(tmp_path)  # nothing runs


def test_try_app_waits_for_the_launchers_line():
    """mac/try-app.py waits for the line the launcher logs once it has seen the app answer."""
    try_app = _load("mv_try_app", "mac/try-app.py")
    message = try_app.UP_LINE.removeprefix("[launcher] ")  # log() puts "[launcher] " before each message
    assert f'log(f"{message}' in (ROOT / "desktop" / "launcher.py").read_text()
