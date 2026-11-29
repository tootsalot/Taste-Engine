"""What is behind a chart bar (taste.details): every list adds up to the bar it came from.

Made-up data only, through the real sync code. Each test reads the page's own number
(musicstats.load, animestats.load, charts.load, bookstats.load, screenstats.load) and
checks that the rows behind the bar total exactly that, for all time and for a year.
"""

from datetime import datetime

import pytest

from taste import (
    activity,
    animestats,
    bookstats,
    charts,
    details,
    local_time,
    musicstats,
    overview,
    screenstats,
    settings,
)
from taste.config import LastfmSettings, MalSettings
from taste.sources import lastfm, mal, tmdb
from tests.conftest import FAKE_LASTFM_KEY, FAKE_MAL_CLIENT_ID
from tests.fake_recs import FakeLastfmApi, FakeMal, scrobble
from tests.fake_tmdb import FakeTmdb
from tests.test_bookstats import synced as books_synced
from tests.test_lastfm_sync import FakeLastfm
from tests.test_recap import OCT_14, at, entry, show
from tests.test_tmdb import CFG, client_for

SHOWS = {
    401: show(401, "Example Drama", 8.0, ["Drama"]),
    402: show(402, "Example Comedy", 7.0, ["Comedy"]),
    403: show(403, "Example Adult", 7.5, ["Drama"]),
    404: show(404, "Example Action", 7.6, ["Action"]),
    405: show(405, "Example Dropped Early", 7.0, ["Drama"]),
    406: show(406, "Example Dropped Adult", 7.0, ["Drama"]),
    407: show(407, "Example Dropped Late", 7.0, ["Comedy"]),
    408: show(408, "Example Undated Eight", 7.9, ["Drama"]),
}
SHOWS[403]["nsfw"] = "black"
SHOWS[406]["nsfw"] = "black"
LIST = [
    entry(SHOWS[401], "completed", 8, "2026-09-10"),
    entry(SHOWS[402], "completed", 8, "2026-09-20"),
    entry(SHOWS[403], "completed", 8, "2026-10-01"),
    entry(SHOWS[404], "completed", 6, "2025-05-01"),
    entry(SHOWS[405], "dropped", 0, episodes=3),  # 3 of 12: 25%
    entry(SHOWS[406], "dropped", 0, episodes=3),
    entry(SHOWS[407], "dropped", 0, episodes=11),  # 11 of 12: 91.7%
    entry(SHOWS[408], "completed", 8),  # no finish date: only a last list edit
]


def plays():
    """Phoenix is UTC-7: the 10 PM plays on Sep 30 are Oct 1 in UTC, and must stay on Sep 30."""
    found = [
        scrobble("Example Band", "Song A", "First LP", at("2026-09-30", 22) + i, "lp1")
        for i in range(2)
    ]
    found += [scrobble("Example Band", "Song B", "First LP", at("2026-10-01", 0) + 1800, "lp1")]
    found += [
        scrobble("Example Duo", f"Tune {i}", "Second LP", at("2026-08-02", 9 + i), "lp2")
        for i in range(3)
    ]
    found += [scrobble("Example Duo", "Tune 0", "Second LP", at("2025-12-31", 23), "lp2")]
    found += [scrobble("Example Duo", "Tune 1", "Second LP", at("2026-10-05", 9), "lp2")]
    return found


def hide_adult(conn):
    settings.set_value(conn, "include_nsfw", False)


@pytest.fixture
def world(conn, make_client):
    api = FakeMal(entries=LIST, details={})
    client, _ = make_client(api)
    mal.sync(conn, client, MalSettings(FAKE_MAL_CLIENT_ID, "example_user"), out=lambda m: None)
    recent = FakeLastfm()
    recent.scrobbles = plays()
    lf_client, _ = make_client(FakeLastfmApi(recent))
    cfg = LastfmSettings(FAKE_LASTFM_KEY, "example_user")
    lastfm.sync(conn, lf_client, cfg, out=lambda m: None, now=lambda: int(OCT_14.timestamp()))
    return conn


# -- the shared pieces -------------------------------------------------------------


def test_a_long_list_keeps_the_first_rows_and_counts_the_rest():
    rows = [details.Row(f"Title {i}") for i in range(details.ROW_CAP + 7)]
    found = details.build("Things", "anime", rows, noun="thing")
    assert len(found.rows) == details.ROW_CAP and found.more == 7
    assert found.total == details.ROW_CAP + 7
    assert found.summary == f"{details.ROW_CAP + 7:,} things"


def test_adult_shows_are_counted_and_the_line_says_how_many_are_not_shown():
    rows = [details.Row("One"), details.Row("Two")]
    found = details.build("Shows", "anime", rows, noun="show", hidden=3)
    assert found.summary == "2 shows, plus 3 not shown"
    assert found.total == 5 and found.hidden == 3
    assert details.count_line(1, "show") == "1 show"


# -- Music -------------------------------------------------------------------------


def test_every_point_of_the_plays_chart_lists_exactly_its_plays(world):
    series, _ = charts.plays_by_period(world, activity.today(world, OCT_14))
    checked = 0
    for period, points in series.items():
        for key, plays_on_chart in points:
            found = musicstats.plays_in_period(world, period, key)
            assert found.total == plays_on_chart, (period, key)
            assert sum(row.count for row in found.rows) == plays_on_chart  # under the cap
            assert found.kind == "music"
            checked += 1
    assert checked > 10


def test_a_play_after_8_pm_stays_on_its_local_day(world):
    sept = musicstats.plays_in_period(world, "month", "2026-09")
    octo = musicstats.plays_in_period(world, "month", "2026-10")
    assert sept.title == "Plays in September 2026"
    assert sept.total == 2 and [r.title for r in sept.rows] == ["Song A"]
    assert sept.rows[0].count == 2 and sept.rows[0].value == "2 plays"
    assert sept.rows[0].subtitle == "Example Band"
    assert sept.rows[0].art  # the album cover
    assert octo.total == 2  # Song B at 12:30 AM and Tune 1, nothing from Sep 30
    assert "Song A" not in [r.title for r in octo.rows]


def test_a_week_starts_on_the_day_the_setting_says(world):
    settings.set_value(world, "week_start", "monday")
    series, _ = charts.plays_by_period(world, activity.today(world, OCT_14))
    weeks = series["week"]
    assert all(datetime.fromisoformat(key).weekday() == 0 for key, _ in weeks)  # Mondays
    for key, plays_on_chart in weeks:
        assert musicstats.plays_in_period(world, "week", key).total == plays_on_chart
    first = musicstats.plays_in_period(world, "week", weeks[-2][0])
    assert first.title.startswith("Plays in the week of ")


def test_the_music_lists_say_how_the_plays_were_captured(world):
    found = musicstats.plays_in_period(world, "year", "2026")
    assert found.note.startswith("Last.fm: ")
    assert settings.lastfm_scope_note(world) in found.note


@pytest.mark.parametrize("span", ["all", "2026", "2025"])
def test_every_hour_bar_lists_exactly_its_plays(world, span):
    stats = musicstats.load(world, span)
    for hour, on_chart in enumerate(stats.by_hour):
        found = musicstats.plays_at_hour(world, hour, span)
        assert found.total == on_chart, (span, hour)
        assert sum(r.count for r in found.rows) == on_chart
    busiest = max(range(24), key=lambda h: stats.by_hour[h])
    named = musicstats.plays_at_hour(world, busiest, span)
    assert named.title == f"Plays at {local_time.hour_text(busiest)}, " + (
        "all time" if span == "all" else f"in {span}"
    )


@pytest.mark.parametrize("monday_first", [False, True])
def test_every_weekday_bar_lists_exactly_its_plays(world, monday_first):
    settings.set_value(world, "week_start", "monday" if monday_first else "sunday")
    stats = musicstats.load(world, "all")
    assert [name for name, _ in stats.by_weekday][0] == ("Monday" if monday_first else "Sunday")
    for name, on_chart in stats.by_weekday:
        found = musicstats.plays_on_weekday(world, musicstats.WEEKDAYS.index(name), "all")
        assert found.total == on_chart, name
        assert found.title == f"Plays on {name}s, all time"


# -- Anime -------------------------------------------------------------------------


@pytest.mark.parametrize("span", ["all", "2026", "2025"])
def test_every_score_bar_lists_exactly_its_shows(world, span):
    stats = animestats.load(world, span)
    for score in range(1, 11):
        found = animestats.shows_with_score(world, score, span)
        assert found.total == stats.scores[score - 1], (span, score)
        assert len(found.rows) + found.hidden == found.total


def test_adult_shows_count_in_a_score_but_are_never_named(world):
    hide_adult(world)
    found = animestats.shows_with_score(world, 8, "all")
    # Drama, Comedy, the undated one, and the adult show: four 8s.
    assert found.total == 4 and found.hidden == 1
    titles = [r.title for r in found.rows]
    assert "Example Adult" not in titles and len(titles) == 3
    assert found.summary == "3 shows, plus 1 not shown"
    assert titles[0] == "Example Comedy"  # the newest finish first, the undated last
    assert titles[-1] == "Example Undated Eight"
    assert found.rows[0].subtitle == "Finished 2026-09-20" and found.rows[0].value == "MAL 7.00"
    assert found.rows[0].art  # MAL's poster
    settings.set_value(world, "include_nsfw", True)
    shown = animestats.shows_with_score(world, 8, "all")
    assert shown.hidden == 0 and len(shown.rows) == 4 and shown.total == 4
    assert "Example Adult" in [r.title for r in shown.rows]
    assert [r.art for r in shown.rows if r.title == "Example Adult"] == [None]  # never a poster


def test_a_year_lists_only_what_was_finished_in_it(world):
    found = animestats.shows_with_score(world, 8, "2026")
    assert found.title == "Shows you scored 8 in 2026"
    assert found.total == 3 and "Example Undated Eight" not in [r.title for r in found.rows]


def test_every_dashboard_score_bar_lists_exactly_its_shows(world):
    dist = overview.score_distribution(world)
    for score in range(1, 11):
        found = overview.shows_scored(world, score)
        assert found.total == dist[score - 1], score
        assert len(found.rows) + found.hidden == found.total
    hide_adult(world)
    assert overview.shows_scored(world, 8).hidden == 1
    assert overview.shows_scored(world, 8).total == dist[7]


def test_every_drop_bar_lists_exactly_the_shows_dropped_there(world):
    hide_adult(world)
    drops = charts.load(world, now=OCT_14).drops
    assert sum(drops) == 3
    for index, on_chart in enumerate(drops):
        found = animestats.dropped_in_bin(world, index)
        assert found.total == on_chart, index
    early = animestats.dropped_in_bin(world, 2)
    assert early.title == "Shows you dropped at 20 to 29%"
    assert [r.title for r in early.rows] == ["Example Dropped Early"]
    assert early.hidden == 1 and early.summary == "1 show, plus 1 not shown"
    assert early.rows[0].value == "25% watched" and early.rows[0].subtitle == "3 of 12 episodes"
    late = animestats.dropped_in_bin(world, 9)
    assert late.title == "Shows you dropped at 90% and over"
    assert [r.title for r in late.rows] == ["Example Dropped Late"]


def test_every_genre_row_lists_exactly_the_shows_it_averages(world):
    settings.set_value(world, "genre_min_sample", 1)
    hide_adult(world)
    generous, harsh = overview.genre_lean(world, n=10)
    assert generous or harsh
    for g in generous + harsh:
        found = animestats.shows_in_genre(world, g.genre)
        assert found.total == g.shows_scored, g.genre
    drama = animestats.shows_in_genre(world, "Drama")
    assert drama.hidden == 1 and drama.title == "Shows you scored in Drama"
    assert drama.rows[0].subtitle.startswith("You gave it ")
    assert "Example Adult" not in [r.title for r in drama.rows]


# -- Books -------------------------------------------------------------------------


def test_every_year_bar_lists_exactly_the_books_finished_in_it(conn, make_client):
    books_synced(conn, make_client)
    stats = bookstats.load(conn)
    assert sum(n for _, n in stats.per_year) == 5  # the undated read has no year
    for year, on_chart in stats.per_year:
        found = bookstats.reads_in_year(conn, year)
        assert found.total == on_chart, year
    lantern = bookstats.reads_in_year(conn, "2026")
    assert lantern.title == "Books you finished in 2026"
    assert [r.title for r in lantern.rows].count("Example Lantern Road") == 2  # read twice
    assert "finished 2026" in lantern.rows[0].subtitle and lantern.rows[0].value.endswith("★")


@pytest.mark.parametrize("span", ["all", "2026", "2025"])
def test_every_star_bar_lists_exactly_its_books(conn, make_client, span):
    books_synced(conn, make_client)
    stats = bookstats.load(conn, span)
    for index, on_chart in enumerate(stats.stars):
        found = bookstats.books_with_stars(conn, (index + 1) / 2, span)
        assert found.total == on_chart, (span, index)
    best = bookstats.books_with_stars(conn, 4.5, "all")
    assert best.title == "Books you gave 4.5★" and best.total == 1
    assert best.rows[0].value == "4.5★"


@pytest.mark.parametrize("span", ["all", "2026"])
def test_every_genre_and_mood_row_lists_exactly_its_books(conn, make_client, span):
    books_synced(conn, make_client)
    stats = bookstats.load(conn, span)
    assert stats.genres
    for share in stats.genres:
        assert bookstats.books_in_genre(conn, share.name, span).total == share.books
    for share in stats.moods:
        assert bookstats.books_in_mood(conn, share.name, span).total == share.books


# -- Films and TV ------------------------------------------------------------------


@pytest.fixture
def screen(conn, make_client):
    client, _ = client_for(make_client, FakeTmdb())
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    return conn


@pytest.mark.parametrize("span", ["all", "2026", "2025"])
def test_every_rating_bar_lists_exactly_its_titles(screen, span):
    stats = screenstats.load(screen, span)
    for kind, spread in (("movie", stats.film_spread), ("tv", stats.tv_spread)):
        for index, on_chart in enumerate(spread):
            found = screenstats.rated_with(screen, kind, (index + 1) / 2, span)
            assert found.total == on_chart, (span, kind, index)
    nine = screenstats.rated_with(screen, "movie", 9.0, "all")
    assert nine.title == "Films you rated 9" and nine.total == 1
    assert nine.rows[0].value.startswith("You 9")


@pytest.mark.parametrize("span", ["all", "2026"])
def test_every_decade_and_genre_row_lists_exactly_its_titles(screen, span):
    stats = screenstats.load(screen, span)
    assert stats.decades and stats.genres
    for decade, on_chart in stats.decades:
        assert screenstats.rated_in_decade(screen, decade, span).total == on_chart
    for share in stats.genres:
        assert screenstats.rated_in_genre(screen, share.name, span).total == share.books


def test_the_plays_summary_counts_tracks_not_track_artist_rows(world):
    # A track with two artists is two rows (and two plays on the chart), but one track.
    rows = [
        (9001, "Duet", "Artist One", 2),
        (9001, "Duet", "Artist Two", 2),
        (9002, "Solo", "X", 1),
    ]
    found = musicstats._plays_details(world, "Plays", rows)
    assert found.total == 5
    assert found.summary == "5 plays across 2 tracks"
    one = musicstats._plays_details(world, "Plays", rows[:2])
    assert one.summary == "4 plays across 1 track"
