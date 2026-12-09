"""refresh_recommendations: a source that can't be read is skipped, the lists are built
outside the write lock, and Hardcover's sign-in refresh is one at a time across
processes. Made-up data only."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest

from taste import credentials, db, recommend, runner, sync_report
from taste.recommend import runs as rec_runs
from taste.recommend import selection
from taste.secrets_store import SecretStore
from taste.sources import hardcover_auth
from tests.conftest import FakeKeyring
from tests.fake_recs import FakeMal
from tests.test_enrich import run_enrich_mal, sync_mal

NOW_DT = datetime(2026, 10, 1, tzinfo=timezone.utc)
quiet = lambda message: None  # noqa: E731


@pytest.fixture
def anime_world(conn, make_client):
    fake = FakeMal()
    sync_mal(conn, make_client, fake)
    run_enrich_mal(conn, make_client, fake)
    return fake


class BrokenKeyring(FakeKeyring):
    """A credential store that fails every read (a locked keychain, say)."""

    def get_password(self, service, entry):
        raise RuntimeError("the credential store is locked")


def test_a_credential_store_that_cant_be_read_skips_each_source(conn, anime_world):
    messages = []
    counts = runner.refresh_recommendations(
        conn, "me", store=SecretStore(backend=BrokenKeyring()), out=messages.append, now=NOW_DT
    )
    assert counts["anime"] > 0  # recomputed from the cache
    # Each skip is a problem the sync's summary counts, not a quiet line.
    problems = [m.problem.what for m in messages if isinstance(m, sync_report.ProblemLine)]
    assert "MyAnimeList details for suggestions" in problems
    assert "Last.fm details for suggestions" in problems
    assert messages[-1].startswith("Recommendations ready")


class _Client:
    def close(self):
        pass


def test_an_unexpected_error_in_one_source_lets_the_rest_of_the_refresh_finish(
    conn, anime_world, monkeypatch
):
    from types import SimpleNamespace

    from taste import enrich

    def broken(*args, **kwargs):
        raise KeyError("node")  # an answer in a shape nobody planned for

    monkeypatch.setattr(credentials, "mal", lambda *a, **k: SimpleNamespace(client_id="x"))
    monkeypatch.setattr(credentials, "lastfm", lambda *a, **k: SimpleNamespace(api_key="y"))
    monkeypatch.setattr(enrich, "enrich_mal", broken)
    monkeypatch.setattr(enrich, "fetch_synopses", lambda *a, **k: False)
    lastfm_ran = []
    monkeypatch.setattr(enrich, "enrich_lastfm", lambda *a, **k: lastfm_ran.append(1))
    for name in ("fetch_artist_tags", "fetch_artist_covers", "fetch_deezer_pictures"):
        monkeypatch.setattr(enrich, name, lambda *a, **k: False)
    monkeypatch.setattr(enrich, "fetch_artist_info", lambda *a, **k: False)
    messages = []
    counts = runner.refresh_recommendations(
        conn,
        "me",
        store=SecretStore(backend=FakeKeyring()),
        out=messages.append,
        client_factory=lambda secrets: _Client(),
        now=NOW_DT,
    )
    assert counts["anime"] > 0
    problems = [m.problem for m in messages if isinstance(m, sync_report.ProblemLine)]
    assert [p.what for p in problems] == ["MyAnimeList details for suggestions"]
    assert problems[0].why == "An unexpected error (KeyError)"
    assert lastfm_ran == [1]  # the next source still had its turn
    assert messages[-1].startswith("Recommendations ready")


def test_a_stopped_refresh_still_stops_inside_a_source(conn):
    def out(message):
        raise RuntimeError("cancelled")  # how the desktop worker stops a run

    def step(o):
        o("a page")
        return True

    with pytest.raises(RuntimeError, match="cancelled"):
        runner._contained("Last.fm", "artist bios", out, step)
    lines = []
    assert runner._contained("Last.fm", "artist bios", lines.append, step) is True
    assert lines == ["a page"]


def test_a_tmdb_account_without_its_read_token_skips_tmdb(conn, anime_world):
    store = SecretStore(backend=FakeKeyring())
    store.set("me", "TMDB_USER_TOKEN", "example-user-token")  # the read token was removed
    messages = []
    counts = runner.refresh_recommendations(
        conn, "me", store=store, out=messages.append, now=NOW_DT
    )
    assert counts["anime"] > 0
    assert any("skipping TMDB" in m for m in messages)


def test_lists_are_built_without_holding_the_write_lock(conn, anime_world, monkeypatch):
    path = runner._database_file(conn)
    other = db.connect(path, setup=False, busy_timeout_ms=0)
    seen = []
    build = rec_runs.anime_recommendations

    def watched(*args, **kwargs):
        # Another connection can take the write lock at once while the list is built.
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        seen.append(conn.in_transaction)
        return build(*args, **kwargs)

    monkeypatch.setattr(rec_runs, "anime_recommendations", watched)
    try:
        runner.refresh_recommendations(
            conn, "me", store=SecretStore(backend=FakeKeyring()), out=quiet, now=NOW_DT
        )
    finally:
        other.close()
    assert seen and not any(seen)
    # The calibration found while building was still saved, with the list.
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM rec_model_calibrations WHERE medium = 'anime' "
            "AND model_name = 'usual'"
        ).fetchone()[0]
        == 1
    )
    assert recommend.latest(conn, "anime")[0]


def test_a_deferred_calibration_is_read_back_but_not_written(conn, anime_world):
    with selection.deferred_calibrations() as pending:
        first = recommend.anime_recommendations(conn, NOW_DT)
        assert first[0]
        assert conn.execute("SELECT COUNT(*) FROM rec_model_calibrations").fetchone()[0] == 0
        assert ("anime", "usual") in pending
        again = recommend.anime_recommendations(conn, NOW_DT)
    assert first == again
    with db.transaction(conn):
        selection.write_calibrations(conn, pending)
    assert conn.execute("SELECT COUNT(*) FROM rec_model_calibrations").fetchone()[0] == 1
    assert recommend.anime_recommendations(conn, NOW_DT) == first


def test_hardcover_refreshes_once_across_processes(tmp_path, monkeypatch):
    """Two processes (here, two stores over the same file) both find the token due. The
    second waits on the lock file, then reads the pair the first saved instead of
    spending the dead refresh token."""
    monkeypatch.setattr(runner, "_HARDCOVER_LOCKS", {})  # no shared in-process lock
    first_store = SecretStore(tmp_path, backend=None)
    second_store = SecretStore(tmp_path, backend=None)
    old = hardcover_auth.Tokens("hc_at_old", "hc_rt_old", "2026-01-01 00:00:00")
    credentials.save_hardcover("me", first_store, old)
    refreshes = []
    inside = threading.Event()
    release = threading.Event()

    def refresh(client, token, now):
        if token != "hc_rt_old":
            raise AssertionError("refreshed with a dead token")
        refreshes.append(token)
        inside.set()
        release.wait(5)
        return hardcover_auth.Tokens("hc_at_new", "hc_rt_new", "2027-01-01 00:00:00")

    monkeypatch.setattr(runner.hardcover_auth, "refresh", refresh)
    clock = NOW_DT.timestamp
    results = {}

    def first():
        results["first"] = runner.hardcover_tokens("me", first_store, lambda s: None, clock)

    thread = threading.Thread(target=first)
    thread.start()
    assert inside.wait(5)
    # A different process: it has its own lock table, so only the file lock holds it.
    monkeypatch.setattr(runner, "_HARDCOVER_LOCKS", {})
    second = threading.Thread(
        target=lambda: results.setdefault(
            "second", runner.hardcover_tokens("me", second_store, lambda s: None, clock)
        )
    )
    second.start()
    second.join(0.3)
    assert second.is_alive()  # waiting on the lock file
    release.set()
    thread.join(5)
    second.join(5)
    assert refreshes == ["hc_rt_old"]
    assert results["first"].refresh == results["second"].refresh == "hc_rt_new"


def test_the_hardcover_lock_file_sits_beside_the_profile(tmp_path):
    lock = runner.hardcover_lock_path("me", SecretStore(tmp_path, backend=None))
    assert lock.parent == tmp_path and lock.name == "me.hardcover.lock"


@pytest.mark.parametrize("name", ["odd/name", "a b?c"])
def test_check_connection_keeps_the_mal_username_in_one_path_segment(conn, make_client, name):
    from taste import settings

    seen = []

    def handler(url, params):
        from tests.conftest import FakeResponse

        seen.append(url)
        return FakeResponse(200, {"data": []})

    store = SecretStore(backend=FakeKeyring())
    store.set("me", "MAL_CLIENT_ID", "example-client-id")
    settings.set_value(conn, "mal_username", name)
    factory = lambda secrets: make_client(handler)[0]  # noqa: E731
    ok, _ = runner.check_connection(conn, "me", "mal", store=store, client_factory=factory)
    assert ok
    assert seen[0].endswith("/users/" + name.replace("/", "%2F").replace(" ", "%20")
                            .replace("?", "%3F") + "/animelist")  # fmt: skip


def test_status_lines_quote_table_names(conn):
    from taste.__main__ import status_lines

    conn.execute('CREATE TABLE "example odd-name" (x INTEGER)')
    lines = status_lines(conn)
    assert any("example odd-name" in line for line in lines)


def test_syncs_and_refreshes_wait_out_another_process_s_write(conn, monkeypatch):
    """The app's sync and refresh workers open with an ordinary connection: while they
    run, a write waits as long as a sync's own connections do."""
    seen = []

    def fake_sync_one(conn, *args, **kwargs):
        seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        return True

    monkeypatch.setattr(runner, "_sync_one", fake_sync_one)
    runner.sync_sources(conn, "me", "mal", store=SecretStore(backend=FakeKeyring()), out=quiet)
    build = rec_runs.anime_recommendations

    def watched(conn, *args, **kwargs):
        seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        return build(conn, *args, **kwargs)

    monkeypatch.setattr(rec_runs, "anime_recommendations", watched)
    runner.refresh_recommendations(
        conn, "me", store=SecretStore(backend=FakeKeyring()), out=quiet, now=NOW_DT
    )
    assert seen == [db.SYNC_BUSY_TIMEOUT_MS, db.SYNC_BUSY_TIMEOUT_MS]
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 10_000  # given back after


def test_a_list_another_process_saved_meanwhile_stays_the_latest(conn, anime_world, monkeypatch):
    """Two recomputes in different processes can interleave. The one whose build began
    first must not save its older anime list over the one saved while it was building."""
    path = runner._database_file(conn)
    other = db.connect(path, setup=False)
    monkeypatch.setattr(runner, "utc_now", lambda: "2026-10-01 00:00:00")
    build = rec_runs.anime_recommendations

    def interleaved(*args, **kwargs):
        if not other.execute(
            "SELECT 1 FROM rec_runs WHERE params_json = '{\"example\": 1}'"
        ).fetchone():
            other.execute(
                "INSERT INTO rec_runs (kind, created_at, params_json, metrics_json) "
                "VALUES ('anime', '2026-10-01 00:00:05', '{\"example\": 1}', '{}')"
            )
        return build(*args, **kwargs)

    monkeypatch.setattr(rec_runs, "anime_recommendations", interleaved)
    messages = []
    try:
        runner.refresh_recommendations(
            conn,
            "me",
            store=SecretStore(backend=FakeKeyring()),
            out=messages.append,
            fetch=False,
            now=NOW_DT,
        )
    finally:
        other.close()
    latest = conn.execute(
        "SELECT params_json FROM rec_runs WHERE kind = 'anime' ORDER BY rec_run_id DESC LIMIT 1"
    ).fetchone()[0]
    assert latest == '{"example": 1}'
    assert any("kept the newer anime list" in m for m in messages)
    assert conn.execute("SELECT 1 FROM rec_runs WHERE kind = 'music_discover'").fetchone()


def test_a_connection_test_with_an_unreadable_store_says_so(conn):
    """It reported "Test failed (SecretStoreError)." instead of the store's own words."""
    store = SecretStore(backend=BrokenKeyring())
    ok, message = runner.check_connection(conn, "me", "mal", store=store)
    assert not ok
    assert message.startswith("MyAnimeList: Couldn't read the credential store")
