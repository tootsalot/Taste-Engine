"""Install, repair, and uninstall the built setup silently, checking each step. Windows only.

    python scripts/test_installer.py dist/taste-engine-<version>-windows-x64-setup.exe

The Release workflow runs this on a GitHub Windows runner before anything is published.
It installs the way anyone would (per user, %LOCALAPPDATA%\\Programs\\Taste Engine), so it
refuses to run where Taste Engine is already installed or has a data folder: it would
replace that install, and its uninstall step would remove it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import winreg  # Windows only, like the installer
from pathlib import Path

import build_release  # scripts/build_release.py: the version and the smoke test

APP_NAME = "Taste Engine"
APP_GUID = "3C5D937C-337E-45F7-AB56-E60E3A811924"
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{{{APP_GUID}}}_is1"
LOCAL = Path(os.environ["LOCALAPPDATA"])
INSTALL_DIR = LOCAL / "Programs" / APP_NAME
EXE = INSTALL_DIR / "taste-engine.exe"
DATA_DIR = LOCAL / "taste-engine"
START_MENU = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
SHORTCUT = START_MENU / f"{APP_NAME}.lnk"
# Qt files the bundle leaves out because the app never loads them (UNUSED_BINARIES and
# qt_translation in packaging/taste-engine.spec), by where they would sit in PySide6/.
LEFT_OUT = ("opengl32sw.dll", "translations")
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
APP_MUTEX = "TasteEngineRunning-3C5D937C-337E-45F7-AB56-E60E3A811924"  # taste/desktop
SYNCHRONIZE = 0x00100000


def step(text: str) -> None:
    print(f"installer test: {text}", flush=True)


def fail(text: str) -> None:
    sys.exit(f"installer test FAILED: {text}")


def uninstall_entry() -> dict[str, str]:
    """The values Windows shows in Settings > Apps, or {} when it isn't installed."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            names = ("DisplayName", "DisplayVersion", "Publisher", "UninstallString")
            return {name: winreg.QueryValueEx(key, name)[0] for name in names}
    except OSError:
        return {}


def run_setup(setup: Path, log: Path) -> None:
    result = subprocess.run([str(setup), *SILENT, f"/LOG={log}"], timeout=600)
    if result.returncode != 0:
        print(log.read_text(encoding="utf-8", errors="replace") if log.is_file() else "")
        fail(f"setup exited with {result.returncode}")


def wait_until(check, what: str, seconds: int = 180) -> None:
    """The uninstaller restarts itself from a temp copy and returns at once; wait for it."""
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            fail(f"timed out waiting for {what}")
        time.sleep(1)


def exe_details(path: Path) -> tuple[str, str]:
    """(product name, product version) of an exe, as its Properties > Details shows them."""
    command = (
        "$v = (Get-Item -LiteralPath $env:TASTE_EXE).VersionInfo; "
        "$v.ProductName + '|' + $v.ProductVersion"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "TASTE_EXE": str(path)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    name, _, version = result.stdout.strip().partition("|")
    return name, version


def check_installed(version: str) -> None:
    files = ("_internal", "LICENSE.txt", "THIRD_PARTY_NOTICES.txt")
    for path in (EXE, SHORTCUT, *(INSTALL_DIR / name for name in files)):
        if not path.exists():
            fail(f"{path} is missing")
    if exe_details(EXE) != (APP_NAME, version):
        fail(f"{EXE.name} says it is {exe_details(EXE)}, expected {(APP_NAME, version)}")
    for unused in LEFT_OUT:
        if (INSTALL_DIR / "_internal" / "PySide6" / unused).exists():
            fail(f"the bundle still carries PySide6/{unused}")
    entry = uninstall_entry()
    expected = {
        "DisplayName": APP_NAME,
        "DisplayVersion": version,
        "Publisher": APP_NAME,
    }
    for name, value in expected.items():
        if entry.get(name) != value:
            fail(f"uninstall entry {name} is {entry.get(name)!r}, expected {value!r}")


def check_delete_all_data() -> None:
    """The flag the uninstaller runs when "Also delete my profiles..." is ticked."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "data"
        (folder / "profiles").mkdir(parents=True)
        (folder / "profiles" / "ci.db").write_bytes(b"")
        (folder / "ui_state.json").write_text("{}", encoding="utf-8")
        env = {**os.environ, "TASTE_DATA_DIR": str(folder)}
        result = subprocess.run([str(EXE), "--delete-all-data"], env=env, timeout=120)
        if result.returncode != 0 or folder.exists():
            left = "left the folder" if folder.exists() else "deleted the folder"
            fail(f"--delete-all-data exited with {result.returncode} and {left}")


def check_backup_folder_flag() -> None:
    """The flag the installer runs after its Backups page: --set-backup-folder records the
    folder, a later --delete-all-data leaves every backup alone, and --delete-backups (the
    uninstaller's separate box) removes only the backup files the app made."""
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp) / "data"
        mine = Path(tmp) / "my backups"
        mine.mkdir()
        (mine / "keep.txt").write_text("a backup would be here", encoding="utf-8")
        env = {**os.environ, "TASTE_DATA_DIR": str(data)}
        result = subprocess.run([str(EXE), "--set-backup-folder", str(mine)], env=env, timeout=120)
        state = data / "ui_state.json"
        text = state.read_text(encoding="utf-8") if state.is_file() else ""
        if result.returncode != 0 or '"backup_folder_chosen": true' not in text:
            fail(f"--set-backup-folder exited with {result.returncode} and wrote {text!r}")
        if not (data / "backup_folder.txt").is_file():
            fail("--set-backup-folder didn't leave the note the uninstaller reads")
        subprocess.run([str(EXE), "--delete-all-data"], env=env, timeout=120)
        if (data / "ui_state.json").exists() or (data / "backup_folder.txt").exists():
            fail("--delete-all-data left the app's own files")
        if not (mine / "keep.txt").is_file():
            fail("--delete-all-data deleted a backup folder the person chose")
        # The uninstaller's "Also delete my backups": only the files the app made.
        (mine / "me").mkdir()
        made = mine / "me" / "backup-20261128-120000.tasteprofile"
        made.write_bytes(b"a backup")
        result = subprocess.run([str(EXE), "--delete-backups", str(mine)], env=env, timeout=120)
        if result.returncode != 0 or made.exists() or not (mine / "keep.txt").is_file():
            fail("--delete-backups left a backup or deleted a file that isn't one")
        inside = subprocess.run(
            [str(EXE), "--set-backup-folder", str(data / "elsewhere")], env=env, timeout=120
        )
        if inside.returncode == 0:
            fail("--set-backup-folder accepted a folder inside the data folder")


def app_is_open() -> bool:
    """Whether the mutex the app holds while open exists (what the uninstaller checks)."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, APP_MUTEX)
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle)


def check_uninstall_waits_for_the_app(uninstaller: str, log: Path) -> None:
    """With the app open, a silent uninstall must give up and leave everything installed."""
    with tempfile.TemporaryDirectory() as data:
        app = subprocess.Popen([str(EXE)], env={**os.environ, "TASTE_DATA_DIR": data})
        try:
            wait_until(app_is_open, "the app to open", seconds=120)
            subprocess.run([uninstaller, *SILENT, f"/LOG={log}"], timeout=600)
            wait_until(
                lambda: log.is_file() and "Log closed" in log.read_text("utf-8", "replace"),
                "the uninstaller to finish",
            )
            if "InitializeUninstall returned False" not in log.read_text("utf-8", "replace"):
                fail("the uninstaller didn't stop for the open app")
            if not uninstall_entry() or not EXE.exists():
                fail("the uninstaller removed Taste Engine while it was open")
        finally:
            app.terminate()
            app.wait(60)
    wait_until(lambda: not app_is_open(), "the app's mutex to go")


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    setup = Path(sys.argv[1]).resolve()
    if not setup.is_file():
        fail(f"no setup at {setup}")
    if uninstall_entry() or INSTALL_DIR.exists() or DATA_DIR.exists():
        fail("Taste Engine is already installed or has data here; use a clean machine")
    version = build_release.version()
    logs = Path(tempfile.mkdtemp(prefix="taste-installer-"))

    step(f"installing {setup.name}")
    run_setup(setup, logs / "install.log")
    check_installed(version)
    build_release.smoke_test(EXE, version)
    check_delete_all_data()
    check_backup_folder_flag()
    state = DATA_DIR / "ui_state.json"
    if state.is_file() and "backup_folder_chosen" in state.read_text(encoding="utf-8"):
        fail("a silent install recorded a backup folder answer")
    step("installed, smoke test passed, --delete-all-data and --set-backup-folder work")

    stale = INSTALL_DIR / "_internal" / "left-by-an-older-version.txt"
    stale.write_text("stale", encoding="utf-8")
    step("running setup again (repair)")
    run_setup(setup, logs / "repair.log")
    check_installed(version)
    if stale.exists():
        fail("repair left a file from the old bundle behind")
    build_release.smoke_test(EXE, version)
    step("repaired, old bundle cleared, smoke test passed")

    marker = DATA_DIR / "profiles" / "keep-me.txt"
    marker.parent.mkdir(parents=True)
    marker.write_text("a profile would be here", encoding="utf-8")
    uninstaller = uninstall_entry()["UninstallString"].strip('"')
    step("uninstalling while the app is open (must wait)")
    check_uninstall_waits_for_the_app(uninstaller, logs / "uninstall-open.log")
    step("uninstall waited for the app, which held its mutex")
    step("uninstalling")
    subprocess.run([uninstaller, *SILENT, f"/LOG={logs / 'uninstall.log'}"], timeout=600)
    wait_until(lambda: not uninstall_entry(), "the uninstall entry to go")
    wait_until(lambda: not INSTALL_DIR.exists(), "the install folder to go")
    if SHORTCUT.exists():
        fail("the Start menu shortcut is still there")
    if not marker.is_file():
        fail("a silent uninstall deleted the data folder")
    marker.unlink()
    for folder in (marker.parent, DATA_DIR):
        folder.rmdir()
    step("uninstalled; data folder kept, as a silent uninstall should")
    print(f"installer test: all steps passed for {setup.name}")


if __name__ == "__main__":
    main()
