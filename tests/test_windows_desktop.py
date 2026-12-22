"""desktop/windows.py and launcher.supervise() (issue #365 step 3): the window and tray, without a screen."""

import json
import sys
import threading
from pathlib import Path

import pytest

from tests.conftest import load_file

ROOT = Path(__file__).resolve().parent.parent


def _load(name, file, folder="desktop"):
    return load_file(name, ROOT / folder / file)


desktop = _load("mv_desktop", "windows.py")
launcher = _load("mv_launcher_s3", "launcher.py")


class FakeWindow:
    def __init__(self):
        self.calls = []
        self.width, self.height, self.x, self.y = 1000, 700, 50, 60

    def __getattr__(self, name):  # show, hide, restore, maximize, destroy, load_url
        return lambda *a: self.calls.append((name, *a))


class FakeProc:
    def __init__(self, codes=()):
        self.codes = list(codes)
        self.terminated = False

    def poll(self):
        return 1 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return self.codes.pop(0) if self.codes else (1 if self.terminated else 0)


class FakeIcon:
    def __init__(self):
        self.notes, self.stopped = [], False

    def notify(self, message, title=None):
        self.notes.append(message)

    def stop(self):
        self.stopped = True


@pytest.fixture
def app(tmp_path):
    d = desktop.Desktop(tmp_path / "install", tmp_path, "http://localhost:8090/", lambda m: None)
    d.window, d.icon = FakeWindow(), FakeIcon()
    return d


def test_closing_hides_the_window(app):
    assert app._on_closing() is False  # the close is cancelled: MangaVibe keeps running in the tray
    for t in threading.enumerate():
        if t is not threading.current_thread() and t.daemon:
            t.join(timeout=1)
    assert ("hide",) in app.window.calls
    assert len(app.icon.notes) == 1  # said once where it went
    app._on_closing()
    assert len(app.icon.notes) == 1
    assert json.loads((app.data / "window.json").read_text())["width"] == 1000  # size remembered


def test_quit_ends_the_app_and_lets_the_window_close(app):
    proc = FakeProc()
    app.control["proc"] = proc
    app.quit()
    assert app.control["stopping"] and proc.terminated
    assert ("destroy",) in app.window.calls and app.icon.stopped
    assert app._on_closing() is True  # closing for real now


def test_page_is_loaded_once(app):
    app.on_up("http://localhost:8090/")
    app.on_up("http://localhost:8090/")  # after an update's restart the page reloads by itself
    assert app.window.calls.count(("load_url", "http://localhost:8090/")) == 1


def test_show_brings_back_a_maximized_window(app):
    app._on_maximized()
    app.show()
    assert app.window.calls[-2:] == [("show",), ("maximize",)]
    app._on_restored()
    app.show()
    assert app.window.calls[-1] == ("restore",)


def test_without_a_window_the_tray_uses_the_browser(app, monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.shared.webbrowser, "open", opened.append)
    app.window = None
    app.on_up("http://localhost:8090/")
    app.show()
    assert opened == ["http://localhost:8090/"] * 2


def test_started_with_windows_opens_nothing(app, monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.shared.webbrowser, "open", opened.append)
    app.window, app.start_hidden = None, True
    app.on_up("http://localhost:8090/")
    assert opened == []


def test_place_is_remembered(tmp_path):
    (tmp_path / "window.json").write_text('{"width": 900, "height": 640, "x": 10, "y": 20}')
    d = desktop.Desktop(tmp_path, tmp_path, "u", print)
    w, h, _, _ = d._place()
    assert (w, h) == (900, 640)
    (tmp_path / "window.json").write_text("{broken")
    assert desktop.Desktop(tmp_path, tmp_path, "u", print)._place()[:2] == desktop.shared.DEFAULT_SIZE


def test_second_start_shows_the_window(tmp_path):
    shown = threading.Event()
    listener = desktop.shared.ShowListener(tmp_path, shown.set)
    listener.start()
    try:
        assert desktop.ask_running_to_show(tmp_path)
        assert shown.wait(2)
    finally:
        listener.close()
    assert not (tmp_path / "launcher.port").exists()
    assert not desktop.ask_running_to_show(tmp_path)  # nothing runs: the caller opens the browser


def test_autostart_command(tmp_path):
    cmd = desktop.autostart_command(tmp_path)
    assert cmd == f'"{tmp_path / "python" / "pythonw.exe"}" "{tmp_path / "launcher.py"}" --tray'


@pytest.mark.skipif(sys.platform != "win32", reason="the Run key is Windows'")
def test_autostart_in_the_run_key(tmp_path, monkeypatch):
    import winreg

    monkeypatch.setattr(desktop, "RUN_KEY", r"Software\MangaVibeTest\Run")
    try:
        assert not desktop.autostart_on()
        desktop.set_autostart(True, tmp_path)
        assert desktop.autostart_on()
        desktop.set_autostart(False, tmp_path)
        assert not desktop.autostart_on()
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\MangaVibeTest\Run")
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\MangaVibeTest")
        except OSError:
            pass


def test_failed_webview2_gets_a_new_window_then_the_browser(app, monkeypatch):
    """WebView2 can't start (e.g. the last MangaVibe's WebView2 still holds the folder): a new
    window is made, and after 3 failures MangaVibe opens in the browser."""
    opened, made = [], []
    monkeypatch.setattr(desktop.shared.webbrowser, "open", opened.append)

    def make(hidden):
        made.append(FakeWindow())
        return made[-1]

    monkeypatch.setattr(app, "_make_window", make)
    app.up_url = "http://localhost:8090/"
    first = app.window
    failed = threading.Event()
    watcher = threading.Thread(target=app._retry_failed_window, args=(failed, 3, 0), daemon=True)
    watcher.start()
    for n in range(1, 4):
        failed.set()
        for _ in range(100):
            if len(made) == n:
                break
            threading.Event().wait(0.05)
        assert len(made) == n and app.window is made[-1]
        assert ("load_url", "http://localhost:8090/") in made[-1].calls  # the app shows in the new one
    assert ("destroy",) in first.calls and app._on_closing(first) is True  # the old one may close
    failed.set()
    watcher.join(timeout=5)
    assert app.window is None and opened == ["http://localhost:8090/"]  # the 4th failure: the browser


def test_webview_log_spots_the_failure():
    lines = []
    h = desktop._WebViewLog(lines.append)
    import logging

    rec = logging.LogRecord(
        "pywebview",
        logging.ERROR,
        "",
        0,
        "WebView2 initialization failed with exception:\n  (0x800700AA) in use",
        None,
        None,
    )
    h.emit(rec)
    assert h.failed.is_set() and lines == ["pywebview: WebView2 initialization failed with exception:"]


# ---------------- launcher.supervise() ----------------


@pytest.fixture
def fake_app(monkeypatch, tmp_path):
    """supervise() with app processes that exit with the given codes, each answering first."""
    started = []

    def start(codes):
        def start_app(app_dir, data, opts):
            proc = FakeProc([codes[len(started)]])
            started.append(proc)
            return proc

        monkeypatch.setattr(launcher, "start_app", start_app)
        monkeypatch.setattr(launcher, "wait_until_up", lambda proc, host, port, limit=180: True)
        monkeypatch.setattr(launcher, "tell", lambda m: None)
        return started

    return start


OPTS = {"host": "127.0.0.1", "port": 8090, "library_paths": [], "open_browser": True}


def test_supervise_restarts_after_an_update(fake_app, tmp_path):
    started = fake_app([launcher.RESTART_EXIT, 0])
    ups = []
    assert launcher.supervise(tmp_path, OPTS, ups.append) == 0
    assert len(started) == 2 and ups == ["http://localhost:8090/"] * 2


def test_supervise_stops_on_quit(fake_app, tmp_path):
    fake_app([1])
    control = {"stopping": False, "proc": None}

    def on_up(url):
        control["stopping"] = True  # Quit in the tray: the app then ends with an error code
        control["proc"].terminate()

    assert launcher.supervise(tmp_path, OPTS, on_up, control) == 0


def test_headless_runs_only_the_server(tmp_path, monkeypatch):
    """--headless (the release workflow's check): no window, tray or browser, just supervise()."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "_desktop", lambda: pytest.fail("no window or tray when headless"))
    monkeypatch.setattr(launcher, "answers", lambda host, port, timeout=2: False)
    monkeypatch.setattr(launcher, "port_taken", lambda host, port: False)
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: pytest.fail("no browser when headless"))
    ran = []

    def supervise(data, opts, on_up, control=None):
        on_up("http://localhost:8090/")
        ran.append(data)
        return 0

    monkeypatch.setattr(launcher, "supervise", supervise)
    monkeypatch.setattr(launcher, "_log", None)
    assert launcher.run(["--headless"]) == 0 and ran == [tmp_path]
    launcher._log.f.close()


# ---------------- the installer (windows/mangavibe.iss) ----------------


def test_installer_asks_the_running_app_to_quit(tmp_path):
    """launcher.py --quit: the running launcher gets "quit", as from its tray's Quit."""
    quit_ = threading.Event()
    listener = desktop.shared.ShowListener(tmp_path, lambda: None, quit_.set)
    listener.start()
    try:
        assert desktop.ask_running(tmp_path, "quit")
        assert quit_.wait(2)
    finally:
        listener.close()


def test_quit_when_nothing_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "answers", lambda host, port, timeout=2: False)
    assert launcher.quit_running(tmp_path, "127.0.0.1", 8090, desktop) == 0


def test_quit_waits_until_the_app_is_gone(tmp_path, monkeypatch):
    (tmp_path / "launcher.port").write_text("{}")
    taken = iter([True, True, False])
    monkeypatch.setattr(launcher, "answers", lambda host, port, timeout=2: True)
    monkeypatch.setattr(launcher, "port_taken", lambda host, port: next(taken, False))
    monkeypatch.setattr(launcher.time, "sleep", lambda s: (tmp_path / "launcher.port").unlink(missing_ok=True))

    class Asked:
        @staticmethod
        def ask_running(data, command):
            return command == "quit"

    assert launcher.quit_running(tmp_path, "127.0.0.1", 8090, Asked) == 0
    assert launcher.quit_running(tmp_path, "127.0.0.1", 8090, None) == 1  # no tray to ask: the installer ends it


ISS = (ROOT / "windows" / "mangavibe.iss").read_text(encoding="utf-8")


def test_installer_shortcuts_group_with_the_window():
    """The Start menu and desktop shortcuts carry the window's AppUserModelID, so a pinned taskbar
    icon is MangaVibe's, not Python's."""
    assert f'#define AppUserModelId "{desktop.APP_ID}"' in ISS
    assert ISS.count('AppUserModelID: "{#AppUserModelId}"') == 2


def test_installer_start_with_windows_matches_the_tray():
    """The installer's "Start with Windows" writes what the tray's tick writes (and finds)."""
    assert f"RunKey = '{desktop.RUN_KEY}';" in ISS
    assert "RegWriteStringValue(HKCU, RunKey, 'MangaVibe'" in ISS and "'\" --tray')" in ISS
    assert "RegDeleteValue(HKCU, RunKey, 'MangaVibe')" in ISS  # unticked, and on uninstall


def test_silent_install_never_waits_for_an_answer():
    """Inno runs the page checks in a silent install too, and a plain MsgBox there waits forever for a
    click nobody makes (/SUPPRESSMSGBOXES only covers SuppressibleMsgBox). Plain ones may only come
    after NextButtonClick's `if WizardSilent() then Exit;`."""
    import re

    iss = ISS.replace("\r\n", "\n")
    start = iss.index("function NextButtonClick")
    silent_exit = iss.index("if WizardSilent() then\n    Exit;", start)
    end = iss.index("\nend;", silent_exit)
    plain = [m.start() for m in re.finditer(r"(?<!Suppressible)MsgBox\(", iss)]
    assert plain and all(silent_exit < at < end for at in plain), "a plain MsgBox a silent install could reach"


def test_uninstall_removes_only_mangavibes_parts():
    """A folder someone picked that also holds other things keeps them: only MangaVibe's parts go."""
    section = ISS.split("[UninstallDelete]")[1].split("[Code]")[0]
    assert 'Name: "{app}"' not in section.replace('Type: dirifempty; Name: "{app}"', "")
    assert "FolderHasOtherFiles(WizardDirValue())" in ISS  # and such a folder isn't accepted anyway


def test_stop_app_asks_before_it_kills():
    class Proc(FakeProc):
        def __init__(self, stops):
            super().__init__()
            self.stops, self.written = stops, b""
            outer = self

            class In:
                def write(self, b):
                    outer.written += b

                def flush(self):
                    if outer.stops:
                        outer.terminated = True  # it ended by itself, cleanly

            self.stdin = In()

        def wait(self, timeout=None):
            if not self.terminated:
                raise launcher.subprocess.TimeoutExpired("app", timeout)
            return 0

    clean = Proc(stops=True)
    launcher.stop_app(clean, wait=0)
    assert clean.written == b"stop\n" and clean.terminated
    stuck = Proc(stops=False)
    stuck.terminate = lambda: setattr(stuck, "terminated", True)
    launcher.stop_app(stuck, wait=0)
    assert stuck.written == b"stop\n" and stuck.terminated  # killed only after asking


def test_quit_stops_the_app_with_stop_app(app):
    proc, used = FakeProc(), []
    app.control.update(proc=proc, stop_app=lambda p: used.append(p))
    app.quit()
    assert used == [proc] and not proc.terminated and ("hide",) in app.window.calls


def test_app_stops_when_the_launcher_asks(monkeypatch):
    """app/main.py: "stop" on stdin shuts the app down as Ctrl+C does."""
    import io
    import signal
    from app import main

    raised = []
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\nstop\n"))
    monkeypatch.setattr(signal, "raise_signal", raised.append)
    main._stop_when_asked()
    assert raised == [signal.SIGINT]


def test_installer_ships_the_whole_folder():
    """Everything make-folder.py builds goes in, and an upgrade replaces the code parts completely."""
    mf = _load("mv_make_folder_iss", "make-folder.py", "windows")
    assert 'Source: "{#SourceDir}\\*"' in ISS and "recursesubdirs" in ISS
    for part in ("python", "app", "examples", "base", "tools"):
        assert part in mf.PARTS and f'Name: "{{app}}\\{part}"' in ISS
    for old in mf.OLD_FILES:  # what an older install had in their place goes (desktop.py: now windows.py)
        assert f'Type: files; Name: "{{app}}\\{old}"' in ISS


def test_folder_files_come_from_desktop():
    """make-folder.py copies the launcher and window module from desktop/, as INSTALLER_FILES compares them."""
    from app import updater

    mf = _load("mv_make_folder_files", "make-folder.py", "windows")
    assert mf.BASE_FILES == updater.INSTALLER_FILES["windows"]
    for name in mf.INSTALL_FILES:
        assert (ROOT / "desktop" / name).is_file()
        assert updater.INSTALLER_FILES["windows"][f"desktop/{name}"] == name
    assert updater.INSTALLER_FILES["windows"]["windows/make-folder.py"] == "make-folder.py"
