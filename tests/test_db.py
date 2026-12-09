import sqlite3
import threading

import pytest

from taste import db, settings
from taste.sync_log import INTERRUPTED_MESSAGE, SyncRun


def test_schema_is_idempotent(tmp_path):
    path = tmp_path / "taste.db"
    db.connect(path).close()
    conn = db.connect(path)  # second run must not fail or duplicate seed rows
    sources = [r["source"] for r in conn.execute("SELECT source FROM core_sources ORDER BY 1")]
    assert sources == ["deezer", "hardcover", "lastfm", "mal", "tmdb"]


def test_lastfm_scope_follows_profile_setting(conn):
    row = conn.execute(
        "SELECT default_capture_scope, scope_note FROM core_sources WHERE source = 'lastfm'"
    ).fetchone()
    assert row["default_capture_scope"] == "unknown"
    assert "Capture scope not set" in row["scope_note"]

    settings.set_value(conn, "lastfm_capture_scope", "desktop_only")
    row = conn.execute(
        "SELECT default_capture_scope, scope_note FROM core_sources WHERE source = 'lastfm'"
    ).fetchone()
    assert row["default_capture_scope"] == "desktop_only"
    assert "Desktop listening only" in row["scope_note"]

    settings.set_value(conn, "lastfm_scope_note", "My own note.")
    assert (
        conn.execute("SELECT scope_note FROM core_sources WHERE source = 'lastfm'").fetchone()[0]
        == "My own note."
    )


def test_scope_note_survives_reconnect(tmp_path):
    path = tmp_path / "taste.db"
    conn = db.connect(path)
    settings.set_value(conn, "lastfm_scope_note", "Custom.")
    conn.close()
    conn = db.connect(path)  # schema.sql re-runs and must not overwrite the note
    assert (
        conn.execute("SELECT scope_note FROM core_sources WHERE source = 'lastfm'").fetchone()[0]
        == "Custom."
    )


def test_stale_running_row_is_marked_failed(conn):
    first = SyncRun(conn, "mal", "full")  # never finished, like a killed process
    conn.execute(
        "UPDATE sync_runs SET started_at = '2026-01-01 00:00:00' WHERE sync_run_id = ?",
        (first.run_id,),
    )
    SyncRun(conn, "mal", "full")
    row = conn.execute(
        "SELECT status, error_message FROM sync_runs WHERE sync_run_id = ?", (first.run_id,)
    ).fetchone()
    assert row["status"] == "failed"
    assert row["error_message"] == INTERRUPTED_MESSAGE


def test_a_run_still_going_elsewhere_is_left_alone(conn):
    """The CLI and the app at once: a sync starting must not mark the other's live run
    as interrupted. Only a run that started longer ago than any sync takes is."""
    other = SyncRun(conn, "lastfm", "enrich")  # running right now, in another process
    SyncRun(conn, "lastfm", "incremental")
    status = conn.execute(
        "SELECT status FROM sync_runs WHERE sync_run_id = ?", (other.run_id,)
    ).fetchone()[0]
    assert status == "running"


def test_transaction_rolls_back(conn):
    try:
        with db.transaction(conn):
            SyncRun(conn, "mal", "full")
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 0


def test_time_helpers():
    assert db.iso_to_utc("2025-03-14T08:54:27+00:00") == "2025-03-14 08:54:27"
    assert db.iso_to_utc("2025-03-14T01:54:27-07:00") == "2025-03-14 08:54:27"
    assert db.unix_to_utc(0) == "1970-01-01 00:00:00"


def test_views_never_vanish_while_another_connection_sets_up(tmp_path):
    import threading

    from taste import db

    path = tmp_path / "race.db"
    db.connect(path).close()
    errors = []
    stop = threading.Event()

    def reapply():
        conn = db.connect(path, setup=False)
        try:
            while not stop.is_set():
                db.apply_schema(conn)
        finally:
            conn.close()

    worker = threading.Thread(target=reapply)
    worker.start()
    reader = db.connect(path, setup=False)
    try:
        for _ in range(300):
            try:
                reader.execute("SELECT COUNT(*) FROM rpt_lastfm_by_hour").fetchone()
            except Exception as exc:
                errors.append(str(exc))
    finally:
        stop.set()
        worker.join()
        reader.close()
    assert errors == []


def test_setting_the_same_image_again_writes_nothing(conn):
    from taste import core

    item = core.upsert_item(
        conn, source="mal", id_type="mal_anime_id", external_id="1", media_type="anime", title="T"
    )
    core.set_item_image(conn, item, "mal", "poster", "https://cdn.myanimelist.net/a.jpg")
    before = conn.total_changes
    core.set_item_image(conn, item, "mal", "poster", "https://cdn.myanimelist.net/a.jpg")
    assert conn.total_changes == before
    core.set_item_image(conn, item, "mal", "poster", "https://cdn.myanimelist.net/b.jpg")
    assert conn.total_changes == before + 1
    url = conn.execute("SELECT url FROM core_item_images WHERE item_id = ?", (item,)).fetchone()
    assert url[0] == "https://cdn.myanimelist.net/b.jpg"


def test_a_transaction_sqlite_already_rolled_back_keeps_the_real_error(conn):
    """On a full disk or an I/O error SQLite rolls back by itself; the extra ROLLBACK then
    failed with "no transaction is active" and hid what really went wrong."""
    import pytest

    from taste.db import transaction

    class DiskFull(Exception):
        pass

    with pytest.raises(DiskFull), transaction(conn):
        conn.execute("ROLLBACK")  # what SQLite does by itself on those errors
        raise DiskFull
    assert not conn.in_transaction


PLAYS = 400  # enough rows for the counts to mean something, few enough to insert at once


def test_the_planner_gets_row_counts_for_plays_on_any_sqlite(conn):
    """With no counts SQLite read every play ever synced to answer for one month. The
    counts must be there on any SQLite. Which index a query then starts from is SQLite's
    choice and differs by version, so it isn't asserted: 4.0.1's release failed on
    Linux because this test did, where 3.45 had the counts and still read the plays first."""
    conn.execute(
        "INSERT INTO core_items (item_id, source, media_type, title, created_at, updated_at) "
        "VALUES (1, 'lastfm', 'track', 'Example Track', '2026-01-01 00:00:00', "
        "'2026-01-01 00:00:00')"
    )
    with db.transaction(conn):
        for event in range(1, PLAYS + 1):
            day = f"2026-{1 + event % 12:02d}-{1 + event % 28:02d}"
            conn.execute(
                "INSERT INTO core_behavior_events (event_id, item_id, source, event_type, "
                "occurred_at_utc, occurred_at_unix, time_precision, time_basis, capture_scope, "
                "source_event_key) VALUES (?, 1, 'lastfm', 'play', ?, ?, 'second', 'source', "
                "'all', ?)",
                (event, f"{day} 12:00:00", event, str(event)),
            )
            conn.execute(
                "INSERT INTO core_event_local_times (event_id, occurred_at_unix, tz_name, "
                "local_ts, local_date, local_year, local_month, local_hour, local_weekday_num) "
                "VALUES (?, ?, 'UTC', ?, ?, 2026, ?, 12, 1)",
                (event, event, f"{day} 12:00:00", day, day[:7]),
            )
    db.optimize(conn)
    counts = "SELECT tbl, idx, stat FROM sqlite_stat1 ORDER BY tbl, idx"
    counted = [tuple(row) for row in conn.execute(counts)]
    stats = {idx: stat for _, idx, stat in counted}
    # The first number is the rows in the index: every play, so a span of dates is
    # known to be a small part of them.
    assert stats["ix_core_event_local_times_date"].split()[0] == str(PLAYS)
    assert "core_behavior_events" in {tbl for tbl, _, _ in counted}
    db.optimize(conn)  # again with nothing changed: the same counts
    assert [tuple(row) for row in conn.execute(counts)] == counted


def test_the_counts_for_plays_do_not_say_one_source_has_only_a_thousand_of_them(conn):
    """A sample of the first ANALYSIS_LIMIT entries of the (source, key) index reads as
    "one source holds about 1,000 events", whatever it holds. With a long Last.fm history
    SQLite then drove every period query from the events (all of them) instead of the
    date index: a year of plays took 2.4 s on 150,000 plays, 0.25 s with true counts."""
    conn.execute(
        "INSERT INTO core_items (item_id, source, media_type, title, created_at, updated_at) "
        "VALUES (1, 'lastfm', 'track', 'Example Track', '2026-01-01 00:00:00', "
        "'2026-01-01 00:00:00')"
    )
    plays = db.ANALYSIS_LIMIT * 3
    with db.transaction(conn):
        conn.executemany(
            "INSERT INTO core_behavior_events (event_id, item_id, source, event_type, "
            "occurred_at_utc, occurred_at_unix, time_precision, time_basis, capture_scope, "
            "source_event_key) VALUES (?, 1, 'lastfm', 'play', '2026-01-01 12:00:00', ?, "
            "'second', 'source', 'all', ?)",
            [(event, event, str(event)) for event in range(1, plays + 1)],
        )
    db.optimize(conn)
    stat = conn.execute(
        "SELECT stat FROM sqlite_stat1 WHERE tbl = 'core_behavior_events' "
        "AND idx = 'sqlite_autoindex_core_behavior_events_1'"
    ).fetchone()[0]
    assert stat.split()[:2] == [str(plays), str(plays)]


def test_connect_sets_busy_timeout(tmp_path):
    first = db.connect(tmp_path / "a.db")
    assert first.execute("PRAGMA busy_timeout").fetchone()[0] == 10_000
    first.close()
    second = db.connect(tmp_path / "b.db", busy_timeout_ms=db.SYNC_BUSY_TIMEOUT_MS)
    assert second.execute("PRAGMA busy_timeout").fetchone()[0] == 300_000
    second.close()
    third = db.connect(tmp_path / "c.db", busy_timeout_ms=2_500)
    assert third.execute("PRAGMA busy_timeout").fetchone()[0] == 2_500
    third.close()


def test_transaction_takes_the_write_lock_at_once(tmp_path):
    path = tmp_path / "taste.db"
    first = db.connect(path)
    other = db.connect(path, setup=False, busy_timeout_ms=0)
    try:
        # Nothing has been written yet, but the lock is already held.
        with db.transaction(first), pytest.raises(sqlite3.OperationalError):
            other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")  # free again once the first one commits
        other.execute("ROLLBACK")
    finally:
        first.close()
        other.close()


def test_two_threads_writing_both_finish(tmp_path):
    path = tmp_path / "taste.db"
    db.connect(path).close()
    errors = []

    def write(prefix):
        conn = db.connect(path, setup=False, busy_timeout_ms=db.SYNC_BUSY_TIMEOUT_MS)
        try:
            for i in range(200):
                with db.transaction(conn):
                    # Read first, then write: with a deferred BEGIN this is the pattern
                    # that fails at once when the other thread wrote in between.
                    conn.execute("SELECT COUNT(*) FROM app_state").fetchone()
                    conn.execute(
                        "INSERT INTO app_state (state_key, state_value, updated_at) "
                        "VALUES (?, ?, ?)",
                        (f"{prefix}{i}", "x", "2026-01-01 00:00:00"),
                    )
        except Exception as exc:  # the test reports whatever went wrong
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=write, args=(p,)) for p in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    check = db.connect(path, setup=False)
    rows = check.execute(  # the setup's own markers aren't the threads' rows
        "SELECT COUNT(*) FROM app_state WHERE state_key NOT LIKE 'dashboard_card_%' "
        "AND state_key != 'rec_models_auto'"
    ).fetchone()[0]
    assert rows == 400
    check.close()


def test_a_finished_success_is_never_overwritten_by_a_later_failure(conn):
    """A source finishes as success and then its summary message raises (another source
    stopped the sync). The data was committed, so the row must stay success."""
    run = SyncRun(conn, "mal", "full")
    run.finish("success")
    run.finish("failed", "stopped because another source stopped the sync")
    row = conn.execute(
        "SELECT status, error_message FROM sync_runs WHERE sync_run_id = ?", (run.run_id,)
    ).fetchone()
    assert row["status"] == "success"
    assert row["error_message"] is None


def test_opening_a_set_up_profile_writes_nothing(tmp_path):
    """The app and the CLI open profiles while a sync writes. A second open must not need
    the write lock: with another connection holding it, the open still succeeds at once."""
    path = tmp_path / "taste.db"
    db.connect(path).close()
    holder = db.connect(path, setup=False)
    holder.execute("BEGIN IMMEDIATE")
    try:
        again = db.connect(path, busy_timeout_ms=0)
        assert again.execute("SELECT COUNT(*) FROM rpt_lastfm_by_hour").fetchone() is not None
        again.close()
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_a_changed_schema_or_registry_sets_up_again(tmp_path, monkeypatch):
    path = tmp_path / "taste.db"
    db.connect(path).close()
    conn = db.connect(path, setup=False)
    conn.execute("DELETE FROM app_settings WHERE setting_key = 'timezone'")
    conn.close()
    conn = db.connect(path)  # nothing changed in the code or schema: setup is skipped
    setting = "SELECT 1 FROM app_settings WHERE setting_key = 'timezone'"
    assert conn.execute(setting).fetchone() is None
    conn.close()
    view = "SELECT 1 FROM sqlite_master WHERE name = 'rpt_lastfm_by_hour'"

    extra = settings.Setting("example_new_setting", "Example", "int", 7, "Made up.", group="Recaps")
    monkeypatch.setattr(settings, "SETTINGS", [*settings.SETTINGS, extra])
    monkeypatch.setitem(settings.BY_KEY, extra.key, extra)
    conn = db.connect(path)  # the registry changed: the full setup runs once
    assert conn.execute(view).fetchone()
    assert conn.execute(setting).fetchone()
    assert settings.get(conn, "example_new_setting") == 7
    conn.close()


def test_an_older_build_rebuilding_its_views_sets_up_again(tmp_path):
    """A build from before the setup stamp never writes user_version but drops and
    creates its own views on every open. The next open of this build must notice."""
    path = tmp_path / "taste.db"
    db.connect(path).close()
    old = db.connect(path, setup=False)
    old.execute("DROP VIEW rpt_lastfm_by_hour")
    old.execute("CREATE VIEW rpt_lastfm_by_hour AS SELECT 1 AS example_old_column")
    old.close()
    conn = db.connect(path)
    columns = [r[1] for r in conn.execute("PRAGMA table_info(rpt_lastfm_by_hour)")]
    assert "example_old_column" not in columns
    conn.close()


def test_a_set_up_profile_stays_set_up_after_a_sync_optimizes_it(tmp_path):
    path = tmp_path / "taste.db"
    db.connect(path).close()
    conn = db.connect(path, setup=False)
    conn.execute(
        "INSERT INTO app_state (state_key, state_value, updated_at) "
        "VALUES ('example', 'x', '2026-01-01 00:00:00')"
    )
    db.optimize(conn)
    assert db.is_set_up(conn)
    conn.close()


def test_a_column_another_process_added_meanwhile_is_not_an_error(conn):
    """Two processes upgrading at once both see a column missing; the second ALTER fails
    with "duplicate column name". That column is there, so the open goes on."""

    class StaleColumns:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA table_info"):
                return iter(())  # read before the other process added every column
            return self.real.execute(sql, *args)

    assert db._add_missing_columns(StaleColumns(conn)) == set()


def test_a_failed_commit_rolls_back(tmp_path):
    """COMMIT itself can fail (a deferred foreign key, a full disk). The transaction must
    not stay open, or every later write on the connection joins it."""
    path = tmp_path / "taste.db"
    conn = db.connect(path)
    conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER "
        "REFERENCES parent (id) DEFERRABLE INITIALLY DEFERRED)"
    )
    with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
        conn.execute("INSERT INTO child (id, parent_id) VALUES (1, 99)")
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0
    conn.close()


def test_opening_an_existing_database_never_creates_a_missing_one(tmp_path):
    """A background job checked that the profile was there, the profile was deleted, and
    the job's connect made an empty file in its place (a flaky TMDB sign-in test showed
    it). Connections to a database that should exist now fail instead."""
    gone = tmp_path / "profiles" / "gone.db"
    with pytest.raises(FileNotFoundError):
        db.connect(gone, setup=False)
    with pytest.raises(FileNotFoundError):
        db.connect(gone, create=False)
    assert not gone.exists() and not gone.parent.exists()
    made = db.connect(gone)  # setup, as creating a profile does, still makes it
    made.close()
    assert gone.is_file()
    again = db.connect(gone, setup=False)
    assert again.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    again.close()


def test_a_setup_that_fails_closes_its_connection(tmp_path, monkeypatch):
    """Left open, the connection lived on in the traceback, and on Windows its file
    couldn't be deleted (a failed restore left its staging copy behind)."""
    opened = []
    real_connect = sqlite3.connect

    def recording(*args, **kwargs):
        opened.append(real_connect(*args, **kwargs))
        return opened[-1]

    def broken(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db.sqlite3, "connect", recording)
    monkeypatch.setattr(db, "apply_schema", broken)
    with pytest.raises(sqlite3.OperationalError):
        db.connect(tmp_path / "example.db")
    with pytest.raises(sqlite3.ProgrammingError):  # "Cannot operate on a closed database."
        opened[0].execute("SELECT 1")


def test_unix_times_convert_without_asking_the_os():
    """datetime.fromtimestamp raises OSError on Windows past the year 3000, and a play's
    time is allowed up to 9999 (the last time the text format holds)."""
    assert db.unix_to_utc(253402300799) == "9999-12-31 23:59:59"
    assert db.unix_to_utc(32535215999 + 1) == "3001-01-01 00:00:00"
    assert db.from_unix(1_700_000_000).tzinfo is not None
