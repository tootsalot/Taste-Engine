"""The Music report page's numbers, for all time or one year. No Qt.

Plays are the ones that reached Last.fm (never all of my listening; the page says
which capture scope applies), counted on my local day. Hours come from Last.fm track
lengths, looked up for recent months only, so all time often has too few to say.
"""

from __future__ import annotations

import heapq
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from taste import activity, charts, details, local_time, settings

ALBUMS_SHOWN = 60
TRACKS_SHOWN = 10
PEOPLE_SHOWN = 6
PERSON_COVERS = 6
WEEKDAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


@dataclass
class Artist:
    name: str
    plays: int
    albums: list[tuple[str, int, str | None]]  # (album, plays, cover), most played first
    months: list[int]  # plays per month across the span, oldest first


@dataclass
class MusicStats:
    span: str
    years: list[str]
    plays: int
    hours: activity.Hours
    artists: int
    new_artists: int | None  # first played in this year; None for all time
    busiest_hour: int | None
    busiest_day: str | None
    busiest_day_share: float  # of the plays
    newest_year: tuple[str, int] | None  # all time: (the newest year, its new artists)
    albums: list[tuple[str, str, int, str | None]]  # (album, artist, plays, cover)
    tracks: list[tuple[str, str, int]]  # (track, artist, plays)
    by_hour: list[int]  # 24, local time
    by_weekday: list[tuple[str, int]]  # Sunday first
    people: list[Artist] = field(default_factory=list)


def years(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT substr(l.local_date, 1, 4) FROM core_behavior_events e "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' ORDER BY 1 DESC"
    ).fetchall()
    return [r[0] for r in rows]


# Each play's artists, as activity.ARTIST_JOIN joins them: a track with two artists
# counts for both, and a track with none counts for nobody.
ARTISTS_SQL = (
    "SELECT ic.item_id, c.creator_id, c.name FROM core_item_creators ic "
    "JOIN core_creators c ON c.creator_id = ic.creator_id "
    "WHERE ic.role = 'artist' AND ic.source = 'lastfm'"
)
# Every (track, album) pairing activity.top_albums joins, one row per pairing it makes.
ALBUMS_SQL = (
    "SELECT ln.child_item_id, al.item_id, al.title, c.name, img.url FROM core_item_links ln "
    "JOIN core_items al ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
    "JOIN core_item_creators ic ON ic.item_id = al.item_id AND ic.role = 'artist' "
    "JOIN core_creators c ON c.creator_id = ic.creator_id "
    "LEFT JOIN core_item_images img ON img.item_id = al.item_id AND img.kind = 'cover' "
    "WHERE ln.link_type = 'appears_on'"
)
# Track lengths, as activity.music_hours joins them.
LENGTHS_SQL = (
    "SELECT x.item_id, t.duration_ms FROM core_item_external_ids x "
    "LEFT JOIN stg_lastfm_track_info t ON t.track_key = x.external_id "
    "WHERE x.source = 'lastfm' AND x.id_type = 'lastfm_track_key'"
)


def _tuples(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[tuple]:
    """Rows as plain tuples, whatever the connection's row_factory: building a
    sqlite3.Row for each of tens of thousands of rows is a good part of the time."""
    cursor = conn.cursor()
    cursor.row_factory = None
    return cursor.execute(sql, params).fetchall()


def _new_artist_count(first_play: dict, artists_of: dict, start: str, end: str) -> int:
    """How many artists had their first play ever on or after `start`, counting only
    plays before `end`, from each track's first play: activity.new_artists' count. A
    track first played on or after `end` has no play before it, so it's left out."""
    first: dict[tuple[int, str], str] = {}
    for item, day in first_play.items():
        if day >= end:
            continue
        for artist in artists_of.get(item, ()):
            if artist not in first or day < first[artist]:
                first[artist] = day
    return sum(1 for day in first.values() if day >= start)


def _months(conn: sqlite3.Connection, creators: dict, start: str, end: str) -> dict:
    """Plays per month for these artists ({creator id: name}), added up by name like
    activity's GROUP BY c.name: {name: {'YYYY-MM': plays}}. Only their plays are read:
    CROSS JOIN keeps SQLite going from the artists to their plays, not the other way."""
    if not creators:
        return {}
    marks = ",".join("?" for _ in creators)
    months: dict[str, dict[str, int]] = {}
    for creator, month, n in _tuples(
        conn,
        "SELECT ic.creator_id, substr(l.local_date, 1, 7), COUNT(*) FROM core_item_creators ic "
        "CROSS JOIN core_behavior_events e CROSS JOIN core_event_local_times l "
        f"WHERE ic.creator_id IN ({marks}) AND ic.role = 'artist' AND ic.source = 'lastfm' "
        "AND e.item_id = ic.item_id AND e.source = 'lastfm' AND e.event_type = 'play' "
        "AND l.event_id = e.event_id AND l.local_date >= ? AND l.local_date < ? "
        "GROUP BY ic.creator_id, substr(l.local_date, 1, 7)",
        (*creators, start, end),
    ):
        per = months.setdefault(creators[creator], {})
        per[month] = per.get(month, 0) + n
    return months


def _top_tracks(conn: sqlite3.Connection, per_track: dict, artists_of: dict) -> list:
    """activity.top_tracks from counted plays: titles are read only for the tracks that
    could make the list (a tie on plays and artist goes by title)."""
    plays: dict[tuple[int, str], int] = {}
    get = plays.get
    for item, n in per_track.items():
        for _, name in artists_of.get(item, ()):
            plays[(item, name)] = get((item, name), 0) + n
    ranked = list(plays.items())
    if len(ranked) > TRACKS_SHOWN:
        cut = heapq.nsmallest(TRACKS_SHOWN, ranked, key=lambda kv: (-kv[1], kv[0][1]))[-1]
        most, name = cut[1], cut[0][1]
        ranked = [kv for kv in ranked if kv[1] > most or (kv[1] == most and kv[0][1] <= name)]
    items = sorted({item for (item, _), _ in ranked})
    titles: dict[int, str] = {}
    for at in range(0, len(items), 500):
        chunk = tuple(items[at : at + 500])
        marks = ",".join("?" for _ in chunk)
        sql = f"SELECT item_id, title FROM core_items WHERE item_id IN ({marks})"
        titles.update(_tuples(conn, sql, chunk))
    ranked = [kv for kv in ranked if kv[0][0] in titles]  # the old inner join to core_items
    ranked.sort(key=lambda kv: (-kv[1], kv[0][1], titles[kv[0][0]], kv[0][0]))
    return [(titles[item], name, n) for (item, name), n in ranked[:TRACKS_SHOWN]]


def _top_albums(conn: sqlite3.Connection, per_track: dict, n: int) -> list:
    """activity.top_albums from counted plays."""
    plays: dict[tuple, int] = {}
    for row in _tuples(conn, ALBUMS_SQL):
        track_plays = per_track.get(row[0])
        if track_plays:
            key = row[1:]  # (album, title, artist, cover)
            plays[key] = plays.get(key, 0) + track_plays
    # Ties after plays and title go in the order the old GROUP BY made the rows.
    ranked = sorted(
        plays.items(),
        key=lambda kv: (-kv[1], kv[0][1], kv[0][0], kv[0][2], kv[0][3] is not None, kv[0][3] or ""),
    )
    return [(title, artist, p, cover) for (_, title, artist, cover), p in ranked[:n]]


def _hours(conn: sqlite3.Connection, per_track: dict) -> activity.Hours:
    """activity.music_hours from counted plays."""
    counts: dict[int | None, int] = {}
    looked_up = set()
    for item, ms in _tuples(conn, LENGTHS_SQL):
        n = per_track.get(item)
        if n:
            counts[ms] = counts.get(ms, 0) + n
            looked_up.add(item)
    # A track with no lookup at all counts once, with no length (the old LEFT JOIN).
    unknown = sum(n for item, n in per_track.items() if item not in looked_up)
    if unknown:
        counts[None] = counts.get(None, 0) + unknown
    return activity.hours_from_lengths(list(counts.items()))


def _from_week_start(conn: sqlite3.Connection, days: list[tuple[str, int]]) -> list:
    """Sunday first, or Monday first with the "Weeks start on" setting."""
    return days[1:] + days[:1] if settings.get(conn, "week_start") == "monday" else days


def load(
    conn: sqlite3.Connection, span: str = "all", found_years: list[str] | None = None
) -> MusicStats:
    """`found_years`: `years(conn)` when the caller already has it (it reads every play).

    The plays are read twice in full: once counted per track, which most numbers come
    from, and once per hour and weekday. The top artists' months read only their plays.
    The activity functions (one read each) took 100 to 140 ms here on my library; the
    numbers are the same, which tests/test_stats_speed.py checks against them.
    """
    start, end = activity.ALL_TIME if span == "all" else (
        f"{span}-01-01", f"{int(span) + 1}-01-01"
    )  # fmt: skip
    # Plays before the span count too, for each track's first play: who's new needs it.
    per_track: dict[int, int] = {}
    first_play: dict[int, str] = {}
    for item, n, first in _tuples(
        conn,
        "SELECT e.item_id, SUM(CASE WHEN l.local_date >= ? THEN 1 ELSE 0 END), "
        "MIN(l.local_date) FROM core_behavior_events e "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' AND l.local_date < ? "
        "GROUP BY e.item_id",
        (start, end),
    ):
        first_play[item] = first
        if n:
            per_track[item] = n
    artists_of: dict[int, list[tuple[int, str]]] = {}
    for item, creator, name in _tuples(conn, ARTISTS_SQL):
        artists_of.setdefault(item, []).append((creator, name))
    per_artist: dict[tuple[int, str], int] = {}
    artist_get = per_artist.get
    for item, n in per_track.items():
        for artist in artists_of.get(item, ()):
            per_artist[artist] = artist_get(artist, 0) + n
    # activity.top_artists' order: most played, then by name.
    ranked = sorted(per_artist.items(), key=lambda kv: (-kv[1], kv[0][1], kv[0][0]))
    artists = [(name, n) for (_, name), n in ranked]
    by_hour = [0] * 24
    weekdays = [0] * 7  # Sunday first, like local_weekday_num
    # All time without the years: they come from this read too, instead of years()
    # reading every play again. With them (the page passes them), the extra column
    # only costs time.
    year = "substr(l.local_date, 1, 4), " if span == "all" and found_years is None else ""
    seen_years = set()
    for *found, hour, weekday, n in _tuples(
        conn,
        f"SELECT {year}l.local_hour, l.local_weekday_num, COUNT(*) "
        "FROM core_behavior_events e JOIN core_event_local_times l ON l.event_id = e.event_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
        "AND l.local_date >= ? AND l.local_date < ? "
        f"GROUP BY {year}l.local_hour, l.local_weekday_num",
        (start, end),
    ):
        seen_years.update(found)
        by_hour[hour] += n
        weekdays[weekday] += n
    plays = sum(by_hour)
    albums = _top_albums(conn, per_track, ALBUMS_SHOWN * 4)
    top = artists[:PEOPLE_SHOWN]
    names = {name for name, _ in top}
    # Every artist with a top name: two artists can share one, and activity adds them up.
    creators = {creator: name for creator, name in per_artist if name in names}
    months = _months(conn, creators, start, end)
    all_months = sorted({m for per in months.values() for m in per})
    people = [
        Artist(
            name=name,
            plays=count,
            albums=[(a, p, cover) for a, artist, p, cover in albums if artist == name][
                :PERSON_COVERS
            ],
            months=[months.get(name, {}).get(m, 0) for m in all_months],
        )
        for name, count in top
    ]
    busiest_hour = max(range(24), key=lambda h: (by_hour[h], -h)) if any(by_hour) else None
    busiest_day = (
        WEEKDAYS[max(range(7), key=lambda d: (weekdays[d], -d))] if any(weekdays) else None
    )
    if found_years is None:
        found_years = sorted(seen_years, reverse=True) if span == "all" else years(conn)
    new_artists = None if span == "all" else _new_artist_count(first_play, artists_of, start, end)
    newest_year = None
    if span == "all" and found_years:
        year = found_years[0]  # and how many artists were new in it
        bounds = (f"{year}-01-01", f"{int(year) + 1}-01-01")
        newest_year = (year, _new_artist_count(first_play, artists_of, *bounds))
    return MusicStats(
        span=span,
        years=found_years,
        plays=plays,
        hours=_hours(conn, per_track),
        artists=len(artists),
        new_artists=new_artists,
        busiest_hour=busiest_hour,
        busiest_day=busiest_day,
        busiest_day_share=max(weekdays) / plays if plays else 0.0,
        newest_year=newest_year,
        albums=albums[:ALBUMS_SHOWN],
        tracks=_top_tracks(conn, per_track, artists_of),
        by_hour=by_hour,
        by_weekday=_from_week_start(conn, list(zip(WEEKDAYS, weekdays, strict=True))),
        people=people,
    )


# ---------------------------------------------------------------------------
# What is behind a bar (taste.details): the plays a chart's click lists
# ---------------------------------------------------------------------------


def _scope_note(conn: sqlite3.Connection) -> str:
    """Last.fm plays are a sample of my listening, never all of it: every list says so."""
    return f"Last.fm: {settings.lastfm_scope_note(conn)}"


def _play_rows(conn: sqlite3.Connection, found: list[tuple]) -> list[details.Row]:
    """A row per (track, plays) found, in the order given, each with its album cover.
    A row with no artist of its own (grouped by track only) names the track's artists."""
    ids = sorted({row[0] for row in found})
    covers = details.track_covers(conn, ids)
    names = details.track_artists(conn, ids)
    return [
        details.Row(
            title,
            artist if artist is not None else names.get(item, ""),
            f"{plays:,} {'play' if plays == 1 else 'plays'}",
            covers.get(item),
            plays,
            medium="track",
            key=item,
        )
        for item, title, artist, plays in found
    ]


def _plays_details(conn: sqlite3.Connection, title: str, found: list[tuple]) -> details.Details:
    plays = sum(row[3] for row in found)
    # One row per track and artist (a track with two artists is two rows, as it is two
    # plays on the chart): the line counts the tracks themselves.
    tracks = len({(row[0], row[1]) for row in found})
    summary = (
        f"{details.plural(plays, 'play')} across {details.plural(tracks, 'track')}"
        if plays
        else "No plays"
    )
    return details.build(
        title,
        "music",
        _play_rows(conn, found),
        noun="track",
        total=plays,
        summary=summary,
        note=_scope_note(conn),
    )


def period_title(period: str, key: str) -> str:
    """ "Plays in March 2026", "Plays in the week of Dec 28, 2025", "Plays in 2026"."""
    if period == "month":
        return f"Plays in {activity.MONTH_NAMES[int(key[5:7]) - 1]} {key[:4]}"
    if period == "week":
        hover = charts.period_label("week", key)[1]
        return f"Plays in the week of {hover.removeprefix('Week of ')}"
    return f"Plays in {key}"


def plays_in_period(conn: sqlite3.Connection, period: str, key: str) -> details.Details:
    """The plays behind one point of the Plays chart: a week, month, or year of my local
    days, counted exactly as charts.plays_by_period counts it (a track with two artists
    is one row per artist, as it is one play per artist on the chart)."""
    start, end = charts.period_bounds(period, key)
    found = _tuples(
        conn,
        "SELECT track_item_id, track, artist, COUNT(*) AS plays FROM rpt_lastfm_plays_local "
        "WHERE substr(occurred_at_local, 1, 10) >= ? AND substr(occurred_at_local, 1, 10) < ? "
        "GROUP BY track_item_id, track, artist_id, artist "
        "ORDER BY plays DESC, artist, track, track_item_id",
        (start, end),
    )
    return _plays_details(conn, period_title(period, key), found)


def _span_bounds(span: str) -> tuple[str, str]:
    if span == "all":
        return activity.ALL_TIME
    return f"{span}-01-01", f"{int(span) + 1}-01-01"


def _span_words(span: str) -> str:
    return "all time" if span == "all" else f"in {span}"


def _plays_where(conn: sqlite3.Connection, column: str, value: int, span: str) -> list[tuple]:
    """Tracks played with one local hour or weekday, counted as load() counts them."""
    start, end = _span_bounds(span)
    return _tuples(
        conn,
        "SELECT e.item_id, i.title, NULL, COUNT(*) AS plays FROM core_behavior_events e "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "JOIN core_items i ON i.item_id = e.item_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
        f"AND l.local_date >= ? AND l.local_date < ? AND l.{column} = ? "
        "GROUP BY e.item_id, i.title ORDER BY plays DESC, i.title, e.item_id",
        (start, end, value),
    )


def plays_at_hour(conn: sqlite3.Connection, hour: int, span: str = "all") -> details.Details:
    """The tracks played in one hour of my local day, in the span (a Plays by hour bar)."""
    found = _plays_where(conn, "local_hour", hour, span)
    title = f"Plays at {local_time.hour_text(hour)}, {_span_words(span)}"
    return _plays_details(conn, title, found)


def plays_on_weekday(conn: sqlite3.Connection, weekday: int, span: str = "all") -> details.Details:
    """The tracks played on one day of the week (0 is Sunday), in the span (a Plays by day
    of week bar; Monday-first order only moves the bars, never the days)."""
    found = _plays_where(conn, "local_weekday_num", weekday, span)
    title = f"Plays on {WEEKDAYS[weekday]}s, {_span_words(span)}"
    return _plays_details(conn, title, found)


# ---------------------------------------------------------------------------
# The listening calendar: a year of local days, colored by plays
# ---------------------------------------------------------------------------

CALENDAR_LEVELS = 4  # the colors above "no plays": a quarter of my busy days in each


@dataclass(frozen=True)
class Calendar:
    """One year of Last.fm plays per local day, for the Music page's calendar.

    `days` holds only the days that have plays. `last_day` is the end of the year, or
    today for the year still going (a day that hasn't happened yet is not drawn).
    """

    year: str | None  # None: no plays at all
    days: dict[str, int]
    first_day: str
    last_day: str
    monday_first: bool
    steps: tuple[int, ...] = ()  # a day with more plays than steps[i] is in level i + 2

    def __post_init__(self) -> None:
        if not self.steps:
            object.__setattr__(self, "steps", level_steps(list(self.days.values())))

    @property
    def total(self) -> int:
        return sum(self.days.values())

    def level(self, plays: int) -> int:
        """0 for no plays, else 1 to CALENDAR_LEVELS: where this day falls among my busy days."""
        if plays <= 0:
            return 0
        return 1 + sum(1 for step in self.steps if plays > step)

    def grid(self) -> list[list[str | None]]:
        """Weeks as columns of seven days, the first row being the week's first day (Sunday,
        or Monday with "Weeks start on"), up to the week `last_day` is in. A day outside the year
        is None."""
        if self.year is None:
            return []
        first, last = date.fromisoformat(self.first_day), date.fromisoformat(self.last_day)
        start = charts.week_start(first, self.monday_first)
        weeks = []
        while start <= last:
            week = []
            for n in range(7):
                day = start + timedelta(n)
                week.append(day.isoformat() if first <= day <= last else None)
            weeks.append(week)
            start += timedelta(7)
        return weeks


def level_steps(counts: list[int]) -> tuple[int, ...]:
    """Where the color changes, from the quartiles of the days that have plays (nearest
    rank), so a few enormous days can't push every ordinary day into the faintest color."""
    busy = sorted(c for c in counts if c > 0)
    if not busy:
        return ()
    marks = (math.ceil(k * len(busy) / CALENDAR_LEVELS) - 1 for k in range(1, CALENDAR_LEVELS))
    return tuple(sorted({busy[i] for i in marks}))


def calendar_year(span: str, found_years: list[str]) -> str | None:
    """The year the calendar shows: the page's year, or for All time the newest with plays."""
    if span != "all":
        return span
    return found_years[0] if found_years else None


def calendar(conn: sqlite3.Connection, year: str | None, now: datetime | None = None) -> Calendar:
    """Plays per local day in `year`, read once. `now` (timezone-aware) ends the current
    year at today."""
    monday = settings.get(conn, "week_start") == "monday"
    if year is None:
        return Calendar(None, {}, "", "", monday)
    first, last = f"{year}-01-01", f"{year}-12-31"
    if now is not None:
        today = activity.today(conn, now).isoformat()
        if first <= today < last:
            last = today
    days = dict(
        _tuples(
            conn,
            "SELECT l.local_date, COUNT(*) FROM core_behavior_events e "
            "JOIN core_event_local_times l ON l.event_id = e.event_id "
            "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
            "AND l.local_date >= ? AND l.local_date <= ? GROUP BY l.local_date",
            (first, f"{year}-12-31"),
        )
    )
    return Calendar(year, days, first, last, monday)


def day_tip(day: str, plays: int) -> str:
    """ "Wed, Mar 4 2026 · 37 plays": a day of the calendar, in words."""
    count = "no plays" if not plays else f"{plays:,} {'play' if plays == 1 else 'plays'}"
    return f"{day_name(day)} · {count}"


def day_name(day: str) -> str:
    """ "Wed, Mar 4 2026"."""
    when = date.fromisoformat(day)
    weekday = WEEKDAYS[(when.weekday() + 1) % 7][:3]
    return f"{weekday}, {charts.MONTH_NAMES[when.month - 1]} {when.day} {when.year}"


def plays_on_day(conn: sqlite3.Connection, day: str) -> details.Details:
    """The tracks played on one local day (a calendar cell), one row per track, so the
    rows add up to the cell's count."""
    found = _tuples(
        conn,
        "SELECT e.item_id, i.title, NULL, COUNT(*) AS plays FROM core_behavior_events e "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "JOIN core_items i ON i.item_id = e.item_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' AND l.local_date = ? "
        "GROUP BY e.item_id, i.title ORDER BY plays DESC, i.title, e.item_id",
        (day,),
    )
    return _plays_details(conn, f"Plays on {day_name(day)}", found)
