"""Go through what the Linux app does with updates (issue #376), on Linux, with a data folder of its
own (your MangaVibe's data isn't touched):

    python3 linux/try-app.py                       # linux/build/MangaVibe
    python3 linux/try-app.py ~/.local/opt/MangaVibe

1. It starts (<folder>/mangavibe --headless) and answers, as a Linux app ("install": "linux").
2. An update: a downloaded version in DATA_DIR/code/<sha> with code/current pointing at it, as
   app/updater.py leaves it. After the app restarts, the launcher runs that version and the version
   marks itself started (.ok).
3. SIGTERM (logging out, `kill`, systemd) stops the app and the launcher cleanly; started again
   without code/current, it runs the code that came with the app (going back).
4. A broken version: it fails to start 3 times, then the launcher goes back to the one before it
   (code/failed, code/current).
5. Quit with SIGTERM. Nothing was written into the app's folder (it may be a read-only AppImage).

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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHA_GOOD, SHA_BAD = "1" * 40, "2" * 40
UP_LINE = "[launcher] MangaVibe answers at "  # desktop/launcher.py supervise(), once it has seen the app answer


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, path, timeout=2):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def wait_until(what, test, limit=120):
    end = time.monotonic() + limit
    error = None
    while time.monotonic() < end:
        try:
            if test():
                return
        except Exception as e:
            error = e
        time.sleep(0.5)
    raise SystemExit(f"FAILED: {what} (waited {limit} s)" + (f"; last error: {error!r}" if error else ""))


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def app_child(launcher):
    """The app process the launcher started (python -m uvicorn), or None. The start script execs the
    launcher, so the launcher is the process that was started."""
    out = subprocess.run(["pgrep", "-P", str(launcher.pid)], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def times_up(data):
    """How often the launcher has seen the app answer, from its log."""
    try:
        return (data / "logs" / "mangavibe.log").read_text(errors="replace").count(UP_LINE)
    except OSError:
        return 0


def restart_app(launcher, data):
    """Kill the app; the launcher starts it again. Returns once the old one is gone."""
    # only an app the launcher has seen answer counts as crashed (started again); killed before
    # that, it counts as a failed start and the launcher stops
    wait_until("the launcher to see the app answer", lambda: times_up(data) >= 1, 30)
    pid = app_child(launcher)
    if pid is None:
        raise SystemExit("FAILED: the launcher has no app process")
    os.kill(pid, signal.SIGKILL)
    wait_until("the old app to go", lambda: app_child(launcher) != pid, 30)


def a_version(code, folder, sha, base_sha, broken=False):
    """DATA_DIR/code/<sha> as the updater leaves a download: the code and .image (the app it was made for)."""
    d = code / sha
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(folder / "app", d / "app", ignore=skip)
    shutil.copytree(folder / "examples", d / "examples", ignore=skip)
    (d / ".image").write_text(base_sha + "\n")
    if broken:
        (d / "app" / "main.py").write_text("raise SystemExit('a broken version')\n")
    return d


def snapshot(folder):
    """Every path in the folder with its size and time: what running it must not change."""
    return {str(p.relative_to(folder)): (p.lstat().st_size, p.lstat().st_mtime_ns) for p in folder.rglob("*")}


def main():
    given = [a for a in sys.argv[1:] if not a.startswith("--")]
    folder = Path(given[0] if given else ROOT / "linux" / "build" / "MangaVibe").expanduser().resolve()
    program = folder / "mangavibe"
    if not program.is_file():
        sys.exit(f"No MangaVibe folder at {folder}. Build it with: python3 linux/make-app.py")
    base_sha = (folder / "base" / "sha").read_text().strip()
    before = snapshot(folder)
    data = Path(tempfile.mkdtemp(prefix="mangavibe-try-")).resolve()
    code = data / "code"
    port = free_port()
    env = {**os.environ, "DATA_DIR": str(data), "PORT": str(port), "LIBRARY_PATHS": str(folder / "examples"),
           "AUTO_UPDATE": "1", "START_WORKERS": "0", "XDG_CACHE_HOME": str(data / "cache")}
    print(f"Data folder {data}, port {port}")
    output = open(data / "launcher-output.txt", "a")
    running = []

    def start():
        running.append(subprocess.Popen([str(program), "--headless"], env=env, stdout=output, stderr=subprocess.STDOUT))
        wait_until("the app to answer", lambda: get(port, "/api/health")["ok"])
        return running[-1]

    def stop(launcher):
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
        assert "Application shutdown complete" in log.split("Stopping MangaVibe, as the system asked")[-1], \
            "the app wasn't stopped the clean way"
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
        changed = sorted(k for k, v in snapshot(folder).items() if before.get(k) != v)
        assert not changed, f"running it wrote into the app's folder: {changed[:10]}"
        assert (data / "cache" / "mangavibe" / "pycache").is_dir(), "no bytecode cache in XDG_CACHE_HOME"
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
    print("All good")


if __name__ == "__main__":
    main()
