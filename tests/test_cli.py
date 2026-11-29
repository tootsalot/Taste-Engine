from taste import __main__ as cli
from taste import profiles, settings
from taste.db import connect
from tests.test_reports import seed_lastfm, seed_mal


def test_status_and_report_end_to_end(tmp_path, make_client, capsys):
    db_path = tmp_path / "cli.db"
    conn = connect(db_path)
    seed_mal(conn, make_client)
    seed_lastfm(conn, make_client)
    conn.close()

    assert cli.main(["--db", str(db_path), "status"]) == 0
    out = capsys.readouterr().out
    assert "last success" in out
    assert "Desktop listening only" in out
    assert "stg_lastfm_scrobbles" in out

    out_dir = tmp_path / "reports"
    assert cli.main(["--db", str(db_path), "report", "--out", str(out_dir)]) == 0
    out = capsys.readouterr().out
    assert "how critical am I" in out
    assert "Wrote 14 CSV files" in out
    assert (out_dir / "lastfm_by_hour.csv").exists()


def test_status_on_new_database(tmp_path, capsys):
    assert cli.main(["--db", str(tmp_path / "new.db"), "status"]) == 0
    assert "never synced" in capsys.readouterr().out


def test_sync_reports_missing_settings(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_env", lambda: None)
    assert cli.main(["sync", "all"]) == 1
    out = capsys.readouterr().out
    assert "MyAnimeList needs: MyAnimeList client ID, username" in out
    assert "Last.fm needs: Last.fm API key, username" in out


def test_ctrl_c_stops_every_source(monkeypatch, capsys):
    """Ctrl+C reaches only the main thread. Every source thread stops at its next message,
    the command says so in one plain line and returns 130, and no run stays 'running'."""
    import _thread
    import threading

    from taste import credentials
    from taste.secrets_store import SecretStore
    from taste.sources.hardcover_auth import Tokens
    from tests.test_runner_parallel import ALL, install, no_sync_threads_left, until_stopped

    monkeypatch.setattr(cli, "load_env", lambda: None)
    profiles.create("default")
    store = SecretStore()  # the data folder is a temp one, and the real keyring is off
    seed = profiles.open_profile("default")
    try:
        settings.set_value(seed, "mal_username", "example_user")
        settings.set_value(seed, "lastfm_username", "example_user")
    finally:
        seed.close()
    store.set("default", "MAL_CLIENT_ID", "fake-mal-client-id")
    store.set("default", "LASTFM_API_KEY", "fake-lastfm-key-0123456789")
    store.set("default", "TMDB_READ_TOKEN", "fake-tmdb-read-token")
    store.set("default", "TMDB_USER_TOKEN", "fake-tmdb-user-token")
    store.set("default", "TMDB_ACCOUNT_ID", "1")
    credentials.save_hardcover(
        "default", store, Tokens("fake-hc-access", "fake-hc-refresh", "2099-01-01 00:00:00")
    )

    barrier = threading.Barrier(len(ALL), timeout=5)  # trips only with every source running
    stopped = {}

    def body(name, thread_conn, out):
        barrier.wait()
        if name == "mal":
            _thread.interrupt_main()
        until_stopped(name, out, stopped)

    install(monkeypatch, body)
    assert cli.main(["sync", "all"]) == 130
    captured = capsys.readouterr()
    assert (
        captured.err.strip() == "Sync stopped. What was saved is kept, and the next sync resumes."
    )
    assert stopped == dict.fromkeys(ALL, "_Stopped")
    assert no_sync_threads_left()
    check = profiles.open_profile("default")
    try:
        left = check.execute("SELECT COUNT(*) FROM sync_runs WHERE status = 'running'").fetchone()
        assert left[0] == 0
    finally:
        check.close()


def test_default_profile_created_on_first_use(capsys):
    assert cli.main(["status"]) == 0
    assert profiles.exists("default")


def test_unknown_profile_is_an_error(capsys):
    assert cli.main(["--profile", "nobody", "status"]) == 2
    assert "No profile named 'nobody'" in capsys.readouterr().err


def test_profiles_create_and_list(capsys):
    assert cli.main(["profiles", "create", "friend", "--name", "A Friend"]) == 0
    assert cli.main(["profiles"]) == 0
    assert "A Friend" in capsys.readouterr().out
    assert cli.main(["--profile", "Bad/Name", "status"]) == 2


def test_legacy_database_is_migrated(capsys):
    legacy = profiles.legacy_db()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    connect(legacy).close()
    assert cli.main(["status"]) == 0
    assert "Moved data/taste.db" in capsys.readouterr().out
    assert not legacy.exists()
    conn = profiles.open_profile("default")
    assert settings.get(conn, "lastfm_capture_scope") == "desktop_only"
    conn.close()


def test_status_ignores_enrichment_runs(tmp_path):
    conn = connect(tmp_path / "enrich.db")
    from taste.sync_log import SyncRun

    SyncRun(conn, "mal", "full").finish("success")
    SyncRun(conn, "mal", "enrich").finish("failed", "MAL HTTP 503")
    lines = "\n".join(cli.status_lines(conn))
    conn.close()
    assert "last success" in lines and "(full," in lines
    assert "enrich" not in lines and "503" not in lines
