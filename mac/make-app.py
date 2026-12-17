"""Build MangaVibe.app from this checkout (issue #375), on a Mac:

    python3 mac/make-app.py                          -> mac/build/MangaVibe.app
    python3 mac/make-app.py --dest ~/Applications/MangaVibe.app
    python3 mac/make-app.py --dmg                    -> also mac/build/MangaVibe-<version>-mac-arm64.dmg

Then open it (Finder, or `open mac/build/MangaVibe.app`), or run
mac/build/MangaVibe.app/Contents/MacOS/MangaVibe to see the log in the terminal (--headless: only
the server). mac/try-app.py goes through starting, updating and going back with it.

The app is for this Mac's processor (Apple Silicon or Intel); --arch builds the other one on a Mac
that can run it (Rosetta). Downloads (cached in mac/build/downloads, each checked against the sha256
pinned below): a standalone Python from python-build-standalone, 7-Zip (7zz, the official macOS
build, reads RAR) and uv. The pip packages from requirements.txt go into that Python with uv, as in
the Dockerfile. To update one: change the version and its sha256 (GitHub shows the digest of every
release file).

Inside MangaVibe.app/Contents (the layout desktop/launcher.py describes, in Resources/):
  Info.plist
  MacOS/MangaVibe        a small program (mac/stub.c) that runs Resources/launcher.py on the app's
                         Python in its own process (so macOS sees MangaVibe.app, not a python3)
  Resources/launcher.py, mac.py      from desktop/
  Resources/MangaVibe.icns
  Resources/python/, tools/7zz, tools/uv, app/, examples/, base/

Code updates never go into the app: they are in DATA_DIR/code (~/Library/Application Support/
MangaVibe), so its signature stays valid. It is ad-hoc signed (`codesign -s -`): Apple Silicon
doesn't run unsigned code, and without a Developer ID Gatekeeper asks once (Open Anyway).
Building needs clang (Apple's command line tools: xcode-select --install) for the app's program.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "mac" / "build"

_PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
PYTHON = {
    "arm64": (
        _PBS + "cpython-3.12.16+20261110-aarch64-apple-darwin-install_only_stripped.tar.gz",
        "2f11b8aa3726bdbd87dd9eb76568412faddf4f47e26913fa45d6a2e424972acd",
    ),
    "x86_64": (
        _PBS + "cpython-3.12.16+20261110-x86_64-apple-darwin-install_only_stripped.tar.gz",
        "b78a4c479f1964ec484880bee567568266f68da102269fb93a05fe8716b45f91",
    ),
}
SEVENZIP = {  # 7-Zip's "mac" build is arm64 only; Intel has its own
    "arm64": (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-mac.tar.xz",
        "b6f17920b4240940461dac8ef4009891881ac44d2a5ead625ede2ec8472185dd",
    ),
    "x86_64": (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-mac-x64.tar.xz",
        "3af68b124052da7fc2a246c96b0bea6a68bfee389baa788f4cead1a133445586",
    ),
}
UV = {
    "arm64": (
        "https://github.com/astral-sh/uv/releases/download/0.13.5/uv-aarch64-apple-darwin.tar.gz",
        "743f85035a1996ecb350659e01cd9faea9709829be09b1b4b03c73eaf3c9cd73",
    ),
    "x86_64": (
        "https://github.com/astral-sh/uv/releases/download/0.13.5/uv-x86_64-apple-darwin.tar.gz",
        "b0f52b0e3945b4107d89024ea38e625683011fbfc05a0d98f9fa2d6dcee28c66",
    ),
}

BUNDLE_ID = "io.github.ivokolarov0.mangavibe"
MIN_MACOS = "11.0"  # what python-build-standalone's arm64 build needs (Big Sur)
INSTALL_FILES = ("launcher.py", "mac.py")  # from desktop/ into Resources
STUB = ROOT / "mac" / "stub.c"  # Contents/MacOS/MangaVibe, compiled with clang (see the file)

# the .dmg (--dmg): built with dmgbuild, which lays out the Finder window without Finder
DMG_REQUIREMENTS = ROOT / "mac" / "dmg-requirements.txt"  # dmgbuild and its two parts, with their sha256
DMG_NAMES = {"arm64": "arm64", "x86_64": "intel"}  # MangaVibe-<version>-mac-<this>.dmg
# the window and where its icons go: as mac/dmg-background.py draws the background (centers, points)
DMG_WINDOW = (640, 400)
DMG_ICONS = {"MangaVibe.app": (170, 190), "Applications": (470, 190)}
DMG_ICON_SIZE = 128


def fetch(url: str, sha256: str) -> bytes:
    """The file's bytes, from the cache or downloaded; stops when the checksum is wrong."""
    cache = BUILD / "downloads" / url.rsplit("/", 1)[1]
    if cache.is_file() and hashlib.sha256(cache.read_bytes()).hexdigest() == sha256:
        return cache.read_bytes()
    print(f"Downloading {url}")
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            data = r.read()
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):  # python.org's Python brings no certificates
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


def clear(app: Path) -> None:
    """Remove an earlier build of the app. Anything that doesn't look like MangaVibe.app is refused;
    a build that stopped half way (no Resources/base/sha yet) is an app too, so it can simply be run
    again."""
    if not app.exists():
        return
    contents = app / "Contents"
    if app.suffix != ".app" or not ((contents / "Info.plist").is_file() or (contents / "Resources").is_dir()):
        sys.exit(f"{app} isn't a MangaVibe.app. Choose another --dest.")
    if (contents / "Info.plist").is_file():
        try:
            if plistlib.loads((contents / "Info.plist").read_bytes()).get("CFBundleIdentifier") != BUNDLE_ID:
                sys.exit(f"{app} is another app. Choose another --dest.")
        except Exception:  # noqa: BLE001 - plistlib fails in several ways on a broken file
            sys.exit(f"{app} has an unreadable Info.plist. Choose another --dest.")
    shutil.rmtree(app)


def info_plist(version: str) -> dict:
    """Contents/Info.plist. The version is the release's (3.20.0) or git describe's (3.19.0-4-gabc1234),
    of which macOS wants only the numbers for CFBundleVersion (0.0.0 for a checkout without tags)."""
    numbers = version.split("-", 1)[0]
    if not re.fullmatch(r"\d+(\.\d+){0,2}", numbers):
        numbers = "0.0.0"
    return {
        "CFBundleName": "MangaVibe",
        "CFBundleDisplayName": "MangaVibe",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "MangaVibe",
        "CFBundleIconFile": "MangaVibe",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": numbers,
        "CFBundleVersion": numbers,
        "CFBundleGetInfoString": f"MangaVibe {version}",
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": MIN_MACOS,
        "LSApplicationCategoryType": "public.app-category.books",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "MangaVibe, MIT License",
    }


def arch_name(machine: str | None = None) -> str:
    """arm64 (Apple Silicon) or x86_64 (Intel): this Mac's processor. An Intel Python under Rosetta
    says x86_64 (platform.machine()), so the hardware is asked too (hw.optional.arm64)."""
    if machine is None:
        try:
            out = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True)
            if out.stdout.strip() == "1":
                return "arm64"
        except OSError:
            pass
        machine = platform.machine()
    return "arm64" if machine.lower() in ("arm64", "aarch64") else "x86_64"


def add_python(res: Path, arch: str) -> None:
    with tarfile.open(fileobj=io.BytesIO(fetch(*PYTHON[arch]))) as tar:
        tar.extractall(res, filter="data")  # the archive's top folder is python/ (relative symlinks are kept)
    if not (res / "python" / "bin" / "python3").is_file():
        sys.exit("The Python archive has no python/bin/python3")


def add_tools(res: Path, arch: str) -> None:
    tools = res / "tools"
    tools.mkdir()
    for (url, sha256), want in (
        (UV[arch], {"uv": "uv"}),
        (SEVENZIP[arch], {"7zz": "7zz", "License.txt": "7-Zip-License.txt"}),
    ):
        with tarfile.open(fileobj=io.BytesIO(fetch(url, sha256))) as tar:
            for m in tar.getmembers():  # by file name, wherever the archive keeps it
                name = m.name.rsplit("/", 1)[-1]
                if m.isfile() and name in want and (f := tar.extractfile(m)) is not None:
                    (tools / want[name]).write_bytes(f.read())
        if not (tools / next(iter(want.values()))).is_file():
            sys.exit(f"{url.rsplit('/', 1)[1]} has no {next(iter(want))}")
    for name in ("uv", "7zz"):
        (tools / name).chmod(0o755)
    info = subprocess.run([str(tools / "7zz"), "i"], capture_output=True, text=True, check=True).stdout
    if "Rar5" not in info:
        sys.exit("This 7-Zip can't read RAR files")


def add_packages(res: Path) -> None:
    subprocess.run(
        [
            str(res / "tools" / "uv"),
            "pip",
            "install",
            "--no-cache",
            "--python",
            str(res / "python" / "bin" / "python3"),
            "--break-system-packages",
            "-r",
            str(ROOT / "requirements.txt"),
        ],
        check=True,
    )


def add_code(res: Path, contents: Path, version: str) -> None:
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "app", res / "app", ignore=skip)
    shutil.copytree(ROOT / "examples", res / "examples", ignore=skip)
    for name in INSTALL_FILES:
        shutil.copy2(ROOT / "desktop" / name, res / name)
    # the Dock and Finder icon, made with the app's own Pillow (it writes .icns on any system)
    subprocess.run(
        [
            str(res / "python" / "bin" / "python3"),
            "-s",
            "-c",
            "import sys; from PIL import Image; Image.open(sys.argv[1]).save(sys.argv[2])",
            str(ROOT / "app" / "web" / "static" / "icons" / "icon-512.png"),
            str(res / "MangaVibe.icns"),
        ],
        check=True,
        env=_clean_env(),
    )
    base = res / "base"
    base.mkdir()
    shutil.copy2(ROOT / "requirements.txt", base / "requirements.txt")
    # app/updater.py compares a new version's desktop/launcher.py, desktop/mac.py and mac/make-app.py
    # with these copies (INSTALLER_FILES["mac"]): a changed one needs a new app, new pip packages don't
    for name in INSTALL_FILES:
        shutil.copy2(ROOT / "desktop" / name, base / name)
    shutil.copy2(ROOT / "mac" / "make-app.py", base / "make-app.py")
    shutil.copy2(STUB, base / "stub.c")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if dirty:
        print("Note: the checkout has uncommitted changes; base/sha is still the last commit.")
    (base / "sha").write_text(sha + "\n", encoding="utf-8")
    (contents / "Info.plist").write_bytes(plistlib.dumps(info_plist(version)))
    (contents / "PkgInfo").write_text("APPL????", encoding="ascii")


def stub_command(out: Path, arch: str) -> list[str]:
    """clang's arguments for Contents/MacOS/MangaVibe."""
    return [
        "clang",
        "-O2",
        "-Wall",
        "-Werror",
        "-arch",
        arch,
        f"-mmacosx-version-min={MIN_MACOS}",
        "-o",
        str(out),
        str(STUB),
    ]


def add_program(res: Path, contents: Path, arch: str) -> None:
    """Contents/MacOS/MangaVibe: the small program that runs the launcher on the app's Python in its
    own process (mac/stub.c), so macOS sees MangaVibe.app, its name and its menu bar icon."""
    if not (res / "python" / "lib" / "libpython3.12.dylib").is_file():
        sys.exit("The Python archive has no lib/libpython3.12.dylib for the app's program to load")
    (contents / "MacOS").mkdir()
    program = contents / "MacOS" / "MangaVibe"
    try:
        subprocess.run(stub_command(program, arch), check=True)
    except FileNotFoundError:
        sys.exit("clang isn't there. Install Apple's command line tools: xcode-select --install")
    program.chmod(0o755)


def is_macho(path: Path) -> bool:
    """True for a Mach-O program or library (thin or universal), which codesign must sign itself."""
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError:
        return False
    return magic in (
        b"\xcf\xfa\xed\xfe",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xfe\xed\xfa\xce",
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
    )


def sign(app: Path) -> None:
    """Ad-hoc sign every program and library inside first, then the app (inside out, as Apple
    asks: --deep doesn't look into Resources), and check the result."""
    files = [p for p in app.rglob("*") if p.is_file() and not p.is_symlink() and is_macho(p)]
    print(f"Signing {len(files)} programs and libraries")
    for i in range(0, len(files), 200):
        subprocess.run(
            ["codesign", "--force", "--sign", "-", *map(str, files[i : i + 200])], check=True, stdout=subprocess.DEVNULL
        )
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)


def dmg_settings(app: Path) -> dict:
    """dmgbuild's settings: the app, an Applications shortcut to drag it onto, the background."""
    return {
        "format": "ULMO",  # lzma: the smallest (macOS 10.15+; the app needs 11)
        "filesystem": "HFS+",
        "files": [str(app)],
        "symlinks": {"Applications": "/Applications"},
        "icon": str(app / "Contents" / "Resources" / "MangaVibe.icns"),  # the mounted disk's icon
        "background": str(ROOT / "mac" / "dmg-background.png"),  # dmgbuild adds the @2x one
        "window_rect": ((200, 140), DMG_WINDOW),
        "icon_locations": DMG_ICONS,
        "icon_size": DMG_ICON_SIZE,
        "text_size": 13,
        "default_view": "icon-view",
        "show_status_bar": False,
        "show_tab_view": False,
        "show_toolbar": False,
        "show_pathbar": False,
        "show_sidebar": False,
        "show_icon_preview": False,
    }


def dmg_name(version: str, arch: str) -> str:
    return f"MangaVibe-{version}-mac-{DMG_NAMES[arch]}.dmg"


def make_dmg(app: Path, res: Path, version: str, arch: str) -> Path:
    """mac/build/MangaVibe-<version>-mac-<arm64|intel>.dmg. dmgbuild is installed for this build
    only (into a temporary folder, with the app's uv), not into this Mac's Python."""
    if app.name != "MangaVibe.app":  # the .dmg's layout (DMG_ICONS) and its shortcut name the app so
        sys.exit(f"--dmg needs the app to be called MangaVibe.app, not {app.name}")
    BUILD.mkdir(parents=True, exist_ok=True)
    dmg = BUILD / dmg_name(version, arch)
    dmg.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                str(res / "tools" / "uv"),
                "pip",
                "install",
                "--quiet",
                "--python",
                sys.executable,
                "--target",
                tmp,
                "--require-hashes",
                "--no-deps",
                "-r",
                str(DMG_REQUIREMENTS),
            ],
            check=True,
        )
        script = (
            "import json, sys, dmgbuild\n"
            "dmgbuild.build_dmg(sys.argv[1], 'MangaVibe', settings=json.loads(sys.argv[2]))\n"
        )
        subprocess.run(
            [sys.executable, "-c", script, str(dmg), json.dumps(dmg_settings(app))],
            check=True,
            env={**_clean_env(), "PYTHONPATH": tmp},
        )
    subprocess.run(["hdiutil", "verify", str(dmg)], check=True, stdout=subprocess.DEVNULL)
    sha = hashlib.sha256(dmg.read_bytes()).hexdigest()
    (dmg.parent / (dmg.name + ".sha256")).write_text(f"{sha}  {dmg.name}\n", encoding="utf-8")
    return dmg


def _clean_env(**extra: str) -> dict[str, str]:
    """No PYTHONPATH or user site from this Mac: only the app's own Python and packages count."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", **extra)
    return env


def main() -> None:
    if sys.platform != "darwin":
        sys.exit("This builds the Mac app; run it on a Mac.")
    sys.stdout.reconfigure(line_buffering=True)  # in order with uv's output
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dest", type=Path, default=BUILD / "MangaVibe.app", help="the app to build")
    ap.add_argument(
        "--arch",
        choices=("arm64", "x86_64"),
        default=arch_name(),
        help="Apple Silicon (arm64) or Intel (x86_64); default: this Mac's",
    )
    ap.add_argument("--version", help="the app's version (default: from git describe, e.g. 3.19.0-4-gabc1234)")
    ap.add_argument(
        "--dmg",
        action="store_true",
        help="then make mac/build/MangaVibe-<version>-mac-<arm64|intel>.dmg (and its .sha256)",
    )
    args = ap.parse_args()
    if args.dmg and args.dest.name != "MangaVibe.app":
        sys.exit(f"--dmg needs the app to be called MangaVibe.app, not {args.dest.name}")
    app = args.dest.resolve()
    version = args.version or app_version()
    clear(app)
    contents = app / "Contents"
    res = contents / "Resources"
    res.mkdir(parents=True)
    add_python(res, args.arch)
    add_tools(res, args.arch)
    add_packages(res)
    add_code(res, contents, version)
    add_program(res, contents, args.arch)
    with tempfile.TemporaryDirectory() as data:  # the app's own Python, nothing from this Mac
        check = subprocess.run(
            [str(res / "python" / "bin" / "python3"), "-s", "-c", "import app.main"],
            cwd=res,
            capture_output=True,
            text=True,
            env=_clean_env(PATH=f"{res / 'tools'}:/usr/bin:/bin", DATA_DIR=data, START_WORKERS="0"),
        )
    if check.returncode != 0:
        sys.exit(f"The built app can't import MangaVibe:\n{check.stderr}")
    # the program runs the launcher on the app's Python (--help: it stops before starting anything)
    check = subprocess.run(
        [str(contents / "MacOS" / "MangaVibe"), "--help"], capture_output=True, text=True, env=_clean_env()
    )
    if check.returncode != 0 or "--headless" not in check.stdout:
        sys.exit(f"The app's program doesn't run the launcher:\n{check.stdout}{check.stderr}")
    sign(app)
    size = sum(p.stat().st_size for p in app.rglob("*") if p.is_file() and not p.is_symlink())
    print(
        f'\nDone: {app} ({args.arch}, {version}, {size / 1e6:.0f} MB)\nOpen it with:\n  open "{app}"\n'
        f'or see its log in the terminal:\n  "{contents / "MacOS" / "MangaVibe"}"'
    )
    if args.dmg:
        dmg = make_dmg(app, res, version, args.arch)
        print(f"\nDisk image: {dmg} ({dmg.stat().st_size / 1e6:.0f} MB)")


def app_version() -> str:
    """The version for Info.plist: the newest tag without its v, plus how far past it."""
    out = subprocess.run(["git", "describe", "--tags", "--always"], cwd=ROOT, capture_output=True, text=True)
    v = out.stdout.strip() or "0.0.0-dev"
    return v[1:] if v.startswith("v") else v


if __name__ == "__main__":
    main()
