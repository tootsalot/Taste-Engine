from taste import settings
from tests.test_reports import add_play

# 2026-03-08 09:30 UTC is just after the US DST switch (2 AM local in Denver).
AFTER_DST = 1772962200
# 2026-03-08 08:30 UTC is just before it.
BEFORE_DST = 1772958600


def local_rows(conn):
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT l.local_ts, l.local_hour, l.tz_name FROM core_event_local_times l "
            "JOIN core_behavior_events e ON e.event_id = l.event_id ORDER BY e.occurred_at_unix"
        )
    ]


def test_phoenix_has_no_dst(conn):
    add_play(conn, BEFORE_DST)
    add_play(conn, AFTER_DST, track="Later")
    assert local_rows(conn) == [
        ("2026-03-08 01:30:00", 1, "America/Phoenix"),
        ("2026-03-08 02:30:00", 2, "America/Phoenix"),
    ]


def test_denver_handles_dst_and_setting_change_rebuilds(conn):
    add_play(conn, BEFORE_DST)
    add_play(conn, AFTER_DST, track="Later")
    settings.set_value(conn, "timezone", "America/Denver")
    # Clocks jump from 02:00 to 03:00, so one real hour apart shows as two local hours.
    assert local_rows(conn) == [
        ("2026-03-08 01:30:00", 1, "America/Denver"),
        ("2026-03-08 03:30:00", 3, "America/Denver"),
    ]
    hours = dict(conn.execute("SELECT local_hour, plays FROM rpt_lastfm_by_hour").fetchall())
    assert hours[1] == 1 and hours[3] == 1 and hours[2] == 0


def test_deleted_events_drop_their_local_rows(conn):
    add_play(conn, AFTER_DST)
    conn.execute("DELETE FROM core_behavior_events")
    assert conn.execute("SELECT COUNT(*) FROM core_event_local_times").fetchone()[0] == 0


def test_the_clock_reads_12_or_24_hour(monkeypatch):
    from datetime import datetime, timezone

    from taste import local_time

    monkeypatch.setattr(local_time, "_clock", {"format": "12h"})
    assert local_time.hour_text(22) == "10 PM" and local_time.hour_text(0, short=True) == "12a"
    assert local_time.time_text(22, 52) == "10:52 PM"
    local_time.use_clock("24h")
    assert local_time.hour_text(22) == "22:00" and local_time.hour_text(7, short=True) == "07"
    assert local_time.time_text(9, 5) == "09:05"
    now = datetime(2026, 10, 16, 6, 30, tzinfo=timezone.utc)
    assert local_time.describe("2026-10-16 05:52:00", "America/Phoenix", now) == "today at 22:52"
    local_time.use_clock("nonsense")  # anything else reads as 12-hour
    assert local_time.time_text(22, 52) == "10:52 PM"


def test_an_unknown_stored_time_zone_falls_back_without_losing_rows(conn, monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError

    import pytest

    from taste import local_time

    add_play(conn, AFTER_DST)
    conn.execute("UPDATE app_settings SET setting_value = 'Mars/Olympus_Mons' "
                 "WHERE setting_key = 'timezone'")  # fmt: skip
    local_time.refresh(conn)  # reads as the default zone
    assert local_rows(conn) == [("2026-03-08 02:30:00", 2, "America/Phoenix")]

    # Even a zone that can't be loaded never deletes the rows before failing.
    monkeypatch.setattr(local_time.settings, "get", lambda conn, key: "Mars/Olympus_Mons")
    with pytest.raises(ZoneInfoNotFoundError):
        local_time.refresh(conn)
    assert local_rows(conn) == [("2026-03-08 02:30:00", 2, "America/Phoenix")]


def test_refresh_with_nothing_to_do_needs_no_write_lock(tmp_path):
    from taste import db, local_time

    path = tmp_path / "taste.db"
    conn = db.connect(path)
    add_play(conn, AFTER_DST)
    holder = db.connect(path, setup=False)
    holder.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        assert local_time.refresh(conn) == 0
    finally:
        holder.execute("ROLLBACK")
        holder.close()
        conn.close()
