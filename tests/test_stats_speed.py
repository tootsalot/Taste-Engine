"""musicstats.load and persona.load read the plays fewer times and give the same answers.

Both used to read every play in the span many times over (musicstats nine times,
persona's hours view three). The old versions are kept below as references, built
from the activity functions they called, and the new ones must match them exactly on
the made-up library (tests/fill_world.py) and on the small recap world, for all time
and every year, with track lengths, a track with two artists, and a track on two albums.
"""

from datetime import date

import pytest

from taste import activity, musicstats, persona, settings
from tests.test_fill import make_library
from tests.test_recap import OCT_14, world  # noqa: F401 (the shared made-up world)


def reference_albums(conn, n, start="0000-01-01", end="9999-12-31"):
    """activity.top_albums with every tie broken in SQL. The activity query
    leaves full ties to the sorter (older SQLite orders them differently), so comparing
    against it would depend on the SQLite in use."""
    rows = conn.execute(
        "WITH per_track AS (SELECT e.item_id, COUNT(*) AS plays FROM core_behavior_events e "
        "  JOIN core_event_local_times l ON l.event_id = e.event_id "
        "  WHERE e.source = 'lastfm' AND e.event_type = 'play' "
        "  AND l.local_date >= ? AND l.local_date < ? GROUP BY e.item_id) "
        "SELECT al.title, c.name, SUM(t.plays) AS plays, img.url FROM per_track t "
        "JOIN core_item_links ln ON ln.child_item_id = t.item_id AND ln.link_type = 'appears_on' "
        "JOIN core_items al ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
        "JOIN core_item_creators ic ON ic.item_id = al.item_id AND ic.role = 'artist' "
        "JOIN core_creators c ON c.creator_id = ic.creator_id "
        "LEFT JOIN core_item_images img ON img.item_id = al.item_id AND img.kind = 'cover' "
        "GROUP BY al.item_id, al.title, c.name, img.url "
        "ORDER BY plays DESC, al.title, al.item_id, c.name, img.url IS NOT NULL, img.url "
        "LIMIT ?",
        (start, end, n),
    ).fetchall()
    return [tuple(r) for r in rows]


def reference_music(conn, span="all", found_years=None):
    """musicstats.load as it was before 2026-11-26."""
    start, end = activity.ALL_TIME if span == "all" else (
        f"{span}-01-01", f"{int(span) + 1}-01-01"
    )  # fmt: skip
    plays = activity.play_count(conn, start, end)
    artists = activity.top_artists(conn, start, end, n=1_000_000)
    by_hour = activity.plays_by_hour(conn, start, end)
    weekdays = [0] * 7
    for day, count in activity.plays_by_day(conn, start, end).items():
        weekdays[(date.fromisoformat(day).weekday() + 1) % 7] += count
    albums = reference_albums(conn, musicstats.ALBUMS_SHOWN * 4, start, end)
    top = artists[: musicstats.PEOPLE_SHOWN]
    names = [name for name, _ in top]
    months: dict = {}
    if names:
        marks = ",".join("?" for _ in names)
        for name, month, n in conn.execute(
            "SELECT c.name, substr(l.local_date, 1, 7), COUNT(*) FROM core_behavior_events e "
            "JOIN core_event_local_times l ON l.event_id = e.event_id "
            f"{activity.ARTIST_JOIN}"
            "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
            f"AND l.local_date >= ? AND l.local_date < ? AND c.name IN ({marks}) "
            "GROUP BY c.name, substr(l.local_date, 1, 7)",
            (start, end, *names),
        ):
            months.setdefault(name, {})[month] = n
    all_months = sorted({m for per in months.values() for m in per})
    people = [
        musicstats.Artist(
            name=name,
            plays=count,
            albums=[(a, p, c) for a, artist, p, c in albums if artist == name][
                : musicstats.PERSON_COVERS
            ],
            months=[months.get(name, {}).get(m, 0) for m in all_months],
        )
        for name, count in top
    ]
    busiest_hour = max(range(24), key=lambda h: (by_hour[h], -h)) if any(by_hour) else None
    busiest_day = (
        musicstats.WEEKDAYS[max(range(7), key=lambda d: (weekdays[d], -d))]
        if any(weekdays)
        else None
    )
    found_years = musicstats.years(conn) if found_years is None else found_years
    newest = None
    if span == "all" and found_years:
        y = found_years[0]
        newest = (y, len(activity.new_artists(conn, f"{y}-01-01", f"{int(y) + 1}-01-01")))
    return musicstats.MusicStats(
        span=span,
        years=found_years,
        plays=plays,
        hours=activity.music_hours(conn, start, end),
        artists=len(artists),
        new_artists=None if span == "all" else len(activity.new_artists(conn, start, end)),
        busiest_hour=busiest_hour,
        busiest_day=busiest_day,
        busiest_day_share=max(weekdays) / plays if plays else 0.0,
        newest_year=newest,
        albums=albums[: musicstats.ALBUMS_SHOWN],
        tracks=activity.top_tracks(conn, start, end, n=musicstats.TRACKS_SHOWN),
        by_hour=by_hour,
        by_weekday=musicstats._from_week_start(
            conn, list(zip(musicstats.WEEKDAYS, weekdays, strict=True))
        ),
        people=people,
    )


def reference_persona(conn, monkeypatch):
    """persona.load with its hours read from rpt_lastfm_by_hour, as before 2026-11-26."""
    real = persona.HOURS_SQL
    monkeypatch.setattr(persona, "HOURS_SQL", "SELECT local_hour, plays FROM rpt_lastfm_by_hour")
    try:
        return persona.load(conn)
    finally:
        monkeypatch.setattr(persona, "HOURS_SQL", real)


def statements(conn, fn) -> list[str]:
    """The SQL statements fn runs on this connection, in order."""
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    try:
        fn()
    finally:
        conn.set_trace_callback(None)
    return seen


def play_reads(conn, fn) -> int:
    """How many statements read the plays (through their local times or a play view)."""
    return sum(
        1
        for sql in statements(conn, fn)
        if "core_event_local_times" in sql or "rpt_lastfm_by_hour" in sql
    )


def add_edge_cases(conn) -> None:
    """Track lengths for two thirds of the tracks, a second artist on the most played
    track, and that track on a second album, all made up."""
    conn.execute(
        "INSERT OR REPLACE INTO stg_lastfm_track_info "
        "(track_key, artist_name, track_name, duration_ms, fetched_at) "
        "SELECT x.external_id, 'Example', 'Example', "
        "CASE WHEN x.item_id % 5 = 0 THEN NULL ELSE 150000 + (x.item_id % 7) * 10000 END, "
        "'2026-10-14 00:00:00' FROM core_item_external_ids x "
        "WHERE x.source = 'lastfm' AND x.id_type = 'lastfm_track_key' AND x.item_id % 3 <> 0"
    )
    track = conn.execute(
        "SELECT e.item_id FROM core_behavior_events e WHERE e.source = 'lastfm' "
        "GROUP BY e.item_id ORDER BY COUNT(*) DESC, e.item_id LIMIT 1"
    ).fetchone()[0]
    other = conn.execute(
        "SELECT ic.creator_id FROM core_item_creators ic WHERE ic.role = 'artist' "
        "AND ic.creator_id NOT IN (SELECT creator_id FROM core_item_creators WHERE item_id = ?) "
        "ORDER BY ic.creator_id LIMIT 1",
        (track,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO core_item_creators (item_id, creator_id, role, source) "
        "VALUES (?, ?, 'artist', 'lastfm')",
        (track, other),
    )
    album = conn.execute(
        "SELECT item_id FROM core_items WHERE media_type = 'album' AND item_id NOT IN "
        "(SELECT parent_item_id FROM core_item_links WHERE child_item_id = ?) "
        "ORDER BY item_id LIMIT 1",
        (track,),
    ).fetchone()
    if album:  # the small world has one album
        conn.execute(
            "INSERT INTO core_item_links (parent_item_id, child_item_id, link_type, source) "
            "VALUES (?, ?, 'appears_on', 'lastfm')",
            (album[0], track),
        )
    conn.commit()


def assert_music_matches(conn) -> None:
    found = musicstats.years(conn)
    for span in ["all", *found, "1999"]:
        assert musicstats.load(conn, span, found) == reference_music(conn, span, found), span
    assert musicstats.load(conn) == reference_music(conn)
    # The album ranking on its own, at a limit the page never asks for: a short list once
    # came back because the limit was overwritten inside the loop.
    per_track = dict(
        conn.execute(
            "SELECT e.item_id, COUNT(*) FROM core_behavior_events e "
            "JOIN core_event_local_times l ON l.event_id = e.event_id "
            "WHERE e.source = 'lastfm' AND e.event_type = 'play' GROUP BY e.item_id"
        ).fetchall()
    )
    for n in (3, 10_000):
        assert musicstats._top_albums(conn, per_track, n) == reference_albums(conn, n)


@pytest.fixture
def library_conn(qtbot, monkeypatch, tmp_path):
    win = make_library(qtbot, monkeypatch, tmp_path, extras=True)
    conn = win.ctx.connect(win.current_profile())
    yield conn
    conn.close()
    win.ctx.shutdown()


def test_music_and_persona_match_the_old_answers_on_a_full_library(library_conn, monkeypatch):
    conn = library_conn
    assert_music_matches(conn)
    assert persona.load(conn) == reference_persona(conn, monkeypatch)
    add_edge_cases(conn)
    music = musicstats.load(conn)
    assert music.hours.hours is not None  # the lengths count
    assert_music_matches(conn)
    settings.set_value(conn, "week_start", "monday")
    assert_music_matches(conn)
    assert persona.load(conn) == reference_persona(conn, monkeypatch)


def test_music_matches_the_old_answers_on_the_small_world(world):  # noqa: F811
    conn = world["conn"]
    assert_music_matches(conn)
    add_edge_cases(conn)
    assert_music_matches(conn)


def test_music_and_persona_read_the_plays_fewer_times(world, monkeypatch):  # noqa: F811
    """Counted in statements, not in SQLite's steps, so a different query plan (an
    older SQLite, as on Ubuntu) can't change the answer."""
    conn = world["conn"]
    found = musicstats.years(conn)
    for span in ("all", found[0]):
        # The per-track read, the clock read, and the top artists' months (theirs only).
        assert play_reads(conn, lambda s=span: musicstats.load(conn, s, found)) == 3
        assert play_reads(conn, lambda s=span: reference_music(conn, s, found)) == 9
    assert play_reads(conn, lambda: musicstats.load(conn)) == 3  # years() folded in
    # One statement either way, but the view read every play three times inside it.
    assert play_reads(conn, lambda: persona.load(conn)) == 1
    assert not any("rpt_lastfm_by_hour" in s for s in statements(conn, lambda: persona.load(conn)))
