"""Sync everything runs each source in its own thread with its own connection.

The fake source syncs below stand in for mal.sync, lastfm.sync, tmdb.sync and
hardcover.sync. They wait on threading primitives (a Barrier that only trips when every
source runs at once, Events set by another source) instead of timing, so a slow machine
makes them slower but never wrong.
"""

from __future__ import annotations

import _thread
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from taste import credentials, db, raw, runner, settings, sync_report
from taste.secrets_store import SecretStore
from taste.sources import hardcover, lastfm, mal, tmdb
from taste.sources.hardcover_auth import Tokens
from taste.sync_log import SyncRun
from tests.conftest import FakeKeyring

PID = "example_user"
ALL = ["mal", "lastfm", "tmdb", "hardcover"]
WAIT = 5  # seconds: only reached when something is broken


@pytest.fixture
def store(conn, tmp_path):
    """Every source set up, with made-up keys."""
    store = SecretStore(tmp_path, backend=FakeKeyring())
    settings.set_value(conn, "mal_username", PID)
    settings.set_value(conn, "lastfm_username", PID)
    store.set(PID, "MAL_CLIENT_ID", "fake-mal-client-id")
    store.set(PID, "LASTFM_API_KEY", "fake-lastfm-key-0123456789")
    store.set(PID, "TMDB_READ_TOKEN", "fake-tmdb-read-token")
    store.set(PID, "TMDB_USER_TOKEN", "fake-tmdb-user-token")
    store.set(PID, "TMDB_ACCOUNT_ID", "1")
    credentials.save_hardcover(
        PID, store, Tokens("fake-hc-access", "fake-hc-refresh", "2099-01-01 00:00:00")
    )
    return store


@pytest.fixture
def opened(monkeypatch):
    """Every connection the runner opens, so a test can check they were closed."""
    connections: list[sqlite3.Connection] = []
    real_connect = db.connect

    def connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(db, "connect", connect)
    return connections


def install(monkeypatch, body):
    """Replace the four source syncs with `body(name, conn, out)`, which returns a status."""
    modules = {"mal": mal, "lastfm": lastfm, "tmdb": tmdb, "hardcover": hardcover}
    for name, module in modules.items():

        def sync(conn, client, cfg, out=None, *, _name=name, **kwargs):
            # Like the real syncs: a run row, marked failed when something gets through.
            run = SyncRun(conn, _name, "full")
            try:
                status = body(_name, conn, out)
            except Exception as exc:
                run.finish("failed", type(exc).__name__)
                raise
            run.finish(status)
            return SimpleNamespace(status=status)

        monkeypatch.setattr(module, "sync", sync)


def sync_all(conn, store, out=lambda message: None):
    return runner.sync_sources(
        conn, PID, "all", store=store, out=out, client_factory=lambda secrets: object(), quick=True
    )


def no_sync_threads_left():
    return not [t for t in threading.enumerate() if t.name.startswith("sync-")]


def all_closed(connections):
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    return True


def until_stopped(name, out, record):
    """Keep sending messages until the runner refuses one; record what it raised."""
    for i in range(10_000):
        try:
            out(f"{name}: page {i}")
        except Exception as exc:
            record[name] = type(exc).__name__
            raise
        threading.Event().wait(0.001)
    raise AssertionError(f"{name} was never stopped")


def test_all_sources_overlap(conn, store, monkeypatch):
    barrier = threading.Barrier(len(ALL), timeout=WAIT)  # trips only with all four at once
    lock = threading.Lock()
    running = {"now": 0, "peak": 0}
    seen = {}

    def body(name, thread_conn, out):
        with lock:
            running["now"] += 1
            running["peak"] = max(running["peak"], running["now"])
        seen[name] = (thread_conn, threading.current_thread())
        out(f"{name}: started")
        barrier.wait()
        with lock:
            running["now"] -= 1
        return "success"

    install(monkeypatch, body)
    assert sync_all(conn, store) == dict.fromkeys(ALL, True)
    assert running["peak"] == len(ALL)
    # Each source had its own connection, none of them the caller's.
    connections = {id(c) for c, _ in seen.values()}
    assert len(connections) == len(ALL) and id(conn) not in connections
    assert all(t is not threading.main_thread() for _, t in seen.values())
    statuses = conn.execute("SELECT source, status FROM sync_runs ORDER BY source").fetchall()
    assert [tuple(r) for r in statuses] == sorted((name, "success") for name in ALL)
    assert no_sync_threads_left()


def test_one_failing_source_does_not_stop_the_others(conn, store, monkeypatch):
    settings.set_value(conn, "lastfm_username", "")  # Last.fm: ConfigError, a line, False
    barrier = threading.Barrier(3, timeout=WAIT)  # MAL, TMDB and Hardcover at once
    lines = []

    def body(name, thread_conn, out):
        barrier.wait()
        return "failed" if name == "tmdb" else "success"

    install(monkeypatch, body)
    report = sync_report.Report(lines.append)
    assert sync_all(conn, store, report.out) == {
        "mal": True,
        "lastfm": False,
        "tmdb": False,
        "hardcover": True,
    }
    assert any(line.startswith("Problem: Last.fm sync failed. Why: ") for line in lines)
    assert [p.what for p in report.problems] == ["Last.fm sync"]  # from its own thread


def test_results_come_back_in_source_order(conn, store, monkeypatch):
    # Each source waits for the one after it, so they finish in reverse order.
    done = {name: threading.Event() for name in ALL}
    finished = []

    def body(name, thread_conn, out):
        after = ALL.index(name) + 1
        if after < len(ALL):
            assert done[ALL[after]].wait(WAIT), f"{ALL[after]} never finished"
        finished.append(name)
        done[name].set()
        return "success"

    install(monkeypatch, body)
    results = sync_all(conn, store)
    assert finished == ALL[::-1]
    assert list(results) == ALL


def test_cleanup_runs_once(conn, store, monkeypatch):
    calls = []
    finished = []

    def body(name, thread_conn, out):
        finished.append(name)
        return "success"

    def record(step, value):
        def call(connection, *args, **kwargs):
            assert connection is conn  # on the caller's connection
            assert sorted(finished) == sorted(ALL)  # after every source ended
            calls.append(step)
            return value

        return call

    install(monkeypatch, body)
    monkeypatch.setattr(raw, "prune", record("prune", 0))
    monkeypatch.setattr(raw, "compress_old_pages", record("compress", 0))
    monkeypatch.setattr(raw, "compact", record("compact", False))
    monkeypatch.setattr(runner, "optimize", record("optimize", None))
    sync_all(conn, store)
    assert calls == ["prune", "compress", "compact", "optimize"]


def test_in_memory_database_still_syncs_sequentially(store, tmp_path, monkeypatch):
    memory = db.connect(":memory:")
    settings.set_value(memory, "mal_username", PID)
    settings.set_value(memory, "lastfm_username", PID)
    order = []

    def body(name, thread_conn, out):
        assert thread_conn is memory
        assert threading.current_thread() is threading.main_thread()
        order.append(name)
        return "success"

    install(monkeypatch, body)
    try:
        assert sync_all(memory, store) == dict.fromkeys(ALL, True)
    finally:
        memory.close()
    assert order == ALL


def test_one_source_still_runs_on_the_callers_connection(conn, store, monkeypatch):
    def body(name, thread_conn, out):
        assert thread_conn is conn
        assert threading.current_thread() is threading.main_thread()
        return "success"

    install(monkeypatch, body)
    assert runner.sync_sources(conn, PID, "mal", store=store, out=lambda m: None) == {"mal": True}


def test_an_unexpected_error_in_one_source_lets_the_others_finish(conn, store, monkeypatch, opened):
    barrier = threading.Barrier(len(ALL), timeout=WAIT)
    mal_failed = threading.Event()
    lines = []

    def body(name, thread_conn, out):
        barrier.wait()  # everyone is running before MAL fails
        if name == "mal":
            mal_failed.set()
            raise ValueError("an answer in a shape nobody planned for")
        assert mal_failed.wait(WAIT)
        out(f"{name}: still going")  # not stopped by MAL's bug
        return "success"

    install(monkeypatch, body)
    report = sync_report.Report(lines.append)
    assert sync_all(conn, store, report.out) == {
        "mal": False,
        "lastfm": True,
        "tmdb": True,
        "hardcover": True,
    }
    assert [p.what for p in report.problems] == ["MyAnimeList sync"]
    assert report.problems[0].why == "An unexpected error (ValueError)"
    assert {"lastfm: still going", "tmdb: still going", "hardcover: still going"} <= set(lines)
    assert no_sync_threads_left()
    assert len(opened) == len(ALL) and all_closed(opened)
    runs = dict(conn.execute("SELECT source, status FROM sync_runs").fetchall())
    assert runs["mal"] == "failed" and "running" not in runs.values()


def test_cancel_in_one_source_stops_the_others(conn, store, monkeypatch, opened):
    barrier = threading.Barrier(len(ALL), timeout=WAIT)
    stopped = {}

    def out(message):
        if message.startswith("mal:"):
            raise RuntimeError("stop")  # how the desktop worker cancels

    def body(name, thread_conn, out):
        barrier.wait()
        if name == "mal":
            out("mal: first page")
        until_stopped(name, out, stopped)

    install(monkeypatch, body)
    with pytest.raises(RuntimeError, match="stop"):
        sync_all(conn, store, out)
    assert stopped == dict.fromkeys(["lastfm", "tmdb", "hardcover"], "_Stopped")
    assert no_sync_threads_left()
    assert len(opened) == len(ALL) and all_closed(opened)
    left = conn.execute("SELECT COUNT(*) FROM sync_runs WHERE status = 'running'").fetchone()[0]
    assert left == 0


def fail_third_start(monkeypatch, fail):
    """Make Thread.start call `fail(thread, real_start)` instead for the third sync thread."""
    real_start = threading.Thread.start
    calls = []

    def start(thread):
        if not thread.name.startswith("sync-"):
            return real_start(thread)
        calls.append(thread.name)
        if len(calls) == 3:
            return fail(thread, real_start)
        return real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    return calls


def test_a_thread_that_cannot_start_stops_and_joins_the_started_ones(
    conn, store, monkeypatch, opened
):
    started = threading.Barrier(3, timeout=WAIT)  # MAL, Last.fm, and the failing start
    stopped = {}

    def body(name, thread_conn, out):
        started.wait()
        until_stopped(name, out, stopped)

    def fail(thread, real_start):
        started.wait()  # both are writing before TMDB fails to start
        raise RuntimeError("can't start new thread")

    install(monkeypatch, body)
    fail_third_start(monkeypatch, fail)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        sync_all(conn, store)
    # Nothing keeps writing after sync_sources returns: both started sources were stopped.
    assert stopped == dict.fromkeys(["mal", "lastfm"], "_Stopped")
    assert no_sync_threads_left()
    assert len(opened) == 2 and all_closed(opened)
    left = conn.execute("SELECT COUNT(*) FROM sync_runs WHERE status = 'running'").fetchone()[0]
    assert left == 0


def test_ctrl_c_inside_start_never_lets_a_late_thread_write(conn, store, monkeypatch, opened):
    started = threading.Barrier(3, timeout=WAIT)  # MAL, Last.fm, and the interrupted start
    stopped = {}
    ran = []
    late = []

    def body(name, thread_conn, out):
        ran.append(name)
        if name in ("mal", "lastfm"):
            started.wait()
        until_stopped(name, out, stopped)

    def fail(thread, real_start):
        # Ctrl+C after the OS thread was asked for but before it ran a line: it comes up
        # only after start() has already given up.
        started.wait()
        timer = threading.Timer(0.3, real_start, (thread,))
        late.append(timer)
        timer.start()
        raise KeyboardInterrupt

    install(monkeypatch, body)
    fail_third_start(monkeypatch, fail)
    with pytest.raises(KeyboardInterrupt):
        sync_all(conn, store)
    assert stopped == dict.fromkeys(["mal", "lastfm"], "_Stopped")
    late[0].join(WAIT)
    for thread in threading.enumerate():
        if thread.name == "sync-tmdb":
            thread.join(WAIT)
    # TMDB came up late and left at once: no connection, no sync, no run row.
    assert sorted(ran) == ["lastfm", "mal"]
    assert len(opened) == 2 and all_closed(opened)
    sources = {r[0] for r in conn.execute("SELECT source FROM sync_runs")}
    assert sources == {"mal", "lastfm"}


def test_ctrl_c_stops_every_source_and_is_raised_after_the_join(conn, store, monkeypatch, opened):
    barrier = threading.Barrier(len(ALL), timeout=WAIT)
    stopped = {}

    def body(name, thread_conn, out):
        barrier.wait()
        if name == "mal":
            _thread.interrupt_main()  # Ctrl+C reaches only the main thread
        until_stopped(name, out, stopped)

    install(monkeypatch, body)
    with pytest.raises(KeyboardInterrupt):
        sync_all(conn, store)
    assert stopped == dict.fromkeys(ALL, "_Stopped")
    assert no_sync_threads_left()
    assert len(opened) == len(ALL) and all_closed(opened)
