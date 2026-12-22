"""Start MangaVibe without Docker: the desktop apps for Windows (issue #365), Mac (#375) and Linux
(#376). Does what docker/entrypoint.sh does in the container: picks the code to run, gives up on a
downloaded version that fails to start 3 times, and starts uvicorn. The Start menu runs it as
`python\\pythonw.exe launcher.py` (MangaVibe.app as `python/bin/python3 launcher.py`), so there is
no console: everything goes to mangavibe.log in log_dir().

The install folder (built by windows/make-folder.py; on a Mac it is MangaVibe.app/Contents/Resources):
  launcher.py      this file (desktop/launcher.py in the repo), the same on every platform
  windows.py       the window and tray icon on Windows (desktop/windows.py; mac.py, linux.py elsewhere)
  shared.py        what the window modules of the three have in common
  mangavibe.ico    their icon
  python\\         standalone Python with the packages from requirements.txt
  tools\\           7-Zip and uv (put on PATH for the app)
  app\\, examples\\  the code that came with this install ("built-in", like /app in the image)
  base\\            what this install was built with: requirements.txt, launcher.py, windows.py, shared.py,
                   make-folder.py, building.py, sha (like /opt/mangavibe/image in the image; app/updater.py
                   INSTALLER_FILES says which ones a new version must not change)

DATA_DIR (see data_dir()) is like the /data volume. Its launcher.json holds the settings a container
gets from environment variables: {"port": 8090, "library_paths": ["D:\\\\Manga"], "host": "127.0.0.1"}
(0.0.0.0 for phones on the network). Environment variables of the same name (PORT, LIBRARY_PATHS,
HOST) win.

The app runs as a child process. When it exits with RESTART_EXIT (an update or going back), it is
started again from the newly chosen code folder. Only the standard library is used here, so the
launcher works even when the packages are broken. What differs between Windows, Mac and Linux is
behind sys.platform here (folders, dialogs, tying the app to the launcher); the window and tray are
in the platform's own module (see _desktop()).

What the person sees (windows.py): the MangaVibe window, and a tray icon that keeps the app running
after the window is closed. Without WebView2 the tray opens the browser; without the tray packages
(or a module for this platform) the launcher opens the browser and runs until it's ended.
Arguments: --tray starts in the tray only (start at sign-in), --browser opens the browser instead of
the window, --headless runs only the server (no window, tray or browser), --quit asks a running
MangaVibe to quit (the installer).
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO

INSTALL = Path(__file__).resolve().parent
# the module with the window and tray (or menu bar icon) for each platform, next to this file
DESKTOP_MODULES = {"win32": "windows", "darwin": "mac"}  # anything else: linux.py (the BSDs too)
type Say = Callable[[str], None]  # where a message goes: log() or a test's list
type App = subprocess.Popen[bytes]  # the app's process
# {"proc": the running app, "stopping": Quit was asked for, "stop_app": stop_app}: shared with the window
type Control = dict[str, Any]


def desktop_module(platform: str | None = None) -> str:
    """windows, mac or linux: this platform's window module, and the app/updater.py PLATFORM whose
    installer files a version is compared with."""
    return DESKTOP_MODULES.get(platform or sys.platform, "linux")


RESTART_EXIT = 75  # the app exits with this to be started again (app/updater.py restart())
MAX_TRIES = 3  # failed starts before a downloaded version is given up (as in docker/entrypoint.sh)
LOG_MAX = 5 * 1024 * 1024
CRASH_WINDOW = 600  # seconds: 3 crashes of a running app within this time and the launcher gives up
DEFAULT_PORT = 8090


# ---------------- settings ----------------


def data_dir(platform: str | None = None) -> Path:
    """DATA_DIR from the environment, else where each platform keeps an app's data:
    %LOCALAPPDATA%\\MangaVibe, ~/Library/Application Support/MangaVibe, $XDG_DATA_HOME/mangavibe."""
    env = os.environ.get("DATA_DIR", "").strip()
    if env:
        return Path(env)
    platform = platform or sys.platform
    if platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "MangaVibe"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MangaVibe"
    base = os.environ.get("XDG_DATA_HOME", "").strip()  # a relative one is invalid (XDG spec): ignored
    return (Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "share") / "mangavibe"


def log_dir(data: Path, platform: str | None = None) -> Path:
    """The log's folder: DATA_DIR/logs, but ~/Library/Logs/MangaVibe on a Mac (where Console.app
    looks) unless DATA_DIR was given (a second MangaVibe, a test: its log stays with its data)."""
    platform = platform or sys.platform
    if platform == "darwin" and not os.environ.get("DATA_DIR", "").strip():
        return Path.home() / "Library" / "Logs" / "MangaVibe"
    return data / "logs"


def settings(data: Path) -> dict[str, Any]:
    """{port, host, library_paths, open_browser} from DATA_DIR\\launcher.json; environment variables win."""
    saved: object = {}
    try:
        saved = json.loads((data / "launcher.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log(f"launcher.json could not be read, so the defaults are used: {e}")
    if not isinstance(saved, dict):
        saved = {}
    # no "library_paths" at all: %USERPROFILE%\Manga as before; [] (what the installer writes when no
    # folder was chosen) means none, and folders are added in Settings
    paths = saved.get("library_paths", [str(Path.home() / "Manga")])
    if isinstance(paths, str):
        paths = [paths]
    paths = [str(p).strip() for p in paths or [] if str(p).strip()]
    if os.environ.get("LIBRARY_PATHS", "").strip():
        paths = [p.strip() for p in os.environ["LIBRARY_PATHS"].split(",") if p.strip()]
    raw = os.environ.get("PORT", "").strip() or saved.get("port") or DEFAULT_PORT
    try:
        port = int(raw)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        log(f"Port {raw!r} isn't a port number (1-65535), so {DEFAULT_PORT} is used")
        port = DEFAULT_PORT
    # Only this PC by default: a laptop on a café's Wi-Fi doesn't show its library to the room.
    # "host": "0.0.0.0" lets phones and tablets on the network read too (Windows asks about the firewall).
    host = os.environ.get("HOST", "").strip() or str(saved.get("host") or "127.0.0.1")
    return {
        "port": port,
        "host": host,
        "library_paths": paths,
        "open_browser": saved.get("open_browser", True) is not False,
    }


def first_run_needed(data: Path, desktop: ModuleType | None) -> bool:
    """True when the window should ask for the settings first (the Mac app: there's no installer
    wizard to ask for them, issue #375). Not when launcher.json is there, nor when the environment
    already gives the folders or the port (a second MangaVibe, a test), nor when the data folder
    was used already (a database: it ran with the defaults, e.g. --headless, and may still run)."""
    if not getattr(desktop, "HAS_FIRST_RUN", False) or (data / "launcher.json").exists():
        return False
    if (data / "mangavibe.db").exists():
        return False
    return not any(os.environ.get(name, "").strip() for name in ("LIBRARY_PATHS", "PORT"))


def install_sha(install: Path = INSTALL) -> str:
    """The commit this install was built from ("" when unknown), like /opt/mangavibe/image/sha."""
    return _read(install / "base" / "sha") or ""


# ---------------- which code runs (docker/entrypoint.sh) ----------------


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _write(path: Path, text: str) -> None:
    path.write_text(text + "\n", encoding="utf-8")


def _plain_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and Path(name).name == name and "/" not in name


def pick_code(code: Path, base_sha: str, auto_update: bool = True, say: Say | None = None) -> Path | None:
    """The folder to run, DATA_DIR\\code\\<sha>, or None for the install's own code. Applies
    docker/entrypoint.sh's rules to code\\current, code\\previous and code\\failed:
    - a download made for another install (its .image isn't this install's sha) is dropped: a newer
      installer's own code is at least as new;
    - a version without .ok (it never got as far as a working start) counts its tries in .tries, and
      after MAX_TRIES it is written to code\\failed and code\\previous (if it once started) runs instead."""
    say = say or log
    current = code / "current"
    folder: Path | None
    if base_sha and current.is_file():
        sha = _read(current) or ""
        if (_read(code / sha / ".image") if _plain_name(sha) else None) != base_sha:
            say(f"New installer, so its own code is used instead of downloaded version {sha}")
            current.unlink(missing_ok=True)
    if not auto_update or not current.is_file():
        return None
    sha = _read(current) or ""
    if not _plain_name(sha):
        return None
    folder = code / sha
    if (folder / "app" / "main.py").is_file() and not (folder / ".ok").exists():
        try:
            tries = int(_read(folder / ".tries") or 0)
        except ValueError:
            tries = 0
        if tries >= MAX_TRIES:
            say(f"Version {sha} did not start {MAX_TRIES} times, so it is not used. See the log above for the error.")
            _write(code / "failed", sha)
            prev = _read(code / "previous") or ""
            if _plain_name(prev) and prev != sha and (code / prev / ".ok").exists():
                _write(current, prev)
                folder = code / prev
            else:
                current.unlink(missing_ok=True)
                folder = None
        else:
            _write(folder / ".tries", str(tries + 1))
    if folder is not None and (folder / "app" / "main.py").is_file():
        say(f"Running version {folder.name}")
        return folder
    return None


# ---------------- log ----------------


class LogFile:
    """DATA_DIR\\logs\\mangavibe.log; at LOG_MAX it moves to mangavibe.1.log and starts again."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "mangavibe.log"
        self.lock = threading.Lock()
        self.f: TextIO | None = None
        self.limit = LOG_MAX
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        self._open()

    def _open(self) -> None:
        """Open the log, moving a full one to mangavibe.1.log first. When that can't be done (another
        program has the file open), it keeps writing to the full one and tries again a bit later."""
        self.f = None
        try:
            if self.path.exists() and self.path.stat().st_size > LOG_MAX:
                os.replace(self.path, self.path.with_name("mangavibe.1.log"))
        except OSError:
            pass
        try:
            self.f = open(self.path, "a", encoding="utf-8", errors="replace")  # noqa: SIM115 - kept open, closed by close()
            self.limit = max(LOG_MAX, self.f.tell() + LOG_MAX // 5)
        except OSError:
            self.f = None

    def write(self, line: str) -> None:
        line = line.rstrip("\r\n")
        with self.lock:
            if sys.stdout is not None:  # python.exe from a console: show it there too
                try:
                    print(line, flush=True)
                except (OSError, ValueError):
                    pass
            if self.f is None:
                return
            try:
                self.f.write(line + "\n")
                self.f.flush()
                if self.f.tell() > self.limit:
                    self.f.close()
                    self._open()
            except (OSError, ValueError):
                pass


_log: LogFile | None = None


def log(message: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} [launcher] {message}"
    if _log is not None:
        _log.write(line)
    elif sys.stdout is not None:
        print(line, flush=True)


class _StderrToLog:
    """sys.stderr for pythonw.exe, which has none: lines go into the log."""

    def __init__(self) -> None:
        self.buf = ""

    def write(self, text: str) -> int:
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip() and _log is not None:
                _log.write(line)
        return len(text)

    def flush(self) -> None:
        pass


def _no_console() -> bool:
    """True when nobody sees what is printed: pythonw.exe on Windows (no stdout), or an app started
    from Finder, the Dock or a desktop menu (output isn't a terminal). systemd keeps the output in
    its journal, so a service (INVOCATION_ID) has a console of sorts and no one to click a dialog."""
    if sys.platform == "win32":
        return sys.stdout is None
    if os.environ.get("INVOCATION_ID"):
        return False
    try:
        return not os.isatty(2)
    except OSError:
        return True


def _dialog_command(
    message: str, platform: str | None = None, which: Callable[[str], str | None] | None = None
) -> list[str] | None:
    """The command that shows `message` on a Mac or Linux desktop, or None when there is none. The
    text goes in as an argument, never into a script, so quotes in it can't break anything."""
    import shutil

    platform, which = platform or sys.platform, which or shutil.which
    if platform == "darwin":
        return [
            "osascript",
            "-e",
            "on run argv",
            "-e",
            'display alert "MangaVibe" message (item 1 of argv) as warning',
            "-e",
            "end run",
            message,
        ]
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None  # no desktop to show it on
    if which("zenity"):
        return ["zenity", "--warning", "--title=MangaVibe", "--no-markup", "--text", message]
    if which("kdialog"):
        return ["kdialog", "--title", "MangaVibe", "--sorry", message]
    if which("notify-send"):
        return ["notify-send", "--", "MangaVibe", message]
    return None


def tell(message: str) -> None:
    """Log it, and show it in a window when there is no console to read it in."""
    log(message)
    if not _no_console():
        return
    try:
        if sys.platform == "win32":  # pythonw.exe (stderr may be _StderrToLog)
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "MangaVibe", 0x30)  # MB_ICONWARNING
            return
        cmd = _dialog_command(message)
        if cmd:
            subprocess.run(cmd, timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------- the app process ----------------


def app_env(data: Path, opts: dict[str, Any], app_dir: Path, install: Path = INSTALL) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "DATA_DIR": str(data),
            "PORT": str(opts["port"]),
            # no folders chosen: "," is an empty list to the app (an empty value would mean its /manga),
            # and the person adds folders in Settings > Library folders
            "LIBRARY_PATHS": ",".join(opts["library_paths"]) or ",",
            "MANGAVIBE_INSTALL": str(install),  # app/config.py: base\ and app\ take the Docker image's place
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
            # packages someone once put in %APPDATA%\Python with `pip install --user` must not replace
            # the install's own (also for what the app starts itself: the updater's test run, uv)
            "PYTHONNOUSERSITE": "1",
        }
    )
    env.pop("PYTHONHOME", None)
    tools = install / "tools"
    if tools.is_dir():  # app/scanner/archives.py looks for 7z on PATH
        env["PATH"] = str(tools) + os.pathsep + env.get("PATH", "")
    deps = app_dir / "deps"
    if deps.is_dir():
        env["PYTHONPATH"] = str(deps)
    else:
        env.pop("PYTHONPATH", None)
    return env


def python_exe(install: Path | None = None) -> str:
    """The Python the app runs on. Windows: python.exe next to pythonw.exe, so the app gets a
    console-less process of its own with output the launcher can read. Mac: the launcher runs inside
    MangaVibe.app's own program (mac/stub.c, sys.executable), the app on Resources/python/bin/python3."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    if exe.name.lower() == "pythonw.exe" and console.is_file():
        return str(console)
    bundled = Path(install or INSTALL) / "python" / "bin" / "python3"
    if sys.platform == "darwin" and not exe.name.startswith("python") and bundled.is_file():
        return str(bundled)
    return str(exe)


def app_command(app_dir: Path, opts: dict[str, Any]) -> list[str]:
    return [
        python_exe(),
        "-s",
        "-m",
        "uvicorn",
        "app.main:app",
        "--app-dir",
        str(app_dir),  # -s: no user site
        "--host",
        opts["host"],
        "--port",
        str(opts["port"]),
        "--proxy-headers",
        "--no-access-log",
    ]


def _kill_with_launcher(proc: App) -> None:
    """Put the app in a job object that Windows closes with the launcher: ending the launcher in Task
    Manager then ends the app (and the 7-Zip/uv it runs) too, instead of leaving the port taken.
    On a Mac or Linux the launcher stops the app itself when it is asked to end (SIGTERM, see run());
    only a kill -9 of the launcher leaves the app running."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class Io(ctypes.Structure):
        _fields_ = [
            (n, ctypes.c_uint64)
            for n in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", Io),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = (
        job
        and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # extended info
        and k32.AssignProcessToJobObject(job, int(proc._handle))
    )
    if not ok:
        log(
            f"Could not tie the app to the launcher (error {ctypes.get_last_error()}); "
            "ending the launcher may leave the app running"
        )
    proc._mangavibe_job = job  # the handle stays open as long as the launcher runs


def start_app(app_dir: Path, data: Path, opts: dict[str, Any]) -> App:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        app_command(app_dir, opts),
        cwd=str(app_dir),
        env=app_env(data, opts, app_dir),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=flags,
    )
    _kill_with_launcher(proc)

    def copy() -> None:
        for raw in proc.stdout or ():  # always there: stdout=PIPE
            line = raw.decode("utf-8", "replace")
            if _log is not None:
                _log.write(line)
            elif sys.stdout is not None:
                print(line, end="", flush=True)

    threading.Thread(target=copy, daemon=True, name="app-output").start()
    return proc


def reach_at(host: str) -> str:
    """The address to reach an app listening on `host`: this PC's own for "all addresses"."""
    host = host.strip("[]")
    if host in ("", "0.0.0.0", "localhost") or host.startswith("127."):
        return "127.0.0.1"
    if host == "::":
        return "::1"
    return host


def _url(host: str, port: int, path: str = "") -> str:
    host = reach_at(host)
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}{path}"


def answers(host: str, port: int, timeout: float = 2) -> bool:
    """True when MangaVibe answers /api/health there."""
    try:
        with urllib.request.urlopen(_url(host, port, "/api/health"), timeout=timeout) as r:
            return json.loads(r.read() or b"{}").get("ok") is True
    except Exception:  # noqa: BLE001 - not up yet, or something else answers there: not healthy
        return False


def port_taken(host: str, port: int) -> bool:
    import socket

    try:
        with socket.create_connection((reach_at(host), port), timeout=1):
            return True
    except OSError:
        return False


def wait_until_up(proc: App, host: str, port: int, limit: float = 180) -> bool:
    """True once the app answers; False when it exits first or takes longer than `limit` seconds."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        if answers(host, port, timeout=1):
            return True
        time.sleep(0.5)
    return False


def after_exit(rc: int, app_dir: Path | None, was_up: bool, crashes: Iterable[float], now: float) -> str:
    """What to do once the app has exited: "restart" or "stop". app_dir: the downloaded version it
    ran (None for the install's own code); crashes: times of earlier crashes after a good start."""
    if rc == RESTART_EXIT:
        return "restart"
    if rc == 0:
        return "stop"  # stopped on purpose (Ctrl+C, Quit)
    if app_dir is not None and not (app_dir / ".ok").exists():
        return "restart"  # a new version that didn't start: try again, pick_code() rolls it back after 3 tries
    if was_up:
        recent = [t for t in crashes if now - t < CRASH_WINDOW]
        return "restart" if len(recent) < 2 else "stop"
    return "stop"


def open_browser(host: str, port: int) -> None:
    url = _url(host, port, "/")
    webbrowser.open(url.replace("127.0.0.1", "localhost", 1))


def stop_app(proc: App | None, wait: float = 15) -> None:
    """Stop the app the clean way: "stop" on its stdin makes it shut down as on Ctrl+C (see
    _stop_when_asked in app/main.py), so a scan or backup isn't cut off mid-write. Only when it
    hasn't ended after `wait` seconds (an older version without that, a stuck app) is it killed."""
    if proc is None or proc.poll() is not None:
        return
    if proc.stdin is not None:  # always there for start_app's (stdin=PIPE)
        try:
            proc.stdin.write(b"stop\n")
            proc.stdin.flush()
            proc.wait(timeout=wait)
            return
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    log("The app didn't stop by itself, so it is ended")
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def supervise(data: Path, opts: dict[str, Any], on_up: Callable[[str], object], control: Control | None = None) -> int:
    """Start the app and start it again after an update or a crash, until it stops for good.
    on_up(url) is called each time it answers. control: {"proc": the running app, "stopping": set by
    Quit in the tray, which then stops the app with stop_app()}. Returns the exit code."""
    control = control if control is not None else {"stopping": False, "proc": None}
    control["stop_app"] = stop_app
    host, port = opts["host"], opts["port"]
    url = _url(host, port, "/").replace("127.0.0.1", "localhost", 1)
    auto_update = os.environ.get("AUTO_UPDATE", "1").strip() != "0"
    crashes: list[float] = []
    proc: App | None = None
    while True:
        try:
            (data / "code").mkdir(parents=True, exist_ok=True)
            download = pick_code(data / "code", install_sha(), auto_update)
            proc = start_app(download or INSTALL, data, opts)
            control["proc"] = proc
            if control["stopping"]:  # Quit came while it was starting
                proc.terminate()
            up = wait_until_up(proc, host, port)
            if up:
                log(f"MangaVibe answers at {url}")  # from here on, an exit is a crash (after_exit)
                on_up(url)
            rc = proc.wait()
        except KeyboardInterrupt:
            log("Stopping MangaVibe")
            stop_app(proc)
            return 0
        if control["stopping"]:
            log("MangaVibe stopped")
            return 0
        now = time.monotonic()
        step = after_exit(rc, download, up, crashes, now)
        if rc not in (0, RESTART_EXIT) and up:
            crashes.append(now)
        if step == "stop":
            if rc != 0:
                tell(f"MangaVibe stopped with an error (exit code {rc}). The log is in {log_dir(data)}.")
            return rc
        log(
            "MangaVibe exited to be restarted"
            if rc == RESTART_EXIT
            else f"MangaVibe exited with code {rc}, starting it again"
        )


def _desktop(platform: str | None = None) -> ModuleType | None:
    """This platform's window and tray module next to the launcher (windows.py, mac.py, linux.py),
    or None when there is none or its packages can't be loaded."""
    name = desktop_module(platform)
    if not (INSTALL / f"{name}.py").is_file():
        log("No app window or tray icon on this system; MangaVibe opens in the browser")
        return None
    try:
        sys.path.insert(0, str(INSTALL))
        import importlib

        desktop = importlib.import_module(name)
        if not desktop.tray_available():
            log(getattr(desktop, "NO_TRAY", "No tray icon on this system") + "; MangaVibe opens in the browser")
            return None
        return desktop
    except Exception as e:  # noqa: BLE001 - a tray or window toolkit failing in any way: the browser instead
        log(f"No tray icon or window ({e}); MangaVibe opens in the browser")
        return None
    finally:
        if sys.path and sys.path[0] == str(INSTALL):
            sys.path.pop(0)


def stop_when_asked(control: Control) -> None:
    """Quit as the tray's Quit does: supervise() returns once the app has ended, the app stopped the
    clean way (stop_app) in a thread of its own. Safe to call from a signal handler: it only sets a
    flag and starts a thread (the log is written from that thread, never under the handler)."""
    if control.get("stopping"):
        return
    control["stopping"] = True

    def work() -> None:
        log("Stopping MangaVibe, as the system asked")
        stop_app(control.get("proc"))

    threading.Thread(target=work, daemon=True, name="stop").start()


def _stop_on_sigterm(control: Control) -> None:
    """Mac and Linux: logging out, `kill` or systemd send SIGTERM; the app is then stopped the clean
    way (stop_when_asked) instead of being left running. A SIGTERM while the app is starting is
    handled too: supervise() ends an app that starts after "stopping" was set.
    Only for supervise() on the main thread: with a window, the platform module handles it."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        return
    signal.signal(signal.SIGTERM, lambda signum, frame: stop_when_asked(control))


def quit_running(data: Path, host: str, port: int, desktop: ModuleType | None, wait: float = 30) -> int:
    """--quit: ask the running MangaVibe to quit (as its tray's Quit does) and wait until the port
    is free. 0 when nothing runs any more; 1 when it couldn't be asked or didn't stop in time
    (the installer then ends the processes itself)."""
    if not answers(host, port) and not (data / "launcher.port").exists():
        return 0
    if desktop is None or not desktop.ask_running(data, "quit"):
        log("Asked to quit, but the running MangaVibe has no tray to ask")
        return 1
    log("Asked to quit by the installer")
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not port_taken(host, port) and not (data / "launcher.port").exists():
            return 0
        time.sleep(0.5)
    return 1


def run(argv: list[str] | None = None) -> int:
    global _log
    args = argparse.ArgumentParser(prog="launcher.py")
    args.add_argument("--tray", action="store_true", help="start in the tray, without a window (start at sign-in)")
    args.add_argument("--browser", action="store_true", help="open the browser instead of the MangaVibe window")
    args.add_argument("--quit", action="store_true", help="ask a running MangaVibe to quit, and wait (the installer)")
    args.add_argument(
        "--headless",
        action="store_true",
        help="only the server: no window, tray or browser (the release workflow's check)",
    )
    args = args.parse_args(argv)
    data = data_dir()
    if args.quit:  # before the log: --quit mustn't make a data folder where there is none
        opts = settings(data)
        return quit_running(data, opts["host"], opts["port"], _desktop())
    _log = LogFile(log_dir(data))
    # pythonw.exe (no stderr), a Mac app opened from Finder (stderr is /dev/null): tracebacks, e.g.
    # of the window's threads, go into the log
    if sys.stderr is None or _no_console():
        sys.stderr = _StderrToLog()
    try:  # a new Mac's ~/Library/Application Support/MangaVibe: the first-run page saves into it
        data.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"The data folder {data} can't be made: {e}")
    opts = settings(data)
    host, port = opts["host"], opts["port"]
    desktop = None if args.headless else _desktop()
    window = desktop is not None and not args.browser and desktop.window_available()
    first_run = window and first_run_needed(data, desktop)
    if first_run and desktop is not None:  # the first-run page checks the port it is given; one may be open
        if desktop.ask_running_to_show(data):
            return 0
    elif answers(host, port):
        log(f"MangaVibe is already running on port {port}")
        if args.tray or args.headless:
            return 0
        if desktop is None or not desktop.ask_running_to_show(data):  # its window comes to the front
            open_browser(host, port)
        return 0
    elif port_taken(host, port):
        tell(
            f"Port {port} is used by another program, so MangaVibe can't start. "
            f"Choose another port in {data / 'launcher.json'}."
        )
        return 1
    log(
        f"Starting MangaVibe from {INSTALL}, data in {data}, "
        + ("first run: asking for the settings" if first_run else f"{host} port {port}")
    )
    hidden = (args.tray or args.headless or not opts["open_browser"]) and not first_run
    if desktop is not None:
        if not window and not args.browser:
            log(
                getattr(desktop, "NO_WINDOW", "The app window can't be shown here")
                + ", so MangaVibe opens in the browser"
            )
        url = _url(host, port, "/").replace("127.0.0.1", "localhost", 1)
        extra = {"first_run": True} if first_run else {}
        app = desktop.Desktop(INSTALL, data, url, log, start_hidden=hidden, with_window=window, **extra)
        # the settings are read when the app starts: after the first-run page has saved them
        return app.run(lambda on_up, control: supervise(data, settings(data), on_up, control))
    opened: list[str] = []

    def first_up(url: str) -> None:
        if not opened and not hidden:
            opened.append(url)
            webbrowser.open(url)

    control = {"stopping": False, "proc": None}
    _stop_on_sigterm(control)  # supervise() runs on the main thread here (a window's loop handles its own)
    return supervise(data, opts, first_up, control)


if __name__ == "__main__":
    sys.exit(run())
