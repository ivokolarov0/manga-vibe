"""linux/make-app.py and the start script (issue #376), the parts that run anywhere. The folder itself
is built and tried on Linux runners (.github/workflows/linux.yml, linux/try-app.py)."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import updater

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


make_app = _load("mv_linux_make_app", "linux/make-app.py")


def test_app_files_are_what_the_updater_compares():
    """base/ has copies of what INSTALLER_FILES["linux"] names, under the same names."""
    assert make_app.BASE_FILES == updater.INSTALLER_FILES["linux"]
    for name in make_app.INSTALL_FILES:
        assert make_app.BASE_FILES[f"desktop/{name}"] == name and (ROOT / "desktop" / name).is_file()
    assert make_app.BASE_FILES["linux/mangavibe.sh"] == "mangavibe.sh"
    assert make_app.START == ROOT / "linux" / "mangavibe.sh"


def test_base_has_a_copy_of_every_installer_file(tmp_path, monkeypatch):
    """Even of one this checkout doesn't have yet: the updater compares a version without it with an
    empty copy, so a missing copy would make every update ask for a new app."""
    monkeypatch.setattr(make_app.subprocess, "run", lambda *a, **k: make_app.subprocess.CompletedProcess(a, 0, "", ""))
    if os.name == "nt":  # symbolic links (AppRun, .DirIcon) need rights Windows rarely gives
        monkeypatch.setattr(make_app.Path, "symlink_to", lambda self, target: self.write_text(str(target)))
    make_app.add_code(tmp_path)
    for path, name in make_app.BASE_FILES.items():
        source = ROOT / path
        assert (tmp_path / "base" / name).read_bytes() == (source.read_bytes() if source.is_file() else b"")
    assert (tmp_path / "mangavibe").read_bytes() == make_app._lf(make_app.START)


@pytest.mark.parametrize("machine, arch", [("x86_64", "x86_64"), ("AMD64", "x86_64"), ("aarch64", "aarch64"),
                                           ("arm64", "aarch64"), ("armv7l", None), ("riscv64", None)])
def test_arch(machine, arch):
    assert make_app.arch_name(machine) == arch
    if arch:
        assert arch in make_app.PYTHON and arch in make_app.UV and arch in make_app.SEVENZIP


def test_downloads_are_pinned():
    for arch in ("x86_64", "aarch64"):
        for url, sha in (make_app.PYTHON[arch], make_app.UV[arch], make_app.SEVENZIP[arch]):
            assert url.startswith("https://github.com/") and len(sha) == 64
        assert "linux-gnu" in make_app.PYTHON[arch][0] and "linux-gnu" in make_app.UV[arch][0]


def test_clear_runs_again_after_a_failed_build(tmp_path):
    """A build that stopped half way (the Python there, no base/sha yet) is cleared, not refused."""
    dest = tmp_path / "MangaVibe"
    (dest / "python" / "bin").mkdir(parents=True)
    (dest / "python" / "bin" / "python3").write_text("")
    (dest / "tools").mkdir()
    (dest / "mangavibe").write_text("")
    make_app.clear(dest)
    assert list(dest.iterdir()) == []
    make_app.clear(dest)  # empty: nothing to do


@pytest.mark.parametrize("names", [["Documents"], ["app", "examples"]])  # someone's own project, too
def test_clear_refuses_another_folder(tmp_path, names):
    for name in names:
        (tmp_path / name).mkdir()
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path)
    assert all((tmp_path / name).is_dir() for name in names)


def test_clear_keeps_what_else_is_in_a_built_folder(tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "sha").write_text("abc\n")
    (tmp_path / "notes.txt").write_text("mine")
    make_app.clear(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["notes.txt"]


def test_start_script():
    s = make_app.START.read_text()
    assert s.startswith("#!/bin/sh\n")
    assert "unset PYTHONHOME PYTHONPATH PYTHONPYCACHEPREFIX" in s and "PYTHONNOUSERSITE=1" in s
    assert 'exec "$python" -s "$here/launcher.py" "$@"' in s


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the shell script")
def test_start_script_runs_the_launcher(tmp_path):
    """Through a link (~/.local/bin/mangavibe), with a terminal's PYTHONPATH and bytecode cache: the
    folder's python3 gets the launcher, the arguments and a clean environment."""
    folder = tmp_path / "MangaVibe"
    (folder / "python" / "bin").mkdir(parents=True)
    fake = folder / "python" / "bin" / "python3"
    fake.write_text('#!/bin/sh\n[ "$1" = -c ] && exit 0\necho "args:$*"\necho "path:${PYTHONPATH-unset}"\n'
                    'echo "cache:${PYTHONPYCACHEPREFIX-unset}"\n')
    fake.chmod(0o755)
    start = folder / "mangavibe"
    start.write_bytes(make_app._lf(make_app.START))
    start.chmod(0o755)
    link = tmp_path / "bin" / "mangavibe"
    link.parent.mkdir()
    link.symlink_to(start)
    env = {**os.environ, "PYTHONPATH": "/elsewhere", "PYTHONPYCACHEPREFIX": "/elsewhere"}
    out = subprocess.run([str(link), "--headless", "a b"], capture_output=True, text=True, env=env).stdout
    assert f"args:-s {folder}/launcher.py --headless a b" in out
    assert "path:unset" in out and "cache:unset" in out


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the shell script")
def test_start_script_says_when_python_cant_run(tmp_path):
    """On Alpine (musl) the folder's Python doesn't run: the script says why instead of "not found"."""
    folder = tmp_path / "MangaVibe"
    (folder / "python" / "bin").mkdir(parents=True)
    (folder / "python" / "bin" / "python3").write_text("not a program")  # not executable
    start = folder / "mangavibe"
    start.write_bytes(make_app._lf(make_app.START))
    start.chmod(0o755)
    out = subprocess.run([str(start)], capture_output=True, text=True)
    assert out.returncode == 1 and "glibc" in out.stderr and "32-bit" in out.stderr and "Docker" in out.stderr


def test_window_packages_are_pinned():
    """pywebview and pystray come with hashes and without their dependencies; PyGObject from its
    checked source. None of it is in requirements.txt (the Docker image is Linux too)."""
    lines = [line for line in make_app.WINDOW_PACKAGES.splitlines() if line.strip()]
    assert lines and all("==" in line and "--hash=sha256:" in line for line in lines)
    names = {line.split("==")[0] for line in lines}
    assert {"pywebview", "pystray"} <= names and "PyGObject" not in names and "pycairo" not in names
    url, sha = make_app.PYGOBJECT
    assert url.startswith("https://files.pythonhosted.org/") and "pygobject-3.50.0" in url and len(sha) == 64
    reqs = (ROOT / "requirements.txt").read_text()
    for name in ("pystray", "PyGObject"):
        assert not any(line.startswith(name) and "linux" in line for line in reqs.splitlines())
    assert "linux.py" in make_app.INSTALL_FILES


def test_can_build_window():
    have = {"cc", "pkg-config"}
    which = lambda name: f"/usr/bin/{name}" if name in have else None  # noqa: E731
    ok = lambda *a, **k: subprocess.CompletedProcess(a, 0)  # noqa: E731
    assert make_app.can_build_window(which, ok) is None
    missing = lambda args, **k: subprocess.CompletedProcess(args, 1 if args[-1] == "libffi" else 0)  # noqa: E731
    assert "libffi" in make_app.can_build_window(which, missing)
    have.discard("cc")
    assert "C compiler" in make_app.can_build_window(which, ok)


# ---------------- desktop/linux.py: the window and tray icon (step 2), without a screen ----------------

linux = _load("mv_linux_desktop", "desktop/linux.py")


class FakeWindow:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):  # show, hide, load_url, destroy, restore
        return lambda *a: self.calls.append((name, *a))


class FakeProc:
    def __init__(self):
        self.stopped = False

    def poll(self):
        return 0 if self.stopped else None


@pytest.fixture
def app(tmp_path):
    d = linux.Desktop(tmp_path / "MangaVibe", tmp_path, "http://localhost:8090/", lambda m: None)
    d.window = FakeWindow()
    return d


def _wait_for(test):
    import time
    for _ in range(100):
        if test():
            return True
        time.sleep(0.02)
    return False


def test_without_a_desktop_the_browser_opens(monkeypatch):
    """No DISPLAY or WAYLAND_DISPLAY (a server, ssh): no window and no tray, the launcher opens the browser."""
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert linux.tray_available() is False and linux.window_available() is False
    assert linux.indicator_available() is False


def test_closing_only_hides_the_window_with_a_tray(app):
    app.with_tray = True
    assert app._on_closing() is False  # the close is cancelled
    assert _wait_for(lambda: ("hide",) in app.window.calls)
    assert not app.quitting
    app.quitting = True
    assert app._on_closing() is True  # Quit: it may close


def test_closing_the_window_quits_without_a_tray(app):
    """GNOME without the AppIndicator extension: nothing would bring a hidden window back."""
    proc, asked = FakeProc(), []
    app.control.update(proc=proc, stop_app=lambda p: (asked.append(p), setattr(p, "stopped", True)))
    app.with_tray = False
    assert app._on_closing() is False  # closed once the app has stopped
    assert app.quitting and _wait_for(lambda: ("destroy",) in app.window.calls)
    assert asked == [proc] and app.control["stopping"]


def test_quit_while_the_app_restarts_leaves_nothing_running(app):
    """Quit while supervise() is starting the app again (after an update): the process ends right
    after, so Quit waits for supervise() and stops the app it started."""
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
    app.quitting = True
    app._stop_everything(wait=5)
    assert stopped == [new] and new.stopped and ("destroy",) in app.window.calls


def test_page_is_loaded_once(app):
    app.on_up("http://localhost:8090/")
    app.on_up("http://localhost:8090/")  # after an update's restart: the page reconnects by itself
    assert app.window.calls == [("load_url", "http://localhost:8090/")]


def test_size_and_place_are_remembered(app):
    app.screen_rects = [(0, 0, 1920, 1080)]
    app._on_resized(1000, 700)
    app._on_moved(40, 50)
    app._on_resized(200, 100)  # smaller than the window may be: not kept
    app._on_resized(1920, 1080)  # fullscreen (the reader): not kept
    assert app._place() == (1000, 700, 40, 50)
    app._on_maximized()
    app._on_resized(1900, 1000)  # maximized: not kept, the window opens maximized instead
    assert app._place() == (1000, 700, 40, 50) and app.prefs["maximized"]
    app._on_restored()
    app._on_moved(5000, 50)  # on a monitor that is gone
    assert app._place() == (1000, 700, None, None)
    app.prefs.update(width="x")
    assert app._place()[:2] == linux.DEFAULT_SIZE


def test_on_a_screen():
    rects = [(0, 0, 1920, 1080), (1920, -200, 2560, 1440)]
    assert linux.on_a_screen(100, 100, 1000, rects) and linux.on_a_screen(2000, -150, 1000, rects)
    assert not linux.on_a_screen(5000, 100, 1000, rects)
    assert linux.on_a_screen(5000, 100, 1000, [])  # nothing known (Wayland): where it was


@pytest.mark.skipif(os.name == "nt", reason="Linux paths in the entry")
def test_start_at_login(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("APPIMAGE", raising=False)
    folder = tmp_path / "opt" / "Manga Vibe"
    folder.mkdir(parents=True)
    (folder / "mangavibe.png").write_bytes(b"png")
    assert not linux.autostart_on()
    linux.set_autostart(True, folder)
    entry = tmp_path / "config" / "autostart" / "mangavibe.desktop"
    text = entry.read_text()
    assert f'Exec="{folder}/mangavibe" --tray\n' in text  # quoted: the folder has a space
    assert f"Icon={folder}/mangavibe.png\n" in text and text.startswith("[Desktop Entry]\nType=Application\n")
    assert linux.autostart_on()
    linux.set_autostart(False, folder)
    assert not entry.exists() and not linux.autostart_on()
    linux.set_autostart(False, folder)  # already off
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")  # invalid: ~/.config
    monkeypatch.setattr(linux.Path, "home", classmethod(lambda cls: tmp_path))
    assert linux.autostart_file() == tmp_path / ".config" / "autostart" / "mangavibe.desktop"


def test_start_at_login_from_an_appimage(tmp_path, monkeypatch):
    """An AppImage is mounted somewhere else each time: the entry runs the AppImage file itself."""
    monkeypatch.setenv("APPIMAGE", "/home/me/Apps/MangaVibe-3.20.0-x86_64.AppImage")
    mount = tmp_path / ".mount_abc"
    mount.mkdir()
    (mount / "mangavibe.png").write_bytes(b"png")
    text = linux.autostart_entry(mount)
    assert "Exec=/home/me/Apps/MangaVibe-3.20.0-x86_64.AppImage --tray\n" in text
    assert "Icon=mangavibe\n" in text and str(mount) not in text


def test_exec_quote():
    """The desktop entry spec: quoting for the argument, then the string value's escaping on top
    (a literal backslash in a quoted argument is four), and %% for a literal %."""
    assert linux._exec_quote("/opt/MangaVibe/mangavibe") == "/opt/MangaVibe/mangavibe"
    assert linux._exec_quote("/opt/Manga Vibe/mangavibe") == '"/opt/Manga Vibe/mangavibe"'
    assert linux._exec_quote("/opt/100%/m") == '"/opt/100%%/m"'
    assert linux._exec_quote('/a"b') == '"/a\\\\"b"'
    assert linux._exec_quote("/a\\b") == '"/a\\\\\\\\b"'
    assert linux._exec_quote("/a$b`c") == '"/a\\\\$b\\\\`c"'


def test_hidden_only_with_a_tray(tmp_path, monkeypatch):
    """--tray (or "open_browser": false) on a desktop without a tray would leave MangaVibe running
    with nothing to see or quit: the window shows."""
    for tray, hidden in ((False, False), (True, True)):
        monkeypatch.setattr(linux, "indicator_available", lambda tray=tray: tray)
        assert linux.Desktop(tmp_path, tmp_path, "u", print, start_hidden=True).start_hidden is hidden
    monkeypatch.setattr(linux, "indicator_available", lambda: False)
    assert linux.Desktop(tmp_path, tmp_path, "u", print, start_hidden=True, with_window=False).start_hidden


def test_maximized_window_started_hidden_shows_maximized(app):
    app.prefs["maximized"] = True
    app.maximize_on_show = True  # what _make_window sets for a hidden one
    app.show()
    assert app.window.calls == [("show",), ("maximize",)]
    app.show()
    assert app.window.calls[-1] == ("restore",)


def test_girepository_from_the_system_else_the_apps_copy(tmp_path, monkeypatch):
    """The newest systems (Ubuntu 26.04) have no libgirepository-1.0 unless something asks for it:
    the app's copy is loaded then, and told where the system keeps its typelibs."""
    monkeypatch.delenv("GI_TYPELIB_PATH", raising=False)
    loaded = []

    def system_has_it(path):
        loaded.append(path)

    assert linux.load_girepository(system_has_it, tmp_path / "none") == "system"
    assert loaded == [linux.GIREPOSITORY] and "GI_TYPELIB_PATH" not in os.environ

    def only_paths(path):
        if path == linux.GIREPOSITORY:  # by name: the system's
            raise OSError("not on this system")
        loaded.append(path)

    copy = tmp_path / "fallback" / linux.GIREPOSITORY
    assert linux.load_girepository(only_paths, copy) is None  # no copy (a --no-window build)
    copy.parent.mkdir()
    copy.write_bytes(b"")
    typelibs = tmp_path / "typelibs"
    typelibs.mkdir()
    monkeypatch.setattr(linux, "TYPELIB_DIRS", (str(typelibs), str(tmp_path / "missing")))
    assert linux.load_girepository(only_paths, copy) == "fallback"
    assert loaded[-1] == str(copy) and os.environ["GI_TYPELIB_PATH"] == str(typelibs)


def test_linked_libs():
    """ldd's list without GLib's own (they must be the system GTK's): libffi is bundled."""
    out = ("\tlinux-vdso.so.1 (0x00007ffd)\n"
           "\tlibglib-2.0.so.0 => /lib/x86_64-linux-gnu/libglib-2.0.so.0 (0x1)\n"
           "\tlibgirepository-1.0.so.1 => /lib/x86_64-linux-gnu/libgirepository-1.0.so.1 (0x2)\n"
           "\tlibffi.so.8 => /lib/x86_64-linux-gnu/libffi.so.8 (0x3)\n"
           "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x4)\n"
           "\tlibpcre2-8.so.0 => /lib/x86_64-linux-gnu/libpcre2-8.so.0 (0x6)\n"  # GLib's, not _gi's
           "\t/lib64/ld-linux-x86-64.so.2 (0x5)\n")
    run = lambda *a, **k: subprocess.CompletedProcess(a, 0, out, "")  # noqa: E731
    needed = ["libglib-2.0.so.0", "libgirepository-1.0.so.1", "libffi.so.8", "libc.so.6"]
    assert make_app.linked_libs("x.so", needed, run) == {"libffi.so.8": "/lib/x86_64-linux-gnu/libffi.so.8"}


def test_second_start_shows_the_window(tmp_path):
    shown, quit_ = [], []
    listener = linux._ShowListener(tmp_path, lambda: shown.append(1), lambda: quit_.append(1))
    listener.start()
    try:
        assert linux.ask_running_to_show(tmp_path) and shown == [1]
        assert linux.ask_running(tmp_path, "quit") and quit_ == [1]
    finally:
        listener.close()
    assert not (tmp_path / "launcher.port").exists()
    assert not linux.ask_running_to_show(tmp_path)


# ---------------- step 3: AppImage, tarball, first run ----------------

@pytest.fixture
def xdg(tmp_path, monkeypatch):
    """A home of its own: the menu entry, its icon and the autostart entry go there."""
    monkeypatch.setattr(linux.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "APPIMAGE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "home"


def test_first_run_is_asked_only_without_settings(tmp_path, monkeypatch):
    launcher = _load("mv_launcher_first_linux", "desktop/launcher.py")
    for name in ("PORT", "LIBRARY_PATHS"):
        monkeypatch.delenv(name, raising=False)
    assert linux.HAS_FIRST_RUN and launcher.first_run_needed(tmp_path, linux)
    (tmp_path / "launcher.json").write_text("{}")
    assert not launcher.first_run_needed(tmp_path, linux)


def test_check_setup(tmp_path):
    free = lambda port: port != 8090  # noqa: E731 - 8090 is taken here
    ok = linux.check_setup({"folders": [str(tmp_path), " "], "port": "9000", "lan": True}, free)
    assert ok == {"port": 9000, "library_paths": [str(tmp_path)], "host": "0.0.0.0"}
    assert linux.check_setup({"folders": [], "port": 9000}, free)["host"] == "127.0.0.1"  # only this computer
    assert "used by another program" in linux.check_setup({"port": 8090}, free)["error"]
    assert "1 to 65535" in linux.check_setup({"port": "x"}, free)["error"]
    assert "isn't there" in linux.check_setup({"port": 9000, "folders": [str(tmp_path / "gone")]}, free)["error"]


@pytest.mark.skipif(os.name == "nt", reason="Linux paths in the entries")
def test_first_run_saves_once_then_starts(app, monkeypatch, tmp_path, xdg):
    app.first_run = True
    app.set_up.clear()
    app.data = tmp_path / "share" / "mangavibe"  # a new computer: not there yet
    monkeypatch.setattr(linux, "_port_free", lambda port: True)
    api = linux.SetupApi(app)
    assert api.defaults()["offer_menu"] is False  # not an AppImage: install.sh adds the menu entry
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "MangaVibe.AppImage"))
    assert api.defaults()["offer_menu"] is True
    assert api.save({"port": "nope"})["error"] and not app.set_up.is_set()
    assert api.save({"folders": [str(tmp_path)], "port": 9100, "lan": False, "menu": True}) == {"ok": True}
    assert app.url == "http://localhost:9100/"  # Open in browser: the chosen port, before it answers
    saved = json.loads((app.data / "launcher.json").read_text())
    assert saved == {"port": 9100, "library_paths": [str(tmp_path)], "host": "127.0.0.1"}
    assert app.set_up.is_set() and ("load_html", linux.LOADING) in app.window.calls
    assert f"Exec={tmp_path}/MangaVibe.AppImage\n" in linux.menu_entry_file().read_text()  # added to the menu
    assert api.defaults()["offer_menu"] is False  # it is there now
    # the app's own pages get the same window.pywebview.api: they can't change the settings with it
    assert "error" in api.save({"folders": [], "port": 9200})
    assert api.choose_folders() == []


def test_closing_the_first_run_page_quits(app, monkeypatch):
    quits = []
    monkeypatch.setattr(app, "quit", lambda: quits.append(1))
    app.with_tray = True  # even with a tray: nothing runs yet, so nothing to keep in the tray
    app.set_up.clear()
    assert app._on_closing() is False and quits == [1]


@pytest.mark.skipif(os.name == "nt", reason="Linux paths in the entries")
def test_menu_entry(tmp_path, xdg):
    folder = tmp_path / "opt" / "MangaVibe"
    folder.mkdir(parents=True)
    (folder / "mangavibe.png").write_bytes(b"png")
    linux.add_to_menu(folder)
    entry = xdg / ".local" / "share" / "applications" / "mangavibe.desktop"
    text = entry.read_text()
    assert f"Exec={folder}/mangavibe\n" in text and "Icon=mangavibe\n" in text
    assert "StartupWMClass=mangavibe\n" in text and "Categories=Graphics;Viewer;\n" in text
    assert (xdg / ".local/share/icons/hicolor/512x512/apps/mangavibe.png").read_bytes() == b"png"
    linux.set_autostart(True, folder)
    assert "Icon=mangavibe\n" in linux.autostart_file().read_text()  # the installed icon, by name
    linux.remove_from_menu(tmp_path / "another")  # another install's uninstall: not its entries
    assert entry.exists() and linux.autostart_file().exists()
    linux.remove_from_menu(folder)
    assert not entry.exists() and not linux.menu_icon_file().exists() and not linux.autostart_file().exists()


@pytest.mark.skipif(os.name == "nt", reason="Linux paths in the entries")
def test_a_moved_appimage_fixes_its_entries(tmp_path, xdg, monkeypatch):
    mount = tmp_path / ".mount_abc"
    mount.mkdir()
    monkeypatch.setenv("APPIMAGE", "/home/me/Downloads/MangaVibe.AppImage")
    linux.add_to_menu(mount)
    linux.set_autostart(True, mount)
    assert not linux.refresh_menu_entry(mount)  # where it was: nothing to do
    monkeypatch.setenv("APPIMAGE", "/home/me/Apps/MangaVibe.AppImage")
    assert linux.refresh_menu_entry(mount)
    assert "Exec=/home/me/Apps/MangaVibe.AppImage\n" in linux.menu_entry_file().read_text()
    assert "Exec=/home/me/Apps/MangaVibe.AppImage --tray\n" in linux.autostart_file().read_text()
    assert not linux.refresh_menu_entry(mount)
    linux.menu_entry_file().write_text("[Desktop Entry]\nName=MangaVibe\nExec=/my/own/script\n")
    assert not linux.refresh_menu_entry(mount)  # someone's own entry: left alone
    monkeypatch.delenv("APPIMAGE")
    assert not linux.refresh_menu_entry(mount)  # only from an AppImage


@pytest.mark.skipif(os.name == "nt", reason="Linux paths in the entries")
def test_an_appimage_leaves_an_installed_folders_entries_alone(tmp_path, xdg, monkeypatch):
    """Installed with install.sh, then an AppImage started once (to try it): the menu and Start at
    login still start the installed MangaVibe. Once that folder is gone, the AppImage takes over."""
    folder = tmp_path / "opt" / "MangaVibe"
    folder.mkdir(parents=True)
    (folder / "mangavibe").write_text("")
    linux.add_to_menu(folder)
    linux.set_autostart(True, folder)
    monkeypatch.setenv("APPIMAGE", "/home/me/Downloads/MangaVibe.AppImage")
    assert not linux.refresh_menu_entry(tmp_path / ".mount_x")
    assert f"Exec={folder}/mangavibe\n" in linux.menu_entry_file().read_text()
    (folder / "mangavibe").unlink()  # uninstalled by hand
    assert linux.refresh_menu_entry(tmp_path / ".mount_x")
    assert "Exec=/home/me/Downloads/MangaVibe.AppImage\n" in linux.menu_entry_file().read_text()


def test_port_suggestion_stays_a_port():
    assert "65534" in linux.check_setup({"port": 65535}, lambda port: False)["error"]


def test_every_release_gets_the_linux_files():
    """linux.yml (#376 step 4): published releases build both formats on both processors and attach
    them, with their sha256, only after they were tried (here and on the newest Ubuntu)."""
    wf = (ROOT / ".github" / "workflows" / "linux.yml").read_text()
    assert "release:\n    types: [published]" in wf
    assert "workflow_dispatch:\n    inputs:\n      tag:" in wf  # by hand for a tag: the release skill's redo
    assert "runner: ubuntu-24.04 " in wf and "runner: ubuntu-24.04-arm " in wf
    assert "--appimage --tarball $version" in wf and 'version="--version ${TAG#v}"' in wf
    newer = wf[wf.index("  newer:"):wf.index("  attach:")]
    assert "runs-on: ubuntu-latest" in newer and "needs: app" in newer
    attach = wf[wf.index("  attach:"):]
    assert "needs: [app, newer]" in attach and "contents: write" in attach
    assert "if: github.event_name == 'release' || inputs.tag != ''" in attach
    assert wf.count("contents: write") == 1  # only attach writes
    for pattern in ("MangaVibe-*.AppImage", "MangaVibe-*.tar.gz", "MangaVibe-*.sha256"):
        assert pattern in attach
    appimage, tarball = make_app.package_names("1.0.0", "x86_64")
    assert appimage.startswith("MangaVibe-") and appimage.endswith(".AppImage") and tarball.endswith(".tar.gz")
    assert "linux.yml" in (ROOT / ".claude" / "skills" / "release" / "SKILL.md").read_text()


def test_package_names_and_parts():
    assert make_app.package_names("3.20.0", "x86_64") == ("MangaVibe-3.20.0-x86_64.AppImage",
                                                          "MangaVibe-3.20.0-linux-x86_64.tar.gz")
    assert {"install.sh", "AppRun", ".DirIcon", "mangavibe.desktop"} <= set(make_app.PARTS)
    entry = make_app.APPIMAGE_ENTRY
    assert "Exec=mangavibe\n" in entry and "Icon=mangavibe\n" in entry and "StartupWMClass=mangavibe\n" in entry
    for arch in ("x86_64", "aarch64"):
        for url, sha in (make_app.APPIMAGETOOL[arch], make_app.APPIMAGE_RUNTIME[arch]):
            assert url.startswith("https://github.com/AppImage/") and arch in url and len(sha) == 64
            assert "/continuous/" not in url  # a fixed release, not the moving one
    s = make_app.INSTALL_SH.read_text()
    assert s.startswith("#!/bin/sh\n") and "--uninstall" in s and "linux.add_to_menu(folder)" in s
    assert "is_mangavibe" in s  # never removes a folder that isn't MangaVibe's
