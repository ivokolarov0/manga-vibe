"""What the builds of the desktop apps have in common (issue #553): windows/make-folder.py, mac/make-app.py and
linux/make-app.py import this, and each keeps its own downloads (with their sha256), its own steps and what
goes around the folder (the installer, the .dmg, the AppImage).

`folder` is the install folder that desktop/launcher.py describes. It isn't shipped to run, but every app keeps
a copy in base/: a new version that builds the app in another way needs a new installer (app/updater.py
INSTALLER_FILES).
"""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# what every app keeps in base/ (repo path -> name there); each build adds its own files
SHARED_FILES = {
    "desktop/launcher.py": "launcher.py",
    "desktop/shared.py": "shared.py",
    "desktop/building.py": "building.py",
}
ICON = ROOT / "app" / "web" / "static" / "icons" / "icon-512.png"
EXE = ".exe" if sys.platform == "win32" else ""


# ---------------- downloads ----------------


def download_file(downloads: Path, url: str) -> Path:
    """Where fetch() keeps a download."""
    return downloads / url.rsplit("/", 1)[1]


def fetch(downloads: Path, url: str, sha256: str) -> bytes:
    """The file's bytes, from the cache or downloaded; stops when the checksum is wrong."""
    cache = download_file(downloads, url)
    if cache.is_file() and hashlib.sha256(cache.read_bytes()).hexdigest() == sha256:
        return cache.read_bytes()
    print(f"Downloading {url}")
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            data = r.read()
    except urllib.error.URLError as e:
        if sys.platform == "darwin" and "CERTIFICATE_VERIFY_FAILED" in str(e):  # python.org's brings no certificates
            sys.exit(
                "This Python can't check https certificates. Run 'Install Certificates.command' in "
                "its Applications folder (python.org's Python), or use Homebrew's python3."
            )
        raise
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"{cache.name}: wrong checksum")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


# ---------------- the folder's parts ----------------


def python_of(folder: Path) -> Path:
    """The app's own Python."""
    return folder / "python" / ("python.exe" if sys.platform == "win32" else "bin/python3")


def tool(folder: Path, name: str) -> Path:
    return folder / "tools" / (name + EXE)


def clean_env(**extra: str) -> dict[str, str]:
    """No PYTHONPATH or user site from this computer: only the app's own Python and packages count."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", **extra)
    return env


def add_python(folder: Path, archive: bytes) -> None:
    """Unpack python-build-standalone's archive."""
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(folder, filter="data")  # the archive's top folder is python/ (relative symlinks are kept)
    python = python_of(folder)
    if not python.is_file():
        sys.exit(f"The Python archive has no {python.relative_to(folder).as_posix()}")


def add_tool(folder: Path, what: str, archive: bytes, want: Mapping[str, str]) -> None:
    """Take files out of a tool's .tar archive into tools/: {name in the archive: name there}, the program first."""
    tools = folder / "tools"
    tools.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for m in tar.getmembers():  # by file name, wherever the archive keeps it
            name = m.name.rsplit("/", 1)[-1]
            if m.isfile() and name in want and (f := tar.extractfile(m)) is not None:
                (tools / want[name]).write_bytes(f.read())
    program = next(iter(want))
    if not (tools / want[program]).is_file():
        sys.exit(f"{what} has no {program}")
    (tools / want[program]).chmod(0o755)


def check_7zip(program: Path) -> None:
    info = subprocess.run([str(program), "i"], capture_output=True, text=True, check=True).stdout
    if "Rar5" not in info:
        sys.exit("This 7-Zip can't read RAR files")


def add_packages(folder: Path) -> None:
    """The pip packages from requirements.txt, into the app's own Python."""
    subprocess.run(
        [
            str(tool(folder, "uv")),
            "pip",
            "install",
            "--no-cache",
            "--python",
            str(python_of(folder)),
            "--break-system-packages",
            "-r",
            str(ROOT / "requirements.txt"),
        ],
        check=True,
        env=clean_env(),
    )


def add_code(folder: Path, install_files: Iterable[str]) -> None:
    """MangaVibe itself (app/, examples/), and the launcher with its window module from desktop/."""
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in ("app", "examples"):
        shutil.copytree(ROOT / name, folder / name, ignore=skip)
    for name in install_files:
        shutil.copy2(ROOT / "desktop" / name, folder / name)


def add_base(folder: Path, base_files: Mapping[str, str]) -> None:
    """base/: what this app was built with. app/updater.py compares a new version's files with these copies
    (INSTALLER_FILES): a changed one needs a new installer, new pip packages don't. An empty copy for a file this
    checkout doesn't have, which is what the updater compares a version without it with."""
    base = folder / "base"
    base.mkdir()
    shutil.copy2(ROOT / "requirements.txt", base / "requirements.txt")
    for path, name in base_files.items():
        source = ROOT / path
        (base / name).write_bytes(source.read_bytes() if source.is_file() else b"")
    if _git("status", "--porcelain"):
        print("Note: the checkout has uncommitted changes; base/sha is still the last commit.")
    (base / "sha").write_text(_git("rev-parse", "HEAD") + "\n", encoding="utf-8")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def app_version() -> str:
    """The newest tag without its v, plus how far past it (git describe)."""
    return (_git("describe", "--tags", "--always") or "0.0.0-dev").removeprefix("v")


# ---------------- the finished folder ----------------


def check_import(folder: Path, code: str = "import app.main") -> None:
    """The app's Python imports MangaVibe with nothing from this computer."""
    system = [] if sys.platform == "win32" else ["/usr/bin", "/bin"]
    path = os.pathsep.join([str(folder / "tools"), *system])
    with tempfile.TemporaryDirectory() as data:
        out = subprocess.run(
            [str(python_of(folder)), "-s", "-c", code],
            cwd=folder,
            capture_output=True,
            text=True,
            env=clean_env(PATH=path, DATA_DIR=data, START_WORKERS="0"),
        )
    if out.returncode != 0:
        sys.exit(f"The built app can't import MangaVibe:\n{out.stderr}")


def check_program(program: Path) -> None:
    """What starts the app runs the launcher on its Python (--help: it stops before starting anything)."""
    out = subprocess.run([str(program), "--help"], capture_output=True, text=True, env=clean_env())
    if out.returncode != 0 or "--headless" not in out.stdout:
        sys.exit(f"{program.name} doesn't run the launcher:\n{out.stdout}{out.stderr}")


def size_mb(folder: Path) -> str:
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
    return f"{size / 1e6:.0f} MB"


def write_sha256(path: Path) -> None:
    """<file>.sha256 next to a release file, as sha256sum writes it."""
    with open(path, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    (path.parent / (path.name + ".sha256")).write_text(f"{digest}  {path.name}\n", encoding="utf-8")
