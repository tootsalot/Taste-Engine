"""The Dashboard's "Taste over time": my average score per year for each medium
(overview.taste_over_time) and the titles behind a point (overview.rated_in_year).
Made-up data through the real sync code."""

import pytest

from taste import db, overview, settings
from taste.sources import tmdb
from tests.fake_tmdb import FakeTmdb
from tests.test_bookstats import synced as books_synced
from tests.test_details import world  # noqa: F401 (MAL list with finish dates and an adult show)
from tests.test_tmdb import CFG, client_for


@pytest.fixture
def one_is_enough(monkeypatch):
    monkeypatch.setattr(overview, "MIN_RATINGS_PER_YEAR", 1)


def line(lines, kind):
    return next((x for x in lines if x.kind == kind), None)


def test_a_year_needs_enough_ratings_to_make_a_point(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(overview, "MIN_RATINGS_PER_YEAR", 1)
    anime = line(overview.taste_over_time(world), "anime")
    assert [(p.year, p.average, p.count) for p in anime.points] == [
        ("2025", 6.0, 1),
        ("2026", 8.0, 3),  # Drama, Comedy, and the adult show; the undated one has no year
    ]
    monkeypatch.setattr(overview, "MIN_RATINGS_PER_YEAR", 2)
    anime = line(overview.taste_over_time(world), "anime")
    assert [p.year for p in anime.points] == ["2026"]  # 2025 has one rating: left out
    monkeypatch.setattr(overview, "MIN_RATINGS_PER_YEAR", 4)
    assert overview.taste_over_time(world) == []  # no medium has a year with four


def test_the_threshold_is_a_named_constant():
    assert overview.MIN_RATINGS_PER_YEAR == 5


def test_adult_shows_count_in_the_average_but_are_never_named(world, one_is_enough):  # noqa: F811
    settings.set_value(world, "include_nsfw", False)
    anime = line(overview.taste_over_time(world), "anime")
    assert anime.points[-1].count == 3  # the adult show still counts
    found = overview.rated_in_year(world, "anime", "2026")
    assert found.total == 3 and found.hidden == 1
    titles = [r.title for r in found.rows]
    assert "Example Adult" not in titles and len(titles) == 2
    assert found.summary == "2 shows, plus 1 not shown"
    settings.set_value(world, "include_nsfw", True)
    shown = overview.rated_in_year(world, "anime", "2026")
    assert shown.hidden == 0 and "Example Adult" in [r.title for r in shown.rows]
    assert [r.art for r in shown.rows if r.title == "Example Adult"] == [None]


def test_every_point_lists_exactly_the_titles_it_averages(world, one_is_enough):  # noqa: F811
    lines = overview.taste_over_time(world)
    assert lines
    for each in lines:
        for point in each.points:
            found = overview.rated_in_year(world, each.kind, point.year)
            assert found.total == point.count, (each.kind, point.year)
            assert len(found.rows) + found.hidden == found.total
            scores = found.extras["scores"]
            assert len(scores) == point.count
            assert round(sum(scores) / len(scores), 2) == point.average
            assert found.kind == each.kind
    assert (
        overview.rated_in_year(world, "anime", "2026").title
        == "Shows you finished and scored in 2026"
    )


def test_books_use_stars_doubled_onto_the_same_ten_point_scale(conn, make_client, one_is_enough):
    books_synced(conn, make_client)
    books = line(overview.taste_over_time(conn), "books")
    by_year = {p.year: p for p in books.points}
    assert by_year["2019"].average == 10.0 and by_year["2019"].count == 1  # five stars
    assert by_year["2025"].average == 8.0  # four stars
    # Two books: Lantern Road, read twice that year, counts once (4.5 and 3 stars, doubled).
    assert (by_year["2026"].count, by_year["2026"].average) == (2, 7.5)
    found = overview.rated_in_year(conn, "books", "2019")
    assert found.kind == "books" and found.rows[0].value == "5★"
    assert found.total == 1


def test_films_and_tv_share_one_line_on_tmdbs_ten_point_scale(conn, make_client, one_is_enough):
    client, _ = client_for(make_client, FakeTmdb())
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    screen = line(overview.taste_over_time(conn), "screen")
    assert screen is not None
    assert all(1 <= p.average <= 10 for p in screen.points)
    for point in screen.points:
        found = overview.rated_in_year(conn, "screen", point.year)
        assert found.total == point.count and found.kind == "screen"
        assert {r.subtitle for r in found.rows} <= {"Film", "TV"}


def test_a_medium_with_no_qualifying_year_has_no_line(world):  # noqa: F811
    assert overview.taste_over_time(world) == []  # five is more than any year here has


def test_an_empty_library_has_nothing_to_draw(conn):
    assert overview.taste_over_time(conn) == []
    assert overview.rated_in_year(conn, "anime", "2026").total == 0


# -- the card setting --------------------------------------------------------------


def cards(conn) -> list[str]:
    return settings.get(conn, "dashboard_cards").split(",")


def test_a_new_profile_shows_the_card(conn):
    assert "trend" in cards(conn)
    assert settings.DASHBOARD_CARDS["trend"] == "Taste over time"


def test_an_upgrade_turns_the_card_on_once_and_keeps_every_other_choice(conn):
    settings.set_value(conn, "dashboard_cards", "crowd,month")  # before this card existed
    conn.execute("DELETE FROM app_state WHERE state_key LIKE 'dashboard_card_%'")
    db.apply_schema(conn)
    assert cards(conn) == ["crowd", "month", "trend"]
    settings.set_value(conn, "dashboard_cards", "crowd,month")  # turned off since
    db.apply_schema(conn)
    assert cards(conn) == ["crowd", "month"]  # later opens respect that
