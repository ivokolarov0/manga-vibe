"""mac/make-app.py and desktop/mac.py (issue #375 step 2), the parts that run anywhere. The app itself
is built and tried on macOS runners (.github/workflows/mac.yml, mac/try-app.py)."""
import importlib.util
import plistlib
from pathlib import Path

import pytest

from app import updater

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


make_app = _load("mv_make_app", "mac/make-app.py")
mac = _load("mv_mac_desktop", "desktop/mac.py")


def test_app_files_are_what_the_updater_compares():
    """Resources/base has copies of what INSTALLER_FILES["mac"] names, under the same names."""
    files = updater.INSTALLER_FILES["mac"]
    for name in make_app.INSTALL_FILES:
        assert files[f"desktop/{name}"] == name and (ROOT / "desktop" / name).is_file()
    assert files["mac/make-app.py"] == "make-app.py"
    assert set(files.values()) == {*make_app.INSTALL_FILES, "make-app.py"}


def test_info_plist():
    p = make_app.info_plist("3.19.0-4-gabc1234")
    assert p["CFBundleShortVersionString"] == p["CFBundleVersion"] == "3.19.0"  # numbers only
    assert p["CFBundleExecutable"] == "MangaVibe" and p["CFBundleIconFile"] == "MangaVibe"
    assert p["CFBundleIdentifier"] == make_app.BUNDLE_ID and p["CFBundlePackageType"] == "APPL"
    assert plistlib.loads(plistlib.dumps(p)) == p  # writes as a real plist
    assert make_app.info_plist("abc1234")["CFBundleVersion"] == "0.0.0"  # a checkout without tags
    assert make_app.info_plist("3.20.0")["CFBundleVersion"] == "3.20.0"


@pytest.mark.parametrize("machine, arch", [("arm64", "arm64"), ("aarch64", "arm64"), ("x86_64", "x86_64"),
                                           ("AMD64", "x86_64")])
def test_arch(machine, arch):
    assert make_app.arch_name(machine) == arch
    assert arch in make_app.PYTHON and arch in make_app.UV and arch in make_app.SEVENZIP


def test_downloads_are_pinned():
    for url, sha in (*make_app.PYTHON.values(), *make_app.UV.values(), *make_app.SEVENZIP.values()):
        assert url.startswith("https://github.com/") and len(sha) == 64


def test_launch_script():
    """MacOS/MangaVibe runs the launcher on the app's Python, drops Finder's -psn_ argument and keeps
    bytecode out of the signed app."""
    s = make_app.LAUNCH_SCRIPT
    assert s.startswith("#!/bin/sh\n") and "\r" not in s
    assert '"$res/python/bin/python3" -s "$res/launcher.py" "$@"' in s
    assert "-psn_*" in s and "PYTHONPYCACHEPREFIX" in s and "Library/Caches/MangaVibe" in s
    assert "unset PYTHONHOME PYTHONPATH" in s  # a terminal's conda/pyenv settings don't reach the app's Python


def test_clear_refuses_other_folders(tmp_path):
    (tmp_path / "Documents").mkdir()
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path / "Documents")
    other = tmp_path / "Other.app" / "Contents"
    other.mkdir(parents=True)
    (other / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.other"}))
    with pytest.raises(SystemExit):
        make_app.clear(tmp_path / "Other.app")
    assert other.exists()


def test_clear_removes_an_earlier_build(tmp_path):
    app = tmp_path / "MangaVibe.app"
    (app / "Contents" / "Resources" / "python").mkdir(parents=True)  # a build that stopped half way
    make_app.clear(app)
    assert not app.exists()
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(make_app.info_plist("1.0.0")))
    make_app.clear(app)
    assert not app.exists()


def test_is_macho(tmp_path):
    for magic in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):  # 64-bit, universal
        (tmp_path / "bin").write_bytes(magic + b"\0" * 12)
        assert make_app.is_macho(tmp_path / "bin")
    (tmp_path / "x.py").write_text("print(1)")
    assert not make_app.is_macho(tmp_path / "x.py")
    assert not make_app.is_macho(tmp_path / "missing")


def test_mac_opens_the_browser_for_now(tmp_path, monkeypatch):
    """Step 2: no window or menu bar icon yet, so the launcher opens the browser and says why."""
    assert mac.tray_available() is False and mac.window_available() is False
    launcher = _load("mv_launcher_mac", "desktop/launcher.py")
    said = []
    monkeypatch.setattr(launcher, "log", said.append)
    monkeypatch.setattr(launcher, "INSTALL", ROOT / "desktop")
    assert launcher._desktop("darwin") is None
    assert said and said[-1].startswith(mac.NO_TRAY)
    import sys
    sys.modules.pop("mac", None)


def test_try_app_waits_for_the_launchers_line():
    """mac/try-app.py waits for the line the launcher logs once it has seen the app answer."""
    try_app = _load("mv_try_app", "mac/try-app.py")
    message = try_app.UP_LINE.removeprefix("[launcher] ")  # log() puts "[launcher] " before each message
    assert f'log(f"{message}' in (ROOT / "desktop" / "launcher.py").read_text()
