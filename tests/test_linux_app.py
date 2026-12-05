"""linux/make-app.py and the start script (issue #376), the parts that run anywhere. The folder itself
is built and tried on Linux runners (.github/workflows/linux.yml, linux/try-app.py)."""
import importlib.util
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
    files = updater.INSTALLER_FILES["linux"]
    for name in make_app.INSTALL_FILES:
        assert files[f"desktop/{name}"] == name and (ROOT / "desktop" / name).is_file()
    assert files["linux/make-app.py"] == "make-app.py" and files["linux/mangavibe.sh"] == "mangavibe.sh"
    assert make_app.START == ROOT / "linux" / "mangavibe.sh"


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
    """A build that stopped half way (no base/sha yet) is cleared, not refused."""
    dest = tmp_path / "MangaVibe"
    (dest / "python").mkdir(parents=True)
    (dest / "tools").mkdir()
    (dest / "mangavibe").write_text("")
    make_app.clear(dest)
    assert list(dest.iterdir()) == []


def test_clear_refuses_another_folder(tmp_path):
    (tmp_path / "Documents").mkdir()
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path)
    assert (tmp_path / "Documents").is_dir()


def test_clear_keeps_what_else_is_in_a_built_folder(tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "sha").write_text("abc\n")
    (tmp_path / "notes.txt").write_text("mine")
    make_app.clear(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["notes.txt"]


def test_start_script():
    s = make_app.START.read_text()
    assert s.startswith("#!/bin/sh\n")
    assert "unset PYTHONHOME PYTHONPATH" in s and "PYTHONNOUSERSITE=1" in s
    assert "PYTHONPYCACHEPREFIX=" in s and "/mangavibe/pycache" in s  # nothing written into the folder
    assert 'exec "$python" -s "$here/launcher.py" "$@"' in s


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the shell script")
def test_start_script_runs_the_launcher(tmp_path):
    """Through a link (~/.local/bin/mangavibe), with a terminal's PYTHONPATH and a relative
    XDG_CACHE_HOME: the folder's python3 gets the launcher, the arguments and a clean environment."""
    folder = tmp_path / "MangaVibe"
    (folder / "python" / "bin").mkdir(parents=True)
    fake = folder / "python" / "bin" / "python3"
    fake.write_text('#!/bin/sh\n[ "$1" = -c ] && exit 0\necho "args:$*"\necho "path:${PYTHONPATH-unset}"\n'
                    'echo "cache:$PYTHONPYCACHEPREFIX"\n')
    fake.chmod(0o755)
    start = folder / "mangavibe"
    start.write_bytes(make_app._lf(make_app.START))
    start.chmod(0o755)
    link = tmp_path / "bin" / "mangavibe"
    link.parent.mkdir()
    link.symlink_to(start)
    env = {**os.environ, "PYTHONPATH": "/elsewhere", "HOME": str(tmp_path), "XDG_CACHE_HOME": "relative"}
    out = subprocess.run([str(link), "--headless", "a b"], capture_output=True, text=True, env=env).stdout
    assert f"args:-s {folder}/launcher.py --headless a b" in out
    assert "path:unset" in out and f"cache:{tmp_path}/.cache/mangavibe/pycache" in out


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
    assert out.returncode == 1 and "glibc" in out.stderr and "Docker" in out.stderr
