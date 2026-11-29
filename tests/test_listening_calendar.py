"""The Music page's listening calendar: the numbers (musicstats.calendar) and the pop-up
behind a day. Made-up plays through the real Last.fm sync (the same library as
tests/test_details.py, in Phoenix time)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from taste import musicstats, settings
from tests.test_details import world  # noqa: F401 (the made-up library)
from tests.test_recap import OCT_14


def plays_per_local_day(conn) -> dict[str, int]:
    """The expected counts, worked out from the plays' own timestamps, not from the
    local-time table the calendar reads."""
    zone = ZoneInfo(settings.get(conn, "timezone"))
    found: dict[str, int] = {}
    for (unix,) in conn.execute(
        "SELECT occurred_at_unix FROM core_behavior_events "
        "WHERE source = 'lastfm' AND event_type = 'play'"
    ):
        day = datetime.fromtimestamp(unix, zone).date().isoformat()
        found[day] = found.get(day, 0) + 1
    return found


def test_the_calendar_counts_plays_on_each_local_day(world):  # noqa: F811
    expected = {d: n for d, n in plays_per_local_day(world).items() if d.startswith("2026")}
    cal = musicstats.calendar(world, "2026")
    assert cal.year == "2026"
    assert cal.days == expected
    assert cal.days["2026-09-30"] == 2  # 10 PM in Phoenix is already Oct 1 in UTC
    assert "2026-10-01" in cal.days and cal.days["2026-10-01"] == 1
    assert cal.total == musicstats.load(world, "2026").plays == 7
    assert musicstats.calendar(world, "2025").days == {"2025-12-31": 1}


def test_all_time_shows_the_latest_year_with_plays(world):  # noqa: F811
    years = musicstats.years(world)
    assert musicstats.calendar_year("all", years) == "2026"
    assert musicstats.calendar_year("2025", years) == "2025"
    assert musicstats.calendar_year("all", []) is None
    assert musicstats.calendar(world, musicstats.calendar_year("all", years)).year == "2026"


def test_a_library_with_no_plays_has_an_empty_calendar(conn):
    cal = musicstats.calendar(conn, None)
    assert cal.year is None and cal.days == {} and cal.total == 0 and cal.grid() == []


def test_the_current_year_ends_today(world):  # noqa: F811
    cal = musicstats.calendar(world, "2026", now=OCT_14)
    assert cal.last_day == "2026-10-14"
    assert musicstats.calendar(world, "2026").last_day == "2026-12-31"
    assert musicstats.calendar(world, "2025", now=OCT_14).last_day == "2025-12-31"


@pytest.mark.parametrize("monday", [False, True])
def test_the_grid_has_every_day_once_with_weeks_starting_on_the_setting(world, monday):  # noqa: F811
    settings.set_value(world, "week_start", "monday" if monday else "sunday")
    cal = musicstats.calendar(world, "2026")
    grid = cal.grid()
    assert cal.monday_first is monday
    assert all(len(week) == 7 for week in grid)
    days = [day for week in grid for day in week if day]
    assert days == [(date(2026, 1, 1) + timedelta(n)).isoformat() for n in range(365)]
    for week in grid:
        for row, day in enumerate(week):
            if day:
                # Row 0 is the first day of the week the setting names.
                assert (date.fromisoformat(day).weekday() + (0 if monday else 1)) % 7 == row
    assert len(grid) in (53, 54)  # a whole year's weeks


def test_days_after_the_last_day_are_left_off_the_grid(world):  # noqa: F811
    cal = musicstats.calendar(world, "2026", now=OCT_14)
    days = [day for week in cal.grid() for day in week if day]
    assert days[-1] == "2026-10-14" and len(days) == 287
    assert "2026-10-14" in cal.grid()[-1]  # no empty weeks after today


def test_levels_come_from_quantiles_so_a_few_huge_days_do_not_wash_out_the_rest():
    counts = {f"2026-01-{d:02d}": d for d in range(1, 29)}
    counts["2026-02-01"] = 9000
    cal = musicstats.Calendar("2026", counts, "2026-01-01", "2026-12-31", False)
    assert cal.level(0) == 0
    assert cal.level(1) == 1 and cal.level(9000) == 4
    assert len({cal.level(n) for n in range(1, 29)}) >= 3  # the small days still tell apart
    assert list(cal.steps) == sorted(cal.steps)


def test_a_calendar_of_equal_days_has_a_single_level():
    counts = {f"2026-03-{d:02d}": 5 for d in range(1, 10)}
    cal = musicstats.Calendar("2026", counts, "2026-01-01", "2026-12-31", False)
    assert cal.level(5) == 1 and cal.level(0) == 0


def test_a_day_reads_as_a_weekday_date_and_count():
    assert musicstats.day_tip("2026-03-04", 37) == "Wed, Mar 4 2026 · 37 plays"
    assert musicstats.day_tip("2026-03-04", 1) == "Wed, Mar 4 2026 · 1 play"
    assert musicstats.day_tip("2026-03-04", 0) == "Wed, Mar 4 2026 · no plays"
    assert musicstats.day_tip("2026-10-01", 2000) == "Thu, Oct 1 2026 · 2,000 plays"


def test_every_day_of_the_calendar_lists_exactly_its_plays(world):  # noqa: F811
    cal = musicstats.calendar(world, "2026")
    assert cal.days
    for day, on_chart in cal.days.items():
        found = musicstats.plays_on_day(world, day)
        assert found.total == on_chart, day
        assert sum(row.count for row in found.rows) == on_chart
        assert found.kind == "music" and found.note.startswith("Last.fm: ")
    sept = musicstats.plays_on_day(world, "2026-09-30")
    assert sept.title == "Plays on Wed, Sep 30 2026"
    assert [r.title for r in sept.rows] == ["Song A"] and sept.rows[0].value == "2 plays"
    assert sept.rows[0].subtitle == "Example Band" and sept.rows[0].art
    assert musicstats.plays_on_day(world, "2026-01-01").total == 0


def test_the_week_start_never_changes_what_a_day_holds(world):  # noqa: F811
    before = musicstats.calendar(world, "2026").days
    settings.set_value(world, "week_start", "monday")
    assert musicstats.calendar(world, "2026").days == before


def test_the_calendar_reads_the_plays_once(world):  # noqa: F811
    seen = []
    world.set_trace_callback(seen.append)
    musicstats.calendar(world, "2026", now=OCT_14)
    world.set_trace_callback(None)
    reads = [s for s in seen if "core_behavior_events" in s and s.lstrip().startswith("SELECT")]
    assert len(reads) == 1
