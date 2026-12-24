"""Local-time copies of event timestamps, in the profile's time zone.

SQLite has no time zone rules, so Python converts with zoneinfo (which handles
daylight saving) and stores the parts the reports group by. This replaces the
fixed UTC-7 offset from Phase 1, and keeps every SQLite date function out of
the report views.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from taste import settings
from taste.db import from_unix, transaction


def refresh(conn: sqlite3.Connection) -> int:
    """Bring core_event_local_times up to date. Returns how many rows were (re)computed.

    Rows in a different time zone, or whose event time changed, are recomputed.
    Events without an exact time (date-only MAL events) are skipped. Outside a transaction
    it opens its own, so two processes never fill in the same event at once, and a reader
    never sees the old zone's rows gone before the new ones are in.
    """
    tz_name = settings.get(conn, "timezone")
    zone = ZoneInfo(tz_name)  # before anything is deleted: a zone that can't load keeps the rows
    # Look before deleting: a DELETE takes the write lock even when nothing matches, and
    # this runs on every setup, while another process may be syncing.
    stale = (
        "SELECT l.event_id FROM core_event_local_times l JOIN core_behavior_events e "
        "ON e.event_id = l.event_id "
        "WHERE e.occurred_at_unix IS NULL OR e.occurred_at_unix <> l.occurred_at_unix"
    )
    outdated = conn.execute(
        f"SELECT 1 FROM core_event_local_times WHERE tz_name <> ? OR event_id IN ({stale}) LIMIT 1",
        (tz_name,),
    ).fetchone()
    without = (
        "FROM core_behavior_events e WHERE e.occurred_at_unix IS NOT NULL AND NOT EXISTS ("
        "  SELECT 1 FROM core_event_local_times l WHERE l.event_id = e.event_id)"
    )
    if not conn.in_transaction:
        if not outdated and not conn.execute(f"SELECT 1 {without} LIMIT 1").fetchone():
            return 0
        with transaction(conn):
            return refresh(conn)
    if outdated:
        conn.execute(
            f"DELETE FROM core_event_local_times WHERE tz_name <> ? OR event_id IN ({stale})",
            (tz_name,),
        )
    missing = conn.execute(f"SELECT e.event_id, e.occurred_at_unix {without}").fetchall()
    if not missing:
        return 0
    rows = []
    for event_id, unix in missing:
        local = from_unix(unix).astimezone(zone)
        rows.append(
            (
                event_id,
                unix,
                tz_name,
                local.strftime("%Y-%m-%d %H:%M:%S"),
                local.strftime("%Y-%m-%d"),
                local.year,
                local.strftime("%Y-%m"),
                local.hour,
                (local.weekday() + 1) % 7,  # Python: Monday = 0. Reports: Sunday = 0.
            )
        )
    conn.executemany(
        "INSERT INTO core_event_local_times (event_id, occurred_at_unix, tz_name, local_ts, "
        "local_date, local_year, local_month, local_hour, local_weekday_num) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    return len(rows)


# The profile's clock setting ("12h" or "24h"). The desktop app sets it from the profile
# (use_clock) so every time on screen and on Rev's cards reads the same way; the CLI
# and anything else see the 12-hour default.
_clock = {"format": "12h"}


def use_clock(fmt: str) -> None:
    _clock["format"] = "24h" if fmt == "24h" else "12h"


def hour_text(hour: int, short: bool = False) -> str:
    """An hour on its own: "10 PM" or "22:00"; `short` for chart axes: "10p" or "22"."""
    if _clock["format"] == "24h":
        return f"{hour:02d}" if short else f"{hour:02d}:00"
    twelve = hour % 12 or 12
    if short:
        return f"{twelve}{'a' if hour < 12 else 'p'}"
    return f"{twelve} {'AM' if hour < 12 else 'PM'}"


def time_text(hour: int, minute: int, clock_format: str | None = None) -> str:
    """A time of day, using an explicit profile clock or the desktop's current clock."""
    if (clock_format or _clock["format"]) == "24h":
        return f"{hour:02d}:{minute:02d}"
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def describe(utc_text: str, tz_name: str, now: datetime | None = None) -> str:
    """A stored UTC time in plain words, in the profile's time zone.

    "today at 10:52 PM", "yesterday at 9:05 AM", "Oct 1 at 12:05 PM", or
    "Dec 31, 2025" for another year.
    """
    zone = ZoneInfo(tz_name)
    moment = datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    local = moment.astimezone(zone)
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    clock = time_text(local.hour, local.minute)
    day = f"{local.strftime('%b')} {local.day}"
    if local.date() == today:
        return f"today at {clock}"
    if (today - local.date()).days == 1:
        return f"yesterday at {clock}"
    if local.year == today.year:
        return f"{day} at {clock}"
    return f"{day}, {local.year}"
