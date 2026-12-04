"""desktop/launcher.py (issues #365, #375, #376): which code it runs, the same rules as
docker/entrypoint.sh, on Windows, Mac and Linux."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("mangavibe_launcher", ROOT / "desktop" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)

BASE = "b" * 40
SHA1, SHA2 = "1" * 40, "2" * 40


@pytest.fixture
def code(tmp_path):
    return tmp_path / "code"


def version(code, sha, image=BASE, ok=False, tries=None):
    d = code / sha
    (d / "app").mkdir(parents=True)
    (d / "app" / "main.py").write_text("")
    if image is not None:
        (d / ".image").write_text(image + "\n")
    if ok:
        (d / ".ok").write_text("x")
    if tries is not None:
        (d / ".tries").write_text(f"{tries}\n")
    return d


def pick(code, base=BASE, auto_update=True):
    said = []
    return launcher.pick_code(code, base, auto_update, say=said.append), said


def test_no_download_runs_the_install(code):
    code.mkdir()
    assert pick(code) == (None, [])


def test_started_version_runs(code):
    d = version(code, SHA1, ok=True)
    (code / "current").write_text(SHA1 + "\n")
    assert pick(code)[0] == d
    assert not (d / ".tries").exists()  # a version that once started isn't counted


def test_new_version_counts_its_tries(code):
    d = version(code, SHA1)
    (code / "current").write_text(SHA1)
    assert pick(code)[0] == d
    assert pick(code)[0] == d
    assert (d / ".tries").read_text().strip() == "2"


def test_version_that_never_started_goes_back_to_previous(code):
    version(code, SHA1, ok=True)
    version(code, SHA2, tries=3)
    (code / "current").write_text(SHA2)
    (code / "previous").write_text(SHA1)
    d, said = pick(code)
    assert d == code / SHA1
    assert (code / "current").read_text().strip() == SHA1
    assert (code / "failed").read_text().strip() == SHA2
    assert "did not start 3 times" in said[0]


def test_failed_version_without_good_previous_runs_the_install(code):
    version(code, SHA1)  # previous never started either
    version(code, SHA2, tries=3)
    (code / "current").write_text(SHA2)
    (code / "previous").write_text(SHA1)
    assert pick(code)[0] is None
    assert not (code / "current").exists()
    assert (code / "failed").read_text().strip() == SHA2


def test_newer_installer_runs_its_own_code(code):
    """A download made for another install is dropped, like a download made for an older image."""
    version(code, SHA1, image="a" * 40, ok=True)
    (code / "current").write_text(SHA1)
    d, said = pick(code)
    assert d is None and not (code / "current").exists()
    assert "New installer" in said[0]


def test_unknown_install_keeps_the_download(code):
    """An install without base\\sha (a local build) can't tell, so it keeps the download, as the entrypoint does."""
    d = version(code, SHA1, image=None, ok=True)
    (code / "current").write_text(SHA1)
    assert pick(code, base="")[0] == d


def test_auto_update_off_runs_the_install(code):
    version(code, SHA1, ok=True)
    (code / "current").write_text(SHA1)
    assert pick(code, auto_update=False)[0] is None
    assert (code / "current").exists()  # switching it back on runs the download again


@pytest.mark.parametrize("bad", ["..", "../x", "a\\..\\b", ""])
def test_odd_current_is_ignored(code, bad):
    code.mkdir()
    (code / "current").write_text(bad)
    assert pick(code, base="")[0] is None


def test_after_exit():
    after = launcher.after_exit
    assert after(launcher.RESTART_EXIT, None, True, [], 0) == "restart"  # an update or going back
    assert after(0, None, True, [], 0) == "stop"  # stopped on purpose
    assert after(1, None, False, [], 0) == "stop"  # the install's own code doesn't start


def test_after_exit_retries_a_new_version(code):
    d = version(code, SHA1)
    assert launcher.after_exit(1, d, False, [], 0) == "restart"  # pick_code() counts the tries
    (d / ".ok").write_text("x")
    assert launcher.after_exit(1, d, False, [], 0) == "stop"


def test_after_exit_gives_up_on_repeated_crashes():
    after = launcher.after_exit
    assert after(1, None, True, [], 1000) == "restart"
    assert after(1, None, True, [900], 1000) == "restart"
    assert after(1, None, True, [800, 900], 1000) == "stop"  # the third crash in 10 minutes
    assert after(1, None, True, [100, 200], 1000) == "restart"  # long ago


def test_settings(tmp_path, monkeypatch):
    for name in ("PORT", "LIBRARY_PATHS", "HOST"):
        monkeypatch.delenv(name, raising=False)
    opts = launcher.settings(tmp_path)
    assert opts["port"] == 8090 and opts["host"] == "127.0.0.1" and opts["open_browser"]  # only this PC
    assert opts["library_paths"] == [str(Path.home() / "Manga")]  # nothing said about folders
    (tmp_path / "launcher.json").write_text('{"port": 8090, "library_paths": []}', encoding="utf-8")
    opts = launcher.settings(tmp_path)
    assert opts["library_paths"] == []  # the installer: none chosen, added later in Settings
    env = launcher.app_env(tmp_path, opts, tmp_path)
    assert env["LIBRARY_PATHS"] == ","  # an empty list to the app (empty would mean its /manga)
    (tmp_path / "launcher.json").write_text('{"port": 9000, "library_paths": ["D:\\\\Manga", " "], '
                                            '"open_browser": false}', encoding="utf-8")
    opts = launcher.settings(tmp_path)
    assert (opts["port"], opts["library_paths"], opts["open_browser"]) == (9000, ["D:\\Manga"], False)
    monkeypatch.setenv("PORT", "9100")
    monkeypatch.setenv("LIBRARY_PATHS", "E:\\A, E:\\B")
    opts = launcher.settings(tmp_path)
    assert (opts["port"], opts["library_paths"]) == (9100, ["E:\\A", "E:\\B"])


def test_broken_settings_file_uses_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    (tmp_path / "launcher.json").write_text("{not json", encoding="utf-8")
    assert launcher.settings(tmp_path)["port"] == 8090


def test_app_env(tmp_path):
    install = tmp_path / "install"
    (install / "tools").mkdir(parents=True)
    app_dir = tmp_path / "code" / SHA1
    (app_dir / "deps").mkdir(parents=True)
    opts = {"port": 9000, "host": "0.0.0.0", "library_paths": ["D:\\A", "D:\\B"]}
    env = launcher.app_env(tmp_path / "data", opts, app_dir, install=install)
    assert env["DATA_DIR"] == str(tmp_path / "data") and env["PORT"] == "9000"
    assert env["LIBRARY_PATHS"] == "D:\\A,D:\\B"
    assert env["MANGAVIBE_INSTALL"] == str(install)
    assert env["PATH"].split(launcher.os.pathsep)[0] == str(install / "tools")  # 7-Zip is found first
    assert env["PYTHONPATH"] == str(app_dir / "deps")
    cmd = launcher.app_command(app_dir, opts)
    assert cmd[1:5] == ["-s", "-m", "uvicorn", "app.main:app"] and str(app_dir) in cmd
    assert env["PYTHONNOUSERSITE"] == "1"  # packages from `pip install --user` stay out


@pytest.mark.parametrize("port", ["80900", "0", "-1", "abc"])
def test_bad_port_uses_the_default(tmp_path, monkeypatch, port):
    monkeypatch.setenv("PORT", port)
    assert launcher.settings(tmp_path)["port"] == 8090


@pytest.mark.parametrize("host, reach", [("0.0.0.0", "127.0.0.1"), ("127.0.0.1", "127.0.0.1"),
                                         ("localhost", "127.0.0.1"), ("::", "::1"),
                                         ("192.168.1.10", "192.168.1.10")])
def test_the_app_is_checked_where_it_listens(host, reach):
    assert launcher.reach_at(host) == reach


def test_url_brackets_ipv6():
    assert launcher._url("::", 8090, "/api/health") == "http://[::1]:8090/api/health"
    assert launcher._url("0.0.0.0", 8090) == "http://127.0.0.1:8090"


def test_log_keeps_writing_when_it_cant_be_moved(tmp_path, monkeypatch):
    """Another program has the full log open, so Windows won't rename it: lines still go into it."""
    monkeypatch.setattr(launcher, "LOG_MAX", 100)
    monkeypatch.setattr(sys, "stdout", None)

    def refuse(*a):
        raise PermissionError("in use")

    monkeypatch.setattr(launcher.os, "replace", refuse)
    f = launcher.LogFile(tmp_path / "logs")
    for i in range(40):
        f.write(f"line {i:02d} with some text")
    f.f.close()
    assert "line 39" in (tmp_path / "logs" / "mangavibe.log").read_text(encoding="utf-8")


def test_log_file_starts_again_when_full(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "LOG_MAX", 100)
    monkeypatch.setattr(sys, "stdout", None)
    f = launcher.LogFile(tmp_path / "logs")
    for i in range(20):
        f.write(f"line {i:02d} with some text")
    f.f.close()
    assert (tmp_path / "logs" / "mangavibe.1.log").exists()
    assert (tmp_path / "logs" / "mangavibe.log").stat().st_size <= 200


def _make_folder():
    spec = importlib.util.spec_from_file_location("mv_make_folder", ROOT / "windows" / "make-folder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_make_folder_runs_again_after_a_failed_build(tmp_path):
    """A build that stopped half way (no base/sha yet) is cleared, not refused."""
    mf = _make_folder()
    dest = tmp_path / "MangaVibe"
    (dest / "python").mkdir(parents=True)
    (dest / "tools").mkdir()
    mf.clear(dest)
    assert list(dest.iterdir()) == []


def test_make_folder_refuses_another_folder(tmp_path):
    mf = _make_folder()
    (tmp_path / "Documents").mkdir()
    with pytest.raises(SystemExit):
        mf.clear(tmp_path)


# ---------------- Windows, Mac and Linux (issue #375 step 1) ----------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("DATA_DIR", "LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(launcher.Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def test_data_dir_per_platform(home, monkeypatch):
    assert launcher.data_dir("win32") == home / "AppData" / "Local" / "MangaVibe"
    assert launcher.data_dir("darwin") == home / "Library" / "Application Support" / "MangaVibe"
    assert launcher.data_dir("linux") == home / ".local" / "share" / "mangavibe"
    monkeypatch.setenv("LOCALAPPDATA", str(home / "local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "xdg"))
    assert launcher.data_dir("win32") == home / "local" / "MangaVibe"
    assert launcher.data_dir("linux") == home / "xdg" / "mangavibe"
    monkeypatch.setenv("DATA_DIR", str(home / "mine"))  # always wins
    for platform in ("win32", "darwin", "linux"):
        assert launcher.data_dir(platform) == home / "mine"


def test_log_dir_per_platform(home, monkeypatch):
    data = launcher.data_dir("darwin")
    assert launcher.log_dir(data, "darwin") == home / "Library" / "Logs" / "MangaVibe"  # Console.app finds it
    assert launcher.log_dir(data, "win32") == data / "logs"
    assert launcher.log_dir(data, "linux") == data / "logs"
    monkeypatch.setenv("DATA_DIR", str(home / "mine"))  # a second MangaVibe's log stays with its data
    assert launcher.log_dir(home / "mine", "darwin") == home / "mine" / "logs"


def test_desktop_module_per_platform(monkeypatch, tmp_path):
    """Each platform loads its own window module next to the launcher; without one, the browser."""
    from app import updater
    platforms = {"win32": "windows", "darwin": "mac", "linux": "linux", "freebsd14": "linux"}
    for platform, name in platforms.items():
        assert launcher.desktop_module(platform) == name
        # the updater compares the same platform's files: a changed window module needs its new installer
        assert f"desktop/{name}.py" in updater.INSTALLER_FILES[name]
    monkeypatch.setattr(launcher, "INSTALL", tmp_path)
    (tmp_path / "mac.py").write_text("def tray_available():\n    return True\n")
    assert launcher._desktop("darwin").__file__ == str(tmp_path / "mac.py")
    assert launcher._desktop("linux") is None  # no linux.py
    (tmp_path / "linux.py").write_text("import not_a_package_here\n")
    assert launcher._desktop("linux") is None  # its packages are missing: the browser
    sys.modules.pop("mac", None)


def test_updater_platform_matches_the_launcher():
    from app import updater
    assert updater.PLATFORM == launcher.desktop_module()


def test_relative_xdg_data_home_is_ignored(home, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", "data")
    assert launcher.data_dir("linux") == home / ".local" / "share" / "mangavibe"


class SlowApp:
    """A running app that ends when stop_app() asks it to."""

    def __init__(self):
        self.ended = launcher.threading.Event()

    def poll(self):
        return 0 if self.ended.is_set() else None

    def wait(self, timeout=None):
        self.ended.wait(timeout)
        return 0


def test_sigterm_stops_the_app_the_clean_way(monkeypatch):
    """Mac and Linux: SIGTERM (logging out, systemd) stops the app as the tray's Quit does: a flag
    and a thread, nothing raised in whatever the main thread was doing."""
    handlers = {}
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr(launcher.signal, "SIGTERM", 15, raising=False)
    app, stopped = SlowApp(), []

    def stop_app(proc):
        stopped.append(proc)
        proc.ended.set()

    monkeypatch.setattr(launcher, "stop_app", stop_app)
    monkeypatch.setattr(launcher, "log", lambda m: None)
    control = {"stopping": False, "proc": app}
    launcher._stop_on_sigterm(control)
    handlers[15](15, None)  # returns at once
    assert control["stopping"]
    assert app.ended.wait(5) and stopped == [app]
    handlers[15](15, None)  # a second SIGTERM doesn't stop it twice
    assert stopped == [app]


def test_sigterm_handler_only_off_windows(monkeypatch):
    handlers = {}
    monkeypatch.setattr(launcher.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    launcher._stop_on_sigterm({"stopping": False, "proc": None})
    assert handlers == {}  # the job object ends the app with the launcher there


@pytest.mark.parametrize("found, cmd", [("zenity", "zenity"), ("kdialog", "kdialog"),
                                        ("notify-send", "notify-send"), (None, None)])
def test_linux_dialog(monkeypatch, found, cmd):
    monkeypatch.setenv("DISPLAY", ":0")
    got = launcher._dialog_command('Port "8090"', "linux", which=lambda name: name == found)
    assert (got and got[0]) == cmd
    if got:
        assert got[-1] == 'Port "8090"'  # an argument, not part of a script
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert launcher._dialog_command("x", "linux", which=lambda name: True) is None  # no desktop


def test_tell_only_shows_a_dialog_without_a_console(monkeypatch):
    shown = []
    monkeypatch.setattr(launcher, "log", lambda m: None)
    monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **kw: shown.append(cmd))
    monkeypatch.setattr(launcher.sys, "platform", "darwin")  # osascript: no DISPLAY or which() needed
    monkeypatch.setattr(launcher, "_no_console", lambda: False)
    launcher.tell("Port 8090 is used")
    assert shown == []
    monkeypatch.setattr(launcher, "_no_console", lambda: True)
    launcher.tell('Port "8090" is used')
    assert shown and shown[0][0] == "osascript" and shown[0][-1] == 'Port "8090" is used'  # an argument, not script
