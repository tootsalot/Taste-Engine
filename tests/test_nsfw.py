"""Adult shows (MAL's nsfw "black"): always synced and counted, never shown or suggested
while "Include NSFW anime" is off (the user's call, 2026-10-19). Made-up data only."""

import csv

import pytest

from taste import activity, animestats, overview, recap, recommend, reports, settings
from taste.activity import Period
from taste.config import MalSettings
from taste.sources import mal
from tests.conftest import FAKE_MAL_CLIENT_ID
from tests.fake_recs import FakeMal
from tests.test_recap import OCT_14, entry, show

ADULT = 302


def adult_list():
    adult = show(ADULT, "Example Adult Drama", 7.0, ["Drama"])
    adult["nsfw"] = "black"
    plain = show(301, "Example Plain Drama", 7.4, ["Drama"])
    return [
        entry(plain, "completed", 7, "2026-09-10"),
        entry(adult, "completed", 10, "2026-09-20"),  # my favorite of the month
        entry(show(303, "Example Dropped", 7.0, ["Action"]), "dropped", 4, episodes=3),
    ]


@pytest.fixture
def world(conn, make_client):
    fake = FakeMal(entries=adult_list(), details={})
    client, _ = make_client(fake)

    def sync():
        return mal.sync(conn, client, MalSettings(FAKE_MAL_CLIENT_ID, "example_user"),
                        out=lambda m: None)  # fmt: skip

    sync()
    return {"conn": conn, "fake": fake, "sync": sync}


def hide(conn):
    settings.set_value(conn, "include_nsfw", False)


def test_the_sync_always_asks_for_adult_shows_and_never_drops_them(world):
    conn = world["conn"]
    hide(conn)
    world["sync"]()
    assert all(p.get("nsfw") == "true" for p in world["fake"].list_params)
    assert (
        conn.execute(
            "SELECT removed_at FROM stg_mal_list_entries WHERE mal_anime_id = ?", (ADULT,)
        ).fetchone()[0]
        is None
    )
    assert conn.execute("SELECT COUNT(*) FROM core_ratings WHERE source = 'mal'").fetchone()[0] == 3


def test_hidden_shows_count_but_never_show(world, tmp_path):
    conn = world["conn"]
    sept = Period("month", "2026-09")
    hide(conn)
    finished = activity.finished_shows(conn, sept.start, sept.end)
    assert len(finished) == 2 and [f.hidden for f in finished] == [False, True]

    data = recap.build(conn, sept, OCT_14)
    assert data.anime.finished == 2 and data.anime.scored == 2  # counted
    assert [p.title for p in data.anime.posters] == ["Example Plain Drama"]  # not shown
    assert data.anime.best.title == "Example Plain Drama"
    assert "Adult" not in data.closing and "Adult" not in repr(data.year)
    year = recap.build(conn, Period("year", "2026"), OCT_14).year
    assert [s.title for s in year.top_shows] == ["Example Plain Drama"]
    assert year.first_finish.title == "Example Plain Drama"
    assert year.last_finish is None  # the real last finish is hidden: not a wrong one

    glance = activity.glance(conn, sept)
    assert glance.shows_finished == 2 and glance.top_show.title == "Example Plain Drama"
    assert [s.title for s in overview.recently_finished(conn)] == ["Example Plain Drama"]

    stats = animestats.load(conn)
    assert len(stats.finished) == 2  # the tiles count it
    assert [f.title for f in stats.shown] == ["Example Plain Drama"]  # the wall doesn't show it

    reports.write_csvs(conn, tmp_path)
    for name in ("mal_score_vs_community.csv", "mal_dropped_on_hold.csv"):
        text = (tmp_path / name).read_text(encoding="utf-8-sig")
        assert "Adult" not in text
    rows = list(csv.reader((tmp_path / "mal_score_vs_community.csv").open(encoding="utf-8-sig")))
    assert len(rows) == 1 + 2  # header, and the two shows that aren't hidden

    # Switched back on, everything shows again.
    settings.set_value(conn, "include_nsfw", True)
    data = recap.build(conn, sept, OCT_14)
    assert data.anime.best.title == "Example Adult Drama"
    assert len(overview.recently_finished(conn)) == 2


def test_suggestions_never_name_a_hidden_show(conn, make_client):
    from tests.test_recommend import run_enrich_mal, sync_mal

    fake = FakeMal()
    sync_mal(conn, make_client, fake)
    run_enrich_mal(conn, make_client, fake)
    conn.execute("UPDATE stg_mal_anime SET nsfw_rating = 'black' WHERE mal_anime_id = 101")
    hide(conn)
    recs = {r.item_key: r for r in recommend.anime_recommendations(conn)[0]}
    for rec in recs.values():
        text = " ".join(rec.reasons + rec.facts.get("details", []))
        assert "Example Drama A" not in text, rec.title
    assert recs["201"].reasons[0].startswith("Because you really liked Example Action F")


def genre_world(conn, make_client):
    """Six adult shows share a genre no shown show has, more shows than any other genre."""
    entries = [
        entry(show(401, "Example Older Drama", 7.0, ["Drama"]), "completed", 7, "2025-05-01"),
        entry(show(402, "Example Older Drama Two", 7.0, ["Drama"]), "completed", 7, "2025-06-01"),
        entry(show(301, "Example Plain Drama", 7.4, ["Drama"]), "completed", 7, "2026-09-10"),
    ]
    for i in range(6):
        adult = show(310 + i, f"Example Adult {i}", 7.0, ["Erotica"])
        adult["nsfw"] = "black"
        entries.append(entry(adult, "completed", 8, f"2026-09-{12 + i}"))
    for i in range(5):  # no finish date: counted for all time, in no year
        entries.append(entry(show(320 + i, f"Example Action {i}", 7.0, ["Action"]), "completed", 7))
    client, _ = make_client(FakeMal(entries=entries, details={}))
    mal.sync(conn, client, MalSettings(FAKE_MAL_CLIENT_ID, "example_user"), out=lambda m: None)
    settings.set_value(conn, "drift_min_titles", 2)


def test_a_genre_only_hidden_shows_have_is_never_named(conn, make_client):
    from taste import drift, persona

    genre_world(conn, make_client)
    sept = Period("month", "2026-09")
    assert recap.build(conn, sept, OCT_14).anime.top_genre == ("Erotica", 6)  # shown: NSFW on
    hide(conn)
    month = recap.build(conn, sept, OCT_14).anime
    assert month.finished == 7  # every show still counts
    assert month.top_genre == ("Drama", 1)
    stats = animestats.load(conn, "2026")
    assert len(stats.finished) == 7
    assert (stats.top_genre, stats.top_genre_shows) == ("Drama", 1)
    traits, shows, top = persona._anime(conn)
    assert shows == 14 and top == "Action"
    anime = drift.compare(conn, 2026)["anime"]
    assert anime["count"] == 7
    assert anime["growing"] is None
    assert "Erotica" not in " ".join(anime["lines"])


def test_the_genre_lean_never_names_a_genre_only_hidden_shows_have(conn, make_client):
    """The Dashboard's Genres vs MAL card and the Reports page read these: with adult shows
    hidden, a genre they alone carry isn't a row, though they stay in every other number."""
    genre_world(conn, make_client)
    settings.set_value(conn, "genre_min_sample", 5)
    names = {g.genre for side in overview.genre_lean(conn) for g in side}
    assert "Erotica" in names  # shown while NSFW is on
    hide(conn)
    names = {g.genre for side in overview.genre_lean(conn) for g in side}
    assert "Erotica" not in names and "Action" in names


def test_the_genre_csv_and_summary_never_name_a_genre_only_hidden_shows_have(
    conn, make_client, tmp_path
):
    genre_world(conn, make_client)
    settings.set_value(conn, "genre_min_sample", 5)
    report = next(r for r in reports.REPORTS if r.view == "rpt_mal_genre_vs_community")
    path = tmp_path / report.csv_name
    reports.write_csv(conn, report, path)
    assert "Erotica" in path.read_text(encoding="utf-8-sig")  # shown while NSFW is on
    hide(conn)
    reports.write_csv(conn, report, path)
    text = path.read_text(encoding="utf-8-sig")
    assert "Erotica" not in text and "Action" in text
    assert "Erotica" not in " ".join(reports.summary_lines(conn))
