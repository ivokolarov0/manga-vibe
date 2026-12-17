"""Build the Windows install folder from this checkout (issue #365), the way the installer will lay
it out, so MangaVibe can be tried on Windows before there is a setup.exe:

    python windows\\make-folder.py                      -> windows\\build\\MangaVibe
    python windows\\make-folder.py --dest "%LOCALAPPDATA%\\Programs\\MangaVibe"

Then start it with  <folder>\\python\\pythonw.exe <folder>\\launcher.py  (python.exe shows the log).

    python windows\\make-folder.py --installer           -> also windows\\build\\MangaVibe-<version>-setup.exe

The installer (windows\\mangavibe.iss) needs Inno Setup 6.

Downloads (cached in windows\\build\\downloads, each checked against the sha256 pinned below):
a standalone Python from python-build-standalone, 7-Zip (7z.exe + 7z.dll: the full build reads RAR)
and uv. The pip packages from requirements.txt go into that Python with uv, as in the Dockerfile.
To update one: change the version and its sha256 (GitHub shows the digest of every release file).
"""

import argparse
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "windows" / "build"

PYTHON = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
    "cpython-3.12.16+20261110-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
    "355ee61b8207b91574491b1c6dc9b0ebb4408fc56bfafe498f3ef439314b52dc",
)
SEVENZIP = (
    "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-x64.exe",
    "9b697f65ecc2d9b0152f5ee96d72dde522a7827690349d9307935dacf40f42ec",
)
SEVENZIP_R = (
    "https://github.com/ip7z/7zip/releases/download/26.06/7zr.exe",  # unpacks the one above
    "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc",
)
UV = (
    "https://github.com/astral-sh/uv/releases/download/0.13.5/uv-x86_64-pc-windows-msvc.zip",
    "a38b8d1902b7cfbc76b423ba1bb456f623f42064cdc72628b6075b89afd1019a",
)

# what the folder holds; only these are removed when it is built again
INSTALL_FILES = ("launcher.py", "windows.py")  # from desktop/ into the folder
OLD_FILES = ("desktop.py",)  # what 3.19.0 installs had instead of windows.py
PARTS = ("python", "tools", "app", "examples", "base", *INSTALL_FILES, *OLD_FILES, "mangavibe.ico")


def fetch(url: str, sha256: str) -> bytes:
    """The file's bytes, from the cache or downloaded; stops when the checksum is wrong."""
    cache = BUILD / "downloads" / url.rsplit("/", 1)[1]
    if cache.is_file() and hashlib.sha256(cache.read_bytes()).hexdigest() == sha256:
        return cache.read_bytes()
    print(f"Downloading {url}")
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"{cache.name}: wrong checksum")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


def clear(dest: Path) -> None:
    """Remove an earlier build's parts. Anything else in the folder stays; a folder that doesn't
    look like an install is refused. A build that stopped half way (only some of PARTS, no base\\sha
    yet) is an install too, so it can simply be run again."""
    if not dest.exists():
        return
    known = set(PARTS) | {"__pycache__"}
    others = [p.name for p in dest.iterdir() if p.name not in known]
    if others and not (dest / "base" / "sha").is_file():
        sys.exit(f"{dest} is not empty and isn't a MangaVibe install folder. Choose another --dest.")
    if others:
        print(f"Keeping what else is in {dest}: {', '.join(sorted(others))}")
    for name in (*PARTS, "__pycache__"):  # __pycache__: from trying launcher.py/windows.py there
        p = dest / name
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()


def add_python(dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(fetch(*PYTHON))) as tar:
        tar.extractall(dest, filter="data")  # the archive's top folder is python/
    if not (dest / "python" / "python.exe").is_file():
        sys.exit("The Python archive has no python/python.exe")


def add_tools(dest: Path) -> None:
    tools = dest / "tools"
    tools.mkdir()
    with zipfile.ZipFile(io.BytesIO(fetch(*UV))) as z:
        (tools / "uv.exe").write_bytes(z.read("uv.exe"))
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        (tmp / "7zr.exe").write_bytes(fetch(*SEVENZIP_R))
        (tmp / "7z-setup.exe").write_bytes(fetch(*SEVENZIP))
        subprocess.run(
            [
                str(tmp / "7zr.exe"),
                "x",
                "-y",
                f"-o{tmp / 'out'}",
                str(tmp / "7z-setup.exe"),
                "7z.exe",
                "7z.dll",
                "License.txt",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        for name in ("7z.exe", "7z.dll"):
            shutil.copy2(tmp / "out" / name, tools / name)
        shutil.copy2(tmp / "out" / "License.txt", tools / "7-Zip-License.txt")
    info = subprocess.run([str(tools / "7z.exe"), "i"], capture_output=True, text=True, check=True).stdout
    if "Rar5" not in info:
        sys.exit("This 7-Zip can't read RAR files")


def add_packages(dest: Path) -> None:
    subprocess.run(
        [
            str(dest / "tools" / "uv.exe"),
            "pip",
            "install",
            "--no-cache",
            "--python",
            str(dest / "python" / "python.exe"),
            "--break-system-packages",
            "-r",
            str(ROOT / "requirements.txt"),
        ],
        check=True,
    )


def add_code(dest: Path) -> None:
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "app", dest / "app", ignore=skip)
    shutil.copytree(ROOT / "examples", dest / "examples", ignore=skip)
    for name in INSTALL_FILES:
        shutil.copy2(ROOT / "desktop" / name, dest / name)
    # the window, taskbar and tray icon, made with the folder's own Pillow
    subprocess.run(
        [
            str(dest / "python" / "python.exe"),
            "-s",
            str(dest / "windows.py"),
            "--ico",
            str(ROOT / "app" / "web" / "static" / "icons" / "icon-512.png"),
            str(dest / "mangavibe.ico"),
        ],
        check=True,
    )
    base = dest / "base"
    base.mkdir()
    shutil.copy2(ROOT / "requirements.txt", base / "requirements.txt")
    # app/updater.py compares a new version's desktop/launcher.py, desktop/windows.py and
    # windows/make-folder.py with these copies (INSTALLER_FILES): a changed one needs a new
    # installer, new pip packages don't
    for name in INSTALL_FILES:
        shutil.copy2(ROOT / "desktop" / name, base / name)
    shutil.copy2(ROOT / "windows" / "make-folder.py", base / "make-folder.py")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if dirty:
        print("Note: the checkout has uncommitted changes; base\\sha is still the last commit.")
    (base / "sha").write_text(sha + "\n", encoding="utf-8")


def main() -> None:
    if sys.platform != "win32":
        sys.exit("This builds the Windows folder; run it on Windows.")
    sys.stdout.reconfigure(line_buffering=True)  # in order with uv's output
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dest", type=Path, default=BUILD / "MangaVibe", help="the install folder to build")
    ap.add_argument(
        "--installer",
        action="store_true",
        help="then make windows\\build\\MangaVibe-<version>-setup.exe with Inno Setup 6",
    )
    ap.add_argument("--version", help="the installer's version (default: from git describe, e.g. 3.18.0-4-gabc1234)")
    args = ap.parse_args()
    dest = args.dest.resolve()
    iscc = find_iscc() if args.installer else None
    if args.installer and iscc is None:
        sys.exit("Inno Setup 6 isn't installed (ISCC.exe). Get it from https://jrsoftware.org/isdl.php")
    clear(dest)
    dest.mkdir(parents=True, exist_ok=True)
    add_python(dest)
    add_tools(dest)
    add_packages(dest)
    add_code(dest)
    with tempfile.TemporaryDirectory() as data:  # the folder's own Python, no PYTHONPATH from this PC
        check = subprocess.run(
            [str(dest / "python" / "python.exe"), "-s", "-c", "import app.main"],
            cwd=dest,
            capture_output=True,
            text=True,
            env={
                "PATH": str(dest / "tools"),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
                "DATA_DIR": data,
                "START_WORKERS": "0",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
    if check.returncode != 0:
        sys.exit(f"The built folder can't import the app:\n{check.stderr}")
    print(f'\nDone: {dest}\nStart it with:\n  "{dest / "python" / "pythonw.exe"}" "{dest / "launcher.py"}"')
    if iscc is not None:
        version = args.version or app_version()
        subprocess.run(
            [
                str(iscc),
                "/Q",
                f"/DAppVersion={version}",
                f"/DSourceDir={dest}",
                f"/O{BUILD}",
                str(ROOT / "windows" / "mangavibe.iss"),
            ],
            check=True,
        )
        setup = BUILD / f"MangaVibe-{version}-setup.exe"
        print(f"\nInstaller: {setup} ({setup.stat().st_size / 1e6:.0f} MB)")


def find_iscc() -> Path | None:
    """ISCC.exe of Inno Setup 6: on PATH, or where its installer puts it (for this user or for all)."""
    found = shutil.which("iscc")
    places = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
    ]
    return Path(found) if found else next((p for p in places if p.is_file()), None)


def app_version() -> str:
    """The version for the installer's name: the newest tag without its v, plus how far past it."""
    out = subprocess.run(["git", "describe", "--tags", "--always"], cwd=ROOT, capture_output=True, text=True)
    v = out.stdout.strip() or "0.0.0-dev"
    return v[1:] if v.startswith("v") else v


if __name__ == "__main__":
    main()
