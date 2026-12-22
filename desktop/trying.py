"""What mac/try-app.py and linux/try-app.py have in common (issue #553): starting the built app with a data folder
of its own, waiting for things, and the rounds that go through updating and going back (1-5 of each script).
Not shipped."""

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

type Launcher = subprocess.Popen[bytes]

SHA_GOOD, SHA_BAD = "1" * 40, "2" * 40
UP_LINE = "[launcher] MangaVibe answers at "  # desktop/launcher.py supervise(), once it has seen the app answer


# ---------------- waiting and looking ----------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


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


def app_child(launcher_pid: int) -> int | None:
    """The app process a launcher started (python -m uvicorn), or None. By name: the process that keeps an
    AppImage's mount is a child of the launcher as well."""
    out = subprocess.run(["pgrep", "-P", str(launcher_pid), "-f", "uvicorn"], capture_output=True, text=True)
    pids = out.stdout.split()
    return int(pids[0]) if pids else None


def app_log(data: Path) -> str:
    return (data / "logs" / "mangavibe.log").read_text(errors="replace")


def times_up(data: Path) -> int:
    """How often the launcher has seen the app answer, from its log."""
    try:
        return app_log(data).count(UP_LINE)
    except OSError:
        return 0


def stopped_clean(data: Path, asked: str = "Quitting MangaVibe") -> bool:
    """The app shut down the clean way after the launcher last logged `asked`."""
    return "Application shutdown complete" in app_log(data).split(asked)[-1]


def end_all(pids: Iterable[int], how: signal.Signals = signal.SIGTERM) -> None:
    for pid in pids:
        try:
            os.kill(pid, how)
        except OSError:
            pass


def print_ends(files: Iterable[Path], lines: int = 80) -> None:
    """The end of each log that is there: what to look at when a round failed."""
    for f in files:
        if f.is_file():
            end = "\n".join(f.read_text(errors="replace").splitlines()[-lines:])
            print(f"\n----- {f.name} (end) -----\n{end}")


# ---------------- updating and going back ----------------


def restart_app(launcher: Launcher, data: Path) -> None:
    """Kill the app; the launcher starts it again. Returns once the old one is gone."""
    # only an app the launcher has seen answer counts as crashed (started again); killed before
    # that, it counts as a failed start and the launcher stops
    wait_until("the launcher to see the app answer", lambda: times_up(data) >= 1, 30)
    pid = app_child(launcher.pid)
    if pid is None:
        raise SystemExit("FAILED: the launcher has no app process")
    os.kill(pid, signal.SIGKILL)
    wait_until("the old app to go", lambda: app_child(launcher.pid) != pid, 30)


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


def update_rounds(kind: str, cmd: list[str], folder: Path, env: Callable[..., dict[str, str]]) -> None:
    """Rounds 1-4 and the stop of 5, without a window. `kind` is what the app says it is ("mac"), `cmd` starts
    it, `folder` has its files, env(**extra) is the environment to start it in."""
    name = {"mac": "a Mac app", "linux": "a Linux app"}[kind]
    base_sha = (folder / "base" / "sha").read_text().strip()
    data = Path(tempfile.mkdtemp(prefix="mangavibe-try-")).resolve()
    code = data / "code"
    port = free_port()
    environment = env(
        DATA_DIR=str(data), PORT=str(port), LIBRARY_PATHS=str(folder / "examples"), AUTO_UPDATE="1", START_WORKERS="0"
    )
    print(f"Data folder {data}, port {port}")
    output = open(data / "launcher-output.txt", "a")  # noqa: SIM115 - every launcher writes to it until the end
    running: list[Launcher] = []

    def start() -> Launcher:
        running.append(subprocess.Popen([*cmd, "--headless"], env=environment, stdout=output, stderr=subprocess.STDOUT))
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
        assert u["install"] == kind and u["supported"], u
        assert u["current"]["builtin"], u
        print(f"1. Started: {name}, running the code that came with it")

        good = a_version(code, folder, SHA_GOOD, base_sha)
        (code / "current").write_text(SHA_GOOD + "\n")
        restart_app(launcher, data)  # while it runs, as after an update
        wait_until("the downloaded version to run", lambda: get(port, "/api/update")["current"]["sha"] == SHA_GOOD)
        wait_until("the downloaded version to mark itself started", lambda: (good / ".ok").exists(), 30)
        print("2. Updated: the downloaded version runs and is marked as started")

        stop(launcher)  # the launcher gives up after 3 crashes in 10 minutes: quit and start it again from here
        assert stopped_clean(data, "Stopping MangaVibe, as the system asked"), "the app wasn't stopped the clean way"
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
        ok = True
    finally:
        for launcher in running:  # SIGTERM: the launcher stops its app (a kill -9 would leave it running)
            if launcher.poll() is None:
                child = app_child(launcher.pid)
                launcher.send_signal(signal.SIGTERM)
                try:
                    launcher.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    end_all([pid for pid in (child, launcher.pid) if pid], signal.SIGKILL)
        output.close()
        if not ok:
            print_ends((data / "launcher-output.txt", data / "logs" / "mangavibe.log"))
    shutil.rmtree(data, ignore_errors=True)
