"""Build the Linux app's folder from this checkout (issue #376), on Linux:

    python3 linux/make-app.py                        -> linux/build/MangaVibe
    python3 linux/make-app.py --dest ~/.local/opt/MangaVibe
    python3 linux/make-app.py --appimage --tarball   -> also linux/build/MangaVibe-<version>-<arch>.AppImage
                                                        and MangaVibe-<version>-linux-<arch>.tar.gz

Then run linux/build/MangaVibe/mangavibe (the log shows in the terminal; --headless: only the
server, --browser: the browser instead of the window). linux/try-app.py goes through starting,
updating and going back with it, the window and the tray icon (--appimage/--tarball: from those).

The folder is for this computer's processor: x86_64 (PCs) or aarch64 (Raspberry Pi 4/5, ARM
servers). Downloads (cached in linux/build/downloads, each checked against the sha256 pinned below):
a standalone Python from python-build-standalone, 7-Zip (7zzs, the official static Linux build that
the Docker image uses too, reads RAR) and uv. The pip packages from requirements.txt go into that
Python with uv, as in the Dockerfile. To update one: change the version and its sha256 (GitHub shows
the digest of every release file).

Nothing in it comes from the distribution but the C library (glibc 2.17 or newer: every desktop
distribution of the last ten years; not musl, so not Alpine): python-build-standalone and the
manylinux wheels pip picks are built for exactly that. Run the build on the oldest system it is meant
for, or on Ubuntu as CI does: uv picks wheels this system can run.

The folder (the layout desktop/launcher.py describes):
  mangavibe              linux/mangavibe.sh: runs launcher.py on python/bin/python3
  launcher.py, shared.py, linux.py      from desktop/
  mangavibe.png          the icon
  install.sh             linux/install.sh: the tarball's installer (~/.local/opt, the menu)
  AppRun, .DirIcon, mangavibe.desktop   what makes it an AppImage's folder too
  python/, tools/7zz, tools/uv, app/, examples/, base/

Code updates never go into the folder: they are in DATA_DIR/code (~/.local/share/mangavibe), so the
folder can be read-only (the AppImage) or owned by someone else.
What the three desktop apps' builds have in common is in desktop/building.py.
"""

import argparse
import io
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "desktop"))
import building  # noqa: E402 - from desktop/, put on the path above
from building import clean_env  # noqa: E402 - as above

type Run = Callable[..., subprocess.CompletedProcess[Any]]  # subprocess.run, or a test's stand-in

BUILD = ROOT / "linux" / "build"
DOWNLOADS = BUILD / "downloads"

_PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
PYTHON = {
    "x86_64": (
        _PBS + "cpython-3.12.16+20261110-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
        "6a9e62dad033790aef722dbd370e0ce76ce17b73627ba3ae679f537049350b39",
    ),
    "aarch64": (
        _PBS + "cpython-3.12.16+20261110-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz",
        "b6a41defec4975d94b4ff1950236e7383e5c02ba40ea48c9ec33c66087a35aab",
    ),
}
SEVENZIP = {  # the archive has 7zz (needs the system's C++ library) and 7zzs (static): 7zzs is used
    "x86_64": (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-linux-x64.tar.xz",
        "2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e",
    ),
    "aarch64": (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-linux-arm64.tar.xz",
        "edcc408aacce77da5223728f2eceb5e9f6dc713b8a9df934ad21e2a7f7560627",
    ),
}
UV = {
    "x86_64": (
        "https://github.com/astral-sh/uv/releases/download/0.13.5/uv-x86_64-unknown-linux-gnu.tar.gz",
        "f68d291c75783122dad58ab77def0e13f3233f358731db5d6d7e8715603b928f",
    ),
    "aarch64": (
        "https://github.com/astral-sh/uv/releases/download/0.13.5/uv-aarch64-unknown-linux-gnu.tar.gz",
        "4bb69cf95ed13f23713bb7bc09f241896ea0c75b7c557e615a20604b82f9c403",
    ),
}

# The window and tray icon (desktop/linux.py): pywebview and pystray, with what they need, installed
# without their dependencies (pywebview's [gtk] would bring pycairo, which neither uses). Not in
# requirements.txt: the Docker image is Linux too and has no window. Hash-pinned like the downloads.
WINDOW_PACKAGES = """\
pywebview==6.2.1 --hash=sha256:9d07275f53894ab4d5e2e0e996227193e7187dec276d9b624dccbce029216b46
proxy-tools==0.1.0 --hash=sha256:ccb3751f529c047e2d8a58440d86b205303cf0fe8146f784d1cbcd94f0a28010
bottle==0.13.5 --hash=sha256:34b4b21ca35a387d7870a5d05550620eb4eedc19210b8746040f809358f7ffa8
pystray==0.19.5 --hash=sha256:a0c2229d02cf87207297c22d86ffc57c86c227517b038c0d3c59df79295ac617
python-xlib==0.33 --hash=sha256:c3534038d42e0df2f1392a1b30a15a4ff5fdc2b86cfa94f072bf11b10a164398
six==1.17.0 --hash=sha256:4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274
"""
# PyGObject (GTK for Python) has no ready-made Linux packages: it is built here, against the system's
# GLib and GObject introspection (the ones pywebview's [gtk] names: 3.50.0, the last on
# girepository-1.0, which every distribution still has). It loads the system's GTK at run time and,
# built on Ubuntu 24.04 as CI does, needs GLib 2.64 and GObject introspection 1.72 there: Ubuntu
# 22.04, Debian 12, Fedora 36 and newer (tried: 22.04, Debian 12, Fedora 41). Older systems (Debian
# 11, RHEL 8) can't load it and get the browser.
PYGOBJECT = (
    "https://files.pythonhosted.org/packages/source/p/pygobject/pygobject-3.50.0.tar.gz",
    "4500ad3dbf331773d8dedf7212544c999a76fc96b63a91b3dcac1e5925a1d103",
)
# Built on a new system, GLib's headers would make PyGObject call functions only new GLibs have
# (g_assertion_message_cmpint: 2.78); this keeps it to what 2.64, PyGObject's own minimum, has
GLIB_TARGET = "-DGLIB_VERSION_MIN_REQUIRED=GLIB_VERSION_2_64 -DGLIB_VERSION_MAX_ALLOWED=GLIB_VERSION_2_64"
# for this build only
PYGOBJECT_BUILD = ("meson-python==0.22.1", "meson==1.12.1", "ninja==1.13.2", "patchelf==0.19.2.0")
# The libraries PyGObject may take from the system: GLib's own, which must be the ones the system's
# GTK uses. Anything else it links (libffi: .so.8 on new systems, .so.7 on Debian 11) is copied
# next to it, as manylinux wheels do.
GIREPOSITORY = "libgirepository-1.0.so.1"  # also kept as a fallback (bundle_libs)
SYSTEM_LIBS = (
    "libglib-2.0.so",
    "libgobject-2.0.so",
    "libgio-2.0.so",
    "libgmodule-2.0.so",
    "libgirepository-1.0.so",
    "libc.so",
    "libm.so",
    "libpthread.so",
    "libdl.so",
    "ld-linux",
)
BUILD_NEEDS = ("gobject-introspection-1.0", "libffi")  # pkg-config names: the -dev packages
BUILD_HELP = (
    "Building the window needs a C compiler and GObject introspection's development files:\n"
    "  Debian/Ubuntu: sudo apt install gcc pkg-config libgirepository1.0-dev\n"
    "  Fedora:        sudo dnf install gcc pkgconf gobject-introspection-devel\n"
    "  Arch:          sudo pacman -S gcc pkgconf gobject-introspection\n"
    "or build without the window and tray (MangaVibe then opens in the browser): --no-window"
)

INSTALL_FILES = ("launcher.py", "shared.py", "linux.py")  # from desktop/ into the folder
START = ROOT / "linux" / "mangavibe.sh"  # the folder's "mangavibe"
INSTALL_SH = ROOT / "linux" / "install.sh"  # the tarball's installer, in the folder

# The AppImage (--appimage): the folder, packed by appimagetool with the AppImage runtime (static:
# needs no libfuse2, only the system's fusermount). Both pinned; appimagetool would otherwise fetch
# the newest runtime.
APPIMAGETOOL = {
    "x86_64": (
        "https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage",
        "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0",
    ),
    "aarch64": (
        "https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-aarch64.AppImage",
        "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158",
    ),
}
APPIMAGE_RUNTIME = {
    "x86_64": (
        "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64",
        "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d",
    ),
    "aarch64": (
        "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-aarch64",
        "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444",
    ),
}
# the AppImage's own desktop entry (appimagetool wants one at the top; desktop integration tools
# read it); the menu entry MangaVibe writes itself is desktop/linux.py's menu_entry()
APPIMAGE_ENTRY = (
    "[Desktop Entry]\nType=Application\nName=MangaVibe\nGenericName=Manga reader\n"
    "Comment=Read your manga and comics library\nExec=mangavibe\nIcon=mangavibe\n"
    "Terminal=false\nCategories=Graphics;Viewer;\nKeywords=manga;comics;cbz;cbr;reader;library;\n"
    "StartupWMClass=mangavibe\n"
)
# app/updater.py INSTALLER_FILES["linux"]: a new version that changes one of these needs a new app
BASE_FILES = {
    **building.SHARED_FILES,
    "desktop/linux.py": "linux.py",
    "linux/make-app.py": "make-app.py",
    "linux/mangavibe.sh": "mangavibe.sh",
}
# what the folder holds; only these are removed when it is built again
PARTS = (
    "python",
    "tools",
    "app",
    "examples",
    "base",
    *INSTALL_FILES,
    "mangavibe",
    "mangavibe.png",
    "install.sh",
    "AppRun",
    "mangavibe.desktop",
    ".DirIcon",
)


def arch_name(machine: str | None = None) -> str | None:
    """x86_64 or aarch64: this computer's processor; None for one there is no build for."""
    machine = (machine or platform.machine()).lower()
    return {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine)


def clear(dest: Path) -> None:
    """Remove an earlier build's parts. Anything else in the folder stays; a folder that doesn't
    look like a MangaVibe folder is refused. A build that stopped half way (only some of PARTS, no
    base/sha yet) is one too, so it can simply be run again."""
    if not dest.exists():
        return
    if not dest.is_dir():
        sys.exit(f"{dest} is a file. Choose another --dest.")
    known = set(PARTS) | {"__pycache__"}
    names = [p.name for p in dest.iterdir()]
    others = [n for n in names if n not in known]
    # ours: a finished build (base/sha), or one that stopped after its first step (the Python)
    ours = (dest / "base" / "sha").is_file() or (dest / "python" / "bin" / "python3").exists()
    if (names and not ours) or (others and not (dest / "base" / "sha").is_file()):
        sys.exit(f"{dest} is not empty and isn't a MangaVibe folder. Choose another --dest.")
    if others:
        print(f"Keeping what else is in {dest}: {', '.join(sorted(others))}")
    for name in (*PARTS, "__pycache__"):
        p = dest / name
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()


def add_tools(dest: Path, arch: str) -> None:
    for (url, sha256), want in (
        (UV[arch], {"uv": "uv"}),
        (SEVENZIP[arch], {"7zzs": "7zz", "License.txt": "7-Zip-License.txt"}),
    ):
        building.add_tool(dest, url.rsplit("/", 1)[1], building.fetch(DOWNLOADS, url, sha256), want)
    building.check_7zip(building.tool(dest, "7zz"))


def can_build_window(which: Callable[[str], str | None] = shutil.which, run: Run = subprocess.run) -> str | None:
    """None when PyGObject can be built here, else what is missing."""
    if not which("cc") and not which("gcc"):
        return "a C compiler (gcc)"
    if not which("pkg-config"):
        return "pkg-config"
    missing = [
        name for name in BUILD_NEEDS if run(["pkg-config", "--exists", name], capture_output=True).returncode != 0
    ]
    return ", ".join(missing) + " (pkg-config)" if missing else None


def add_window_packages(dest: Path) -> None:
    """PyGObject, built for the folder's Python, and pywebview and pystray (desktop/linux.py)."""
    python = str(building.python_of(dest))
    uv = str(building.tool(dest, "uv"))
    sdist = building.download_file(DOWNLOADS, PYGOBJECT[0])
    building.fetch(DOWNLOADS, *PYGOBJECT)  # into the cache, checked
    with tempfile.TemporaryDirectory() as tmp:
        tools, wheels, reqs = Path(tmp) / "tools", Path(tmp) / "wheels", Path(tmp) / "window.txt"
        subprocess.run(
            [uv, "pip", "install", "--quiet", "--python", python, "--target", str(tools), *PYGOBJECT_BUILD],
            check=True,
            env=clean_env(),
        )
        # no build isolation: pycairo (a build requirement) would need cairo's development files,
        # and is switched off anyway
        subprocess.run(
            [
                python,
                "-s",
                "-m",
                "pip",
                "wheel",
                "--quiet",
                "--no-build-isolation",
                "--no-deps",
                "--config-settings=setup-args=-Dpycairo=disabled",
                "--config-settings=setup-args=-Dtests=false",
                "-w",
                str(wheels),
                str(sdist),
            ],
            check=True,
            env=clean_env(
                PYTHONPATH=str(tools), CFLAGS=GLIB_TARGET, PATH=f"{tools / 'bin'}:{os.environ.get('PATH', '')}"
            ),
        )
        reqs.write_text(WINDOW_PACKAGES, encoding="utf-8")
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--no-cache",
                "--python",
                python,
                "--break-system-packages",
                "--no-deps",
                "--require-hashes",
                "-r",
                str(reqs),
            ],
            check=True,
            env=clean_env(),
        )
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--no-cache",
                "--python",
                python,
                "--break-system-packages",
                "--no-deps",
                *map(str, wheels.glob("*.whl")),
            ],
            check=True,
            env=clean_env(),
        )
        bundle_libs(dest, tools / "bin" / "patchelf")


def linked_libs(ext: Path | str, needed: Collection[str], run: Run = subprocess.run) -> dict[str, str]:
    """{soname: path} of the libraries an extension links itself (`needed`, its NEEDED entries;
    ldd also lists theirs), without the system's own (SYSTEM_LIBS)."""
    out = run(["ldd", str(ext)], capture_output=True, text=True, check=True).stdout
    found: dict[str, str] = {}
    for line in out.splitlines():
        name, _, rest = line.strip().partition(" => ")
        if rest and name in needed and not any(name.startswith(s) for s in SYSTEM_LIBS):
            path = rest.split(" (")[0].strip()
            if path.startswith("/"):
                found[name] = path
    return found


def bundle_libs(dest: Path, patchelf: Path) -> None:
    """Copy what PyGObject links besides GLib (libffi) into its folder and make it look there first
    ($ORIGIN): the build system's libffi.so.8 isn't on every distribution. GObject introspection's
    own library goes to gi/fallback, used only where the system has none (desktop/linux.py
    load_girepository(): the newest systems moved to GLib's girepository-2.0)."""
    gi = next((dest / "python" / "lib").glob("python3*/site-packages/gi"))
    for ext in gi.glob("_gi*.so"):
        needed = subprocess.run(
            [str(patchelf), "--print-needed", str(ext)], capture_output=True, text=True, check=True
        ).stdout.split()
        libs = linked_libs(ext, needed)
        for name, path in libs.items():
            shutil.copy2(path, gi / name)
            (gi / name).chmod(0o755)
        subprocess.run([str(patchelf), "--set-rpath", "$ORIGIN", str(ext)], check=True)
        print(f"{ext.name}: bundled {', '.join(libs) or 'nothing'}")
        girepository = _ldd_path(ext, GIREPOSITORY)
        if girepository:
            fallback = gi / "fallback"
            fallback.mkdir(exist_ok=True)
            shutil.copy2(girepository, fallback / GIREPOSITORY)
            (fallback / GIREPOSITORY).chmod(0o755)
            # its libffi: the one bundled above
            subprocess.run([str(patchelf), "--set-rpath", "$ORIGIN/..", str(fallback / GIREPOSITORY)], check=True)
            print(f"{GIREPOSITORY}: bundled as a fallback")


def _ldd_path(ext: Path, soname: str) -> str | None:
    out = subprocess.run(["ldd", str(ext)], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        name, _, rest = line.strip().partition(" => ")
        if name == soname and rest.startswith("/"):
            return rest.split(" (")[0].strip()
    return None


def _lf(path: Path) -> bytes:
    """A file's text with Unix line ends (a checkout on Windows may have given it CRLF)."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def add_code(dest: Path) -> None:
    building.add_code(dest, INSTALL_FILES)
    for source, name in ((START, "mangavibe"), (INSTALL_SH, "install.sh")):
        (dest / name).write_bytes(_lf(source))  # a shell script with a \r in it doesn't run
        (dest / name).chmod(0o755)
    shutil.copy2(building.ICON, dest / "mangavibe.png")
    # what makes the folder an AppDir too: AppRun is what an AppImage runs, .DirIcon its icon
    (dest / "AppRun").symlink_to("mangavibe")
    (dest / ".DirIcon").symlink_to("mangavibe.png")
    (dest / "mangavibe.desktop").write_text(APPIMAGE_ENTRY, encoding="utf-8")
    building.add_base(dest, BASE_FILES)


def compile_bytecode(dest: Path) -> None:
    """Bytecode for everything in the folder, made now: an AppImage is read-only, so Python couldn't
    store it later and would compile everything again on every start. (A cache elsewhere, with
    PYTHONPYCACHEPREFIX, would fill up: each start mounts the AppImage at another /tmp/.mount_ path.)
    Downloaded versions get theirs in DATA_DIR/code, as in Docker."""
    python = str(building.python_of(dest))
    # a few packages ship files that aren't meant to compile (other Pythons' syntax): those are skipped
    subprocess.run(
        [
            python,
            "-s",
            "-m",
            "compileall",
            "-q",
            "-j",
            "0",
            str(dest / "python" / "lib"),
            str(dest / "app"),
            str(dest / "examples"),
        ],
        env=clean_env(),
        stdout=subprocess.DEVNULL,
    )
    subprocess.run([python, "-s", "-m", "compileall", "-q", "-l", str(dest)], check=True, env=clean_env())


def check(dest: Path, window: bool = True) -> None:
    """The folder's Python imports MangaVibe (and the window's packages) with nothing from this
    computer, and its start script runs the launcher (--help: it stops before starting anything)."""
    # pystray picks its backend when imported, which needs a display: only looked up here
    code = "import app.main" + (
        "; import gi, webview, linux, importlib.util as u; assert u.find_spec('pystray') and u.find_spec('Xlib')"
        if window
        else ""
    )
    building.check_import(dest, code)
    building.check_program(dest / "mangavibe")


def package_names(version: str, arch: str) -> tuple[str, str]:
    """The release files: MangaVibe-3.20.0-x86_64.AppImage and MangaVibe-3.20.0-linux-x86_64.tar.gz."""
    return f"MangaVibe-{version}-{arch}.AppImage", f"MangaVibe-{version}-linux-{arch}.tar.gz"


def make_appimage(dest: Path, arch: str, version: str) -> Path:
    """linux/build/MangaVibe-<version>-<arch>.AppImage (and its .sha256) from the folder."""
    tool = building.download_file(DOWNLOADS, APPIMAGETOOL[arch][0])
    runtime = building.download_file(DOWNLOADS, APPIMAGE_RUNTIME[arch][0])
    building.fetch(DOWNLOADS, *APPIMAGETOOL[arch])
    building.fetch(DOWNLOADS, *APPIMAGE_RUNTIME[arch])
    tool.chmod(0o755)
    out = BUILD / package_names(version, arch)[0]
    out.unlink(missing_ok=True)
    # appimagetool is an AppImage itself: unpacked to run, so building needs no FUSE
    subprocess.run(
        [str(tool), "--no-appstream", "--comp", "zstd", "--runtime-file", str(runtime), str(dest), str(out)],
        check=True,
        env=clean_env(ARCH=arch, APPIMAGE_EXTRACT_AND_RUN="1", NO_CLEANUP="1"),
    )
    out.chmod(0o755)
    building.write_sha256(out)
    return out


def make_tarball(dest: Path, arch: str, version: str) -> Path:
    """linux/build/MangaVibe-<version>-linux-<arch>.tar.gz (and its .sha256): the folder as
    MangaVibe/, with install.sh in it. Modes and links are kept."""
    out = BUILD / package_names(version, arch)[1]
    out.unlink(missing_ok=True)
    with tarfile.open(out, "w:gz", compresslevel=6) as tar:
        tar.add(dest, arcname="MangaVibe")
    building.write_sha256(out)
    return out


def main() -> tuple[Path, str, str]:
    if not sys.platform.startswith("linux"):
        sys.exit("This builds the Linux app; run it on Linux (WSL works too).")
    if isinstance(sys.stdout, io.TextIOWrapper):  # in order with uv's output
        sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--dest", type=Path, default=BUILD / "MangaVibe", help="the folder to build")
    ap.add_argument("--version", help="the app's version (default: from git describe, e.g. 3.19.0-4-gabc1234)")
    ap.add_argument(
        "--no-window",
        action="store_true",
        help="leave out the window and tray icon (no C compiler needed; MangaVibe opens in the browser)",
    )
    ap.add_argument(
        "--appimage",
        action="store_true",
        help="then make linux/build/MangaVibe-<version>-<arch>.AppImage (and its .sha256)",
    )
    ap.add_argument(
        "--tarball",
        action="store_true",
        help="then make linux/build/MangaVibe-<version>-linux-<arch>.tar.gz (and its .sha256)",
    )
    args = ap.parse_args()
    arch = arch_name()
    if arch is None:
        sys.exit(
            f"There is no MangaVibe app for {platform.machine()} processors, only x86_64 and aarch64. "
            "Docker runs on more."
        )
    missing = None if args.no_window else can_build_window()
    if missing:
        sys.exit(f"Missing: {missing}.\n{BUILD_HELP}")
    dest = args.dest.expanduser().resolve()
    version = args.version or building.app_version()
    clear(dest)
    dest.mkdir(parents=True, exist_ok=True)
    building.add_python(dest, building.fetch(DOWNLOADS, *PYTHON[arch]))
    add_tools(dest, arch)
    building.add_packages(dest)
    if not args.no_window:
        add_window_packages(dest)
    add_code(dest)
    check(dest, window=not args.no_window)
    compile_bytecode(dest)
    print(f"\nDone: {dest} ({arch}, {version}, {building.size_mb(dest)})\nStart it with:\n  {dest / 'mangavibe'}")
    for wanted, make in ((args.appimage, make_appimage), (args.tarball, make_tarball)):
        if wanted:
            out = make(dest, arch, version)
            print(f"{out} ({out.stat().st_size / 1e6:.0f} MB)")
    return dest, arch, version


if __name__ == "__main__":
    main()
