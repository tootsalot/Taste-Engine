"""Shared test fixtures. Nothing here touches the network."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import requests
from keyring.errors import PasswordDeleteError

from taste import db
from taste.http_client import HttpClient

# Qt draws to memory in tests, so they run without a screen (CI, cloud sessions).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES = Path(__file__).parent / "fixtures"

# A test that runs longer than this (fixtures included) has hung: print every thread's
# stack and end the run. The slowest test, setup included, takes about 25 s here. Without it,
# 5.0.0's release run sat in one test for five and a half hours with nothing in the log.
HANG_SECONDS = int(os.environ.get("TASTE_TEST_HANG_SECONDS", "600"))


def _hung(config, nodeid: str) -> None:
    import faulthandler
    import sys

    capture = config.pluginmanager.getplugin("capturemanager")
    if capture is not None:
        capture.suspend_global_capture(in_=True)  # or this goes to pytest's capture, unread
    sys.stderr.write(f"\n{nodeid} ran over {HANG_SECONDS} s, so it hung. Every thread:\n")
    sys.stderr.flush()
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
    sys.stderr.flush()
    os._exit(3)  # the UI thread is the one stuck, so nothing gentler would get through


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    import threading

    # A timer thread: Qt's waits and event loops let it run. Something holding the
    # interpreter for good would stop it too, and then the CI job's own time limit ends it.
    watchdog = threading.Timer(HANG_SECONDS, _hung, args=(item.config, item.nodeid))
    watchdog.daemon = True
    watchdog.start()
    try:
        yield
    finally:
        watchdog.cancel()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    """pytest-qt closes each test's windows in this hook. A window still syncing asks
    "Quit anyway?", a sheet nobody answers in a test, so a test that failed mid-sync on a
    slow Windows CI runner hid its failure and sat in that sheet until the watchdog
    above ended the run (three times, 2026-12-09). At the end of a test the answer is
    yes: the threads are told to stop, the window closes as it does for a person, and
    the real failure is reported."""
    import sys

    main_window = sys.modules.get("taste.desktop.main_window")
    window = getattr(main_window, "MainWindow", None)
    asks = getattr(window, "_confirm_quit_during_sync", None)
    if asks is None:  # no window was ever made, or a test put a stand-in class there
        return (yield)
    window._confirm_quit_during_sync = lambda self: True
    try:
        return (yield)
    finally:
        window._confirm_quit_during_sync = asks


FAKE_MAL_CLIENT_ID = "fake-mal-client-id"
FAKE_LASTFM_KEY = "fake-lastfm-key-0123456789"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def wait_for_writes(ctx, timeout_s: float = 15.0) -> None:
    """Let the window's click writes (ctx.writes, off the UI thread) commit and run their
    follow-ups, as qtbot.waitUntil would, for helpers that have no qtbot."""
    import time

    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout_s
    while not ctx.writes.idle():
        assert time.monotonic() < deadline, "a queued write never finished"
        QApplication.processEvents()
        time.sleep(0.002)


class FakeResponse:
    def __init__(self, status_code: int, body: Any, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._body, (dict, list)):
            return self._body
        raise ValueError("not JSON")


class FakeTransport:
    """Stands in for requests.Session.

    `handler(url, params)` returns a FakeResponse, or an exception instance to raise.
    Every call is recorded in `calls`.
    """

    def __init__(self, handler: Callable[[str, dict[str, Any]], Any]):
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, params=None, headers=None, timeout=None) -> FakeResponse:
        params = dict(params or {})
        self.calls.append({"url": url, "params": params, "headers": dict(headers or {})})
        result = self.handler(url, params)
        if isinstance(result, BaseException):
            raise result
        return result

    def request(self, method, url, params=None, json=None, headers=None, timeout=None, data=None):
        """Other methods reach the handler with "_method" and the JSON or form body in params."""
        merged = {**dict(params or {}), **dict(json or {}), **dict(data or {}), "_method": method}
        self.calls.append({"url": url, "params": merged, "headers": dict(headers or {})})
        result = self.handler(url, merged)
        if isinstance(result, BaseException):
            raise result
        return result


class SleepRecorder:
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


@pytest.fixture(autouse=True)
def isolate_local_state(monkeypatch, tmp_path):
    """Keep tests away from real data, real keys, and the real OS keyring.

    - Profiles and reports go to a temp folder, never the project's data/.
    - The OS keyring is replaced with "none", so keys use the file fallback in that
      temp folder. Tests that need a keyring pass a FakeKeyring explicitly.
    - Real credentials in the environment are hidden.
    """
    monkeypatch.setenv("TASTE_DATA_DIR", str(tmp_path / "taste-data"))
    monkeypatch.setattr("taste.secrets_store._default_backend", lambda: None)
    for name in (
        "MAL_CLIENT_ID",
        "MAL_USERNAME",
        "LASTFM_API_KEY",
        "LASTFM_USERNAME",
        "TMDB_READ_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    # A real .env on a dev machine must never feed real keys into tests.
    monkeypatch.setattr("taste.config.load_env", lambda: None)
    monkeypatch.setattr("taste.__main__.load_env", lambda: None)


@pytest.fixture(autouse=True)
def for_you_makes_every_tile_at_once(monkeypatch):
    """For You makes a list's tiles a few per event-loop tick (so a big list never holds the
    window); tests read a list's tiles right after drawing it, so they get them all at once.
    tests/test_for_you_switching.py puts the real numbers back."""
    from taste.desktop import for_you

    monkeypatch.setattr(for_you, "FIRST_BATCH", 10**6)


@pytest.fixture(autouse=True)
def stale_pages_refresh_on_the_ui_thread(request, monkeypatch):
    """A stale Dashboard or For You, when shown (and the one in front when a sync ends), keeps
    what it drew last and reads the new numbers on a worker thread. Most tests show a page and
    read it at once, so they get the plain refresh; tests that mark themselves `real_reads`
    get the real thing."""
    if request.node.get_closest_marker("real_reads"):
        return
    from taste.desktop.dashboard import DashboardPage
    from taste.desktop.for_you import ForYouPage

    for page in (DashboardPage, ForYouPage):
        # The page in front after a sync and a stale page shown both go through
        # refresh_in_front; tests that read right after a sync need it synchronous.
        monkeypatch.setattr(page, "refresh_in_front", page.lazy_refresh)


@pytest.fixture(autouse=True)
def delete_windows_after():
    """Delete every window a test left behind, while Python is still running.

    Otherwise they live until the interpreter shuts down, and Qt tearing them down
    then can call an event filter whose Python side is already gone (a crash at exit
    after every test had passed).
    """
    yield
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    # A window's worker threads (page reads, span reads, exports) end before the window goes:
    # deleting a QThread that is still running aborts the whole process (a full-suite run
    # once died with exit code 9, native, in the middle).
    for widget in app.topLevelWidgets():
        ctx = getattr(widget, "ctx", None)
        threads = list(getattr(ctx, "threads", ()))
        for name in ("dashboard", "for_you"):  # the sync and refresh workers are not tracked
            threads.append(getattr(getattr(widget, name, None), "worker", None))
        for thread in threads:
            if thread is not None and thread.isRunning():
                thread.wait(10_000)
    for widget in app.topLevelWidgets():
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True, scope="session")
def app_theme(qapp):
    """The app's own fonts, palette, and stylesheet, as `python -m taste.desktop` sets
    them. Sizes depend on them (the fill tests measure the page), and the smoke test
    applies them anyway, so without this a test measured differently run alone than
    after the smoke test."""
    from taste.desktop import theme

    theme.apply(qapp)


@pytest.fixture(autouse=True)
def twelve_hour_clock(monkeypatch):
    """The clock setting is app-wide (local_time.use_clock): every test starts at 12-hour."""
    monkeypatch.setattr("taste.local_time._clock", {"format": "12h"})


@pytest.fixture(autouse=True)
def no_motion(monkeypatch):
    """Animations off, so no test waits on one or sees a half-faded widget. Tests of
    the transitions themselves set `motion.override` back on."""
    monkeypatch.setattr("taste.desktop.motion.override", "off")


class FakeKeyring:
    """In-memory stand-in for an OS credential store."""

    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], str] = {}

    def get_password(self, service, entry):
        return self.saved.get((service, entry))

    def set_password(self, service, entry, value):
        self.saved[(service, entry)] = value

    def delete_password(self, service, entry):
        if (service, entry) not in self.saved:
            raise PasswordDeleteError(entry)
        del self.saved[(service, entry)]


@pytest.fixture(autouse=True)
def block_real_http(monkeypatch):
    """Fail loudly if any code path tries a real HTTP request."""

    def refuse(*args, **kwargs):
        raise AssertionError("Tests must not call live APIs")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests, "get", refuse)


@pytest.fixture(scope="session")
def fresh_database(tmp_path_factory) -> Path:
    """A new profile database, set up once per run. Setting one up takes about 0.1 s (every
    table, view, and default setting), and hundreds of tests start from one."""
    path = tmp_path_factory.mktemp("fresh") / "fresh.db"
    db.connect(path).close()
    return path


@pytest.fixture
def conn(tmp_path, fresh_database):
    """A new profile database: a copy of `fresh_database`, so opening it skips the setup
    (db.is_set_up) unless a test changed what the setup writes."""
    import shutil

    shutil.copyfile(fresh_database, tmp_path / "test.db")
    connection = db.connect(tmp_path / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def sleeper() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
def make_client(sleeper):
    def factory(handler, **kwargs) -> tuple[HttpClient, FakeTransport]:
        transport = FakeTransport(handler)
        client = HttpClient(
            transport,
            secrets=[FAKE_MAL_CLIENT_ID, FAKE_LASTFM_KEY],
            sleep=sleeper,
            jitter=lambda: 0.0,
            **kwargs,
        )
        return client, transport

    return factory


def runs_without_requests(code: str) -> None:
    """Run `code` in a fresh interpreter and fail if `requests` ended up imported."""
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    script = (
        f"import sys\nsys.path.insert(0, {root!r})\n{code}\nassert 'requests' not in sys.modules\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
