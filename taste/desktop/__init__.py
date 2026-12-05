"""Desktop app (PySide6). Start with `python -m taste.desktop` or the packaged exe.

All data stays on this computer: one SQLite file per profile in the data folder,
API keys in Windows Credential Manager.
"""

from __future__ import annotations

import getpass
import signal
import sys
from collections.abc import Callable

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from taste import __version__

SHOW_MESSAGE = b"show"
# How long a Python thread keeps the interpreter before another may have it (seconds). The
# default, 5 ms, is a trap for a window: every call Qt makes lets go of the interpreter
# and asks for it back, so while a worker thread crunches (a sync, the search index, a model
# fit) each call waited a full 5 ms for its turn, and building a few dozen widgets took
# seconds. Measured with a busy worker: a chart's pop-up took 14 s at 5 ms and 0.9 s at
# 0.2 ms. A thread that wants the interpreter while it is free never waits, so an idle
# window costs nothing; only a busy worker next to a busy window switches more often.
UI_SWITCH_INTERVAL = 0.0002
# Held while the app is open, so the uninstaller can ask you to close it first.
# packaging/taste-engine.iss checks for the same name.
APP_MUTEX = "TasteEngineRunning-3C5D937C-337E-45F7-AB56-E60E3A811924"


def keep_ui_responsive() -> None:
    """Let the window's thread and the workers trade the interpreter quickly."""
    sys.setswitchinterval(UI_SWITCH_INTERVAL)


def hold_app_mutex(name: str = APP_MUTEX) -> int | None:
    """Windows: create the named mutex and return its handle, or None elsewhere.

    The handle stays open until the process ends; Windows closes it then, even after a crash.
    """
    if sys.platform != "win32":
        return None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    return kernel32.CreateMutexW(None, False, name) or None


def _windows_api():
    """kernel32 and advapi32 with the argument types the SID calls below need."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.GetNamedPipeServerProcessId.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)
    ]  # fmt: skip
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]  # fmt: skip
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]  # fmt: skip
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    return kernel32, advapi32


def _process_sid(kernel32, advapi32, process) -> str | None:
    """The account behind an open process handle, as a security id string."""
    import ctypes
    from ctypes import wintypes

    token_query, token_user = 0x0008, 1
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process, token_query, token):
        return None
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, token_user, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, token_user, buffer, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
        text = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return None
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


def user_sid() -> str | None:
    """Windows: the account's security id ("S-1-5-21-..."), or None elsewhere or when it
    can't be read. Unlike the user name, no other account on the PC shares it."""
    if sys.platform != "win32":
        return None
    kernel32, advapi32 = _windows_api()
    return _process_sid(kernel32, advapi32, kernel32.GetCurrentProcess())


ACCESS_DENIED = 5
DENIED = "S-denied"  # process_sid's answer when Windows refuses to say whose a process is
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def process_sid(pid: int) -> str | None:
    """Windows: the security id of the account that runs a process. None when it can't be
    read. This account can always read its own processes, so a refusal ("access denied")
    means the process is someone else's and is reported as DENIED."""
    import ctypes

    kernel32, advapi32 = _windows_api()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return DENIED if ctypes.get_last_error() == ACCESS_DENIED else None
    try:
        sid = _process_sid(kernel32, advapi32, handle)
        if sid is None and ctypes.get_last_error() == ACCESS_DENIED:
            return DENIED
        return sid
    finally:
        kernel32.CloseHandle(handle)


def pipe_server_pid(pipe: int) -> int | None:
    """Windows: the process id at the server end of a connected named pipe handle."""
    import ctypes
    from ctypes import wintypes

    kernel32, _ = _windows_api()
    pid = wintypes.ULONG()
    if not kernel32.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid)):
        return None
    return pid.value or None


def pipe_server_is_mine(socket: QLocalSocket) -> bool:
    """Whether the other end of a connected local socket belongs to this account.

    Pipe names are shared by every account on a Windows PC, so another user could make a
    pipe with this name first: the app then took it for an instance already running and
    exited. On Windows the server's process is looked up and its account compared with
    ours. Anywhere else, and on any error or when it can't be told, this answers True,
    which is the old behavior."""
    if sys.platform != "win32":
        return True
    try:
        pid = pipe_server_pid(int(socket.socketDescriptor()))
        mine = user_sid()
        theirs = process_sid(pid) if pid else None
    except Exception:
        return True
    if not mine or not theirs:
        return True
    return theirs == mine


def instance_name() -> str:
    """One app per user account; other accounts on the same PC get their own. On Windows
    the name carries the account's security id: pipe names are shared by every account,
    and two accounts can have the same user name (a local one and a domain one)."""
    sid = user_sid()
    if sid:
        return f"taste-engine-{sid}"
    user = "".join(c for c in getpass.getuser() if c.isalnum()) or "user"
    return f"taste-engine-{user}"


def notify_running_instance(name: str) -> bool:
    """If the app is already open, ask it to come to the front. True if it answered."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return False
    if not pipe_server_is_mine(socket):
        socket.abort()  # someone else's pipe with our name: not our app, start normally
        return False
    socket.write(SHOW_MESSAGE)
    socket.flush()
    socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def listen_for_others(name: str, on_show: Callable[[], None]) -> QLocalServer:
    """Accept "show" requests from later launches of the app."""
    server = QLocalServer()
    # Only this account may connect: another user on the PC can't ask it to come forward.
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(name)  # clears a stale socket left by a crash (Unix only)
    if not server.listen(name):
        # Not fatal: this window just won't hear later launches. main() checks for an
        # instance that started at the same moment.
        print(f"Taste Engine: couldn't listen for other launches ({server.errorString()}).")

    def accept() -> None:
        # The connection itself is the signal. Waiting for its bytes is unreliable on
        # Windows named pipes: they can arrive before readyRead is connected, and then
        # readyRead never fires.
        while (connection := server.nextPendingConnection()) is not None:
            connection.disconnected.connect(connection.deleteLater)
            connection.disconnectFromServer()
            on_show()

    server.newConnection.connect(accept)
    return server


def quit_on_ctrl_c(window) -> QTimer:
    """Ctrl+C in the terminal (running from source) closes the window the normal way.

    Python only sees the signal when it gets to run, and an uncaught KeyboardInterrupt
    then lands in whatever Qt callback is running and prints a traceback. The handler
    asks Qt to close the window instead; the timer gives Python a moment now and then
    while Qt's loop is waiting, so the signal is noticed. Keep the timer alive.
    """

    def stop(*_args) -> None:
        QTimer.singleShot(0, window.close)

    signal.signal(signal.SIGINT, stop)
    timer = QTimer(window)
    timer.timeout.connect(_let_python_run)
    timer.start(250)
    return timer


def _let_python_run() -> None:
    """Nothing: a timer tick is enough for Python to handle a pending signal."""


def smoke_test(app: QApplication, out_path: str) -> int:
    """Build the real window and report what loaded. Used to check packaged builds."""
    from PySide6.QtGui import QFontDatabase, QImageReader

    from taste.desktop import theme
    from taste.desktop.main_window import MainWindow

    theme.apply(app)
    window = MainWindow()
    window.show()
    app.processEvents()
    families = QFontDatabase.families()
    formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    report = {
        "version": __version__,
        "title": window.windowTitle(),
        "heading_font": theme.HEADING_FAMILY in families,
        "body_font": theme.BODY_FAMILY in families,
        "icon": not window.windowIcon().isNull(),
        "pages": window.stack.count(),
        "webp": "webp" in formats,  # MAL posters are often .webp
        "jpeg": "jpeg" in formats,
        "gif": "gif" in formats,  # some Last.fm covers are GIFs
    }
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.writelines(f"{key}={value}\n" for key, value in report.items())
    window.close()
    return 0


def set_backup_folder(args: list[str]) -> int:
    """`--set-backup-folder <folder> [<data folder>]`: record where weekly backups go and
    that the choice was made. 0 on success, 1 when the folder can't be used or no folder was
    given."""
    import os

    from taste import auto_backup

    values = [a for a in args if not a.startswith("--")]
    if not values:
        return 1
    if len(values) > 1:
        os.environ["TASTE_DATA_DIR"] = values[1]
    try:
        auto_backup.set_folder(values[0])
    except auto_backup.FolderError:
        return 1
    return 0


def delete_backups(args: list[str]) -> int:
    """`--delete-backups <folder> [<data folder>]`: 0 when done (a folder that isn't there
    counts), 1 when no usable folder was given or something couldn't be removed."""
    import os

    from taste import auto_backup

    values = [a for a in args if not a.startswith("--")]
    if not values:
        return 1
    if len(values) > 1:
        os.environ["TASTE_DATA_DIR"] = values[1]
    try:
        auto_backup.delete_backups(values[0])
    except auto_backup.FolderError:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--version" in argv[1:]:
        print(f"taste-engine {__version__}")  # no-op in the windowed exe, which has no console
        return 0
    if "--delete-all-data" in argv[1:]:
        # Run by the uninstaller when "Also delete my profiles..." is ticked. No window.
        # It passes the folder its question named; a TASTE_DATA_DIR set for the user
        # pointed this at another folder than the one the dialog said would go.
        import os

        from taste import profiles

        at = argv.index("--delete-all-data") + 1
        if at < len(argv) and not argv[at].startswith("--"):
            os.environ["TASTE_DATA_DIR"] = argv[at]
        return 0 if profiles.delete_all_data() is not None else 1
    if "--delete-backups" in argv[1:]:
        # Run by the uninstaller when "Also delete my backups" is ticked. No window. Deletes
        # only the backup files the app made in that folder (see auto_backup.delete_backups).
        return delete_backups(argv[argv.index("--delete-backups") + 1 :])
    if "--set-backup-folder" in argv[1:]:
        # Run by the installer after a fresh install, with the folder from its Backups
        # page. No window. An optional second argument is the data folder the installer
        # means (see --delete-all-data). The default folder counts as an answer too, so
        # the app doesn't ask again. Exit 1 when the folder can't be used.
        return set_backup_folder(argv[argv.index("--set-backup-folder") + 1 :])

    from taste import profiles
    from taste.config import load_env
    from taste.desktop import theme
    from taste.desktop.main_window import MainWindow

    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Taste Engine")
    app.setApplicationVersion(__version__)
    if "--smoke-test" in argv[1:]:
        at = argv.index("--smoke-test") + 1
        if at >= len(argv):
            print("--smoke-test needs the path of the report to write.", file=sys.stderr)
            return 1
        return smoke_test(app, argv[at])
    name = instance_name()
    if notify_running_instance(name):
        return 0

    hold_app_mutex()
    # Listen before anything is built: the window takes a moment to make, and it starts
    # background jobs for the open profile as it is made. Two launches in that moment (a
    # double click on the shortcut) both found nobody listening and both built a window;
    # the loser then exited with those jobs still running (and writing to the same profile).
    # Now the loser finds out here, before it has made anything.
    windows: list[MainWindow] = []  # the window, once it exists
    server = listen_for_others(name, lambda: windows[0].bring_to_front() if windows else None)
    if not server.isListening() and notify_running_instance(name):
        return 0  # another launch got there first, a moment before this one
    load_env()
    theme.apply(app)
    keep_ui_responsive()
    profiles.migrate_legacy()
    window = MainWindow()
    windows.append(window)
    window.instance_server = server
    keep_alive = quit_on_ctrl_c(window)  # noqa: F841 (held until the app ends)
    window.show()
    code = app.exec()
    server.close()
    return code
