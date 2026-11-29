"""Recommendation memory: what "Not interested" hides, the list of hidden titles, and undo.

Every title and id here is made up (the small anime world in tests/fake_recs.py, plus
invented film, TV, book, and artist keys).
"""

from taste import core, db, recommend, settings
from taste.recommend import Rec
from tests.test_recommend import anime_keys, anime_world  # noqa: F401 (a fixture)


def related(conn, *links):
    conn.executemany(
        "INSERT INTO stg_mal_related_anime (mal_anime_id, related_id, related_title, "
        "relation_type) VALUES (?, ?, 'Invented related title', ?)",
        links,
    )


def season_chain(conn):
    # 201 -> 203 is a sequel and 104 names 203 as its prequel, so 201, 203, and 104 are
    # one work told in seasons. 206 is only a side story of 201. The fake world already
    # links 101 to 203 (sequel) and 102 (prequel): shows on my list, never suggested.
    related(conn, (201, 203, "sequel"), (104, 203, "prequel"), (201, 206, "side_story"))


def saved(conn, kind, *keys):
    medium = "artist" if kind.startswith("music") else kind
    recs = [Rec(kind=medium, item_key=k, title=f"Invented pick {k}", score=7.0) for k in keys]
    recommend.save_run(conn, kind, recs)


def shown(conn, kind):
    return [r.item_key for r in recommend.latest(conn, kind)[0]]


def item(conn, kind, key):
    source, id_type = {
        "anime": ("mal", "mal_anime_id"),
        "film": ("tmdb", "tmdb_movie_id"),
        "tv": ("tmdb", "tmdb_tv_id"),
        "book": ("hardcover", "hardcover_book_id"),
    }[kind]
    media = {"tv": "tv_show"}.get(kind, kind)
    return core.upsert_item(
        conn,
        source=source,
        id_type=id_type,
        external_id=key,
        media_type=media,
        title=f"Invented core {kind} {key}",
    )


# ---------------------------------------------------------------------------
# Task 1: one place decides what is hidden
# ---------------------------------------------------------------------------


def test_hiding_a_season_hides_its_sequels_and_prequels(conn, anime_world):  # noqa: F811
    season_chain(conn)
    assert anime_keys(conn)[0] == [201, 203, 104, 206]
    recommend.dismiss(conn, "anime", "104")
    hidden = recommend.hidden_keys(conn, "anime")
    # Transitive and both ways: 104 -> 203 (its prequel) -> 201 (203's prequel side).
    assert {"104", "203", "201"} <= hidden
    assert "206" not in hidden  # a side story is a separate work
    assert anime_keys(conn)[0] == [206]
    # Other media are untouched by MAL's season links.
    assert recommend.hidden_keys(conn, "film") == set()


def test_hiding_reaches_recorded_aliases_in_every_list(conn):
    anime = item(conn, "anime", "501")
    core.add_item_external_id(conn, anime, "tmdb", "tmdb_tv_id", "31")
    film = item(conn, "film", "11")
    core.add_item_external_id(conn, film, "hardcover", "hardcover_book_id", "99")
    adaptation = item(conn, "book", "100")
    core.link_items(conn, film, adaptation, "adaptation", "tmdb")  # related, not the same
    for kind, keys in (("tv", ("31", "32")), ("book", ("99", "100")), ("film", ("11", "12"))):
        saved(conn, kind, *keys)
    recommend.dismiss(conn, "anime", "501")
    recommend.dismiss(conn, "film", "11")
    assert recommend.hidden_keys(conn, "tv") == {"31"}
    assert recommend.hidden_keys(conn, "book") == {"99"}
    assert recommend.hidden_keys(conn, "film") == {"11"}
    assert shown(conn, "tv") == ["32"]
    assert shown(conn, "book") == ["100"]
    assert shown(conn, "film") == ["12"]


def test_latest_hides_a_season_at_once(conn, anime_world):  # noqa: F811
    recommend.compute_all(conn, kinds=("anime",))
    assert shown(conn, "anime") == ["201", "203", "104", "206"]
    season_chain(conn)
    recommend.dismiss(conn, "anime", "201")
    # No recompute: the saved run is filtered as it's read.
    assert shown(conn, "anime") == ["206"]


def test_a_mixed_list_dismissal_still_hides_in_its_own_list(conn):
    saved(conn, "film", "11", "12")
    facts = {"medium": "film", "source_item_key": "11"}
    pick = Rec(kind="film", item_key="film:11", title="Invented pick", facts=facts)
    recommend.save_run(conn, "everything", [pick], {"cross_media": 1})
    recommend.dismiss(conn, "everything", "film:11", "Invented pick")
    assert recommend.hidden_keys(conn, "film") == {"11"}
    assert shown(conn, "film") == ["12"]
    assert shown(conn, "everything") == []


def test_dismiss_saves_the_title(conn):
    recommend.dismiss(conn, "anime", "203", "Example Drama A Season 2")
    recommend.dismiss(conn, "anime", "203", "Another name")  # twice keeps the first
    recommend.dismiss(conn, "artist", "example new x")
    rows = conn.execute("SELECT kind, item_key, title FROM rec_dismissed ORDER BY kind").fetchall()
    assert [tuple(r) for r in rows] == [
        ("anime", "203", "Example Drama A Season 2"),
        ("artist", "example new x", ""),
    ]


def test_old_databases_get_the_title_column(conn):
    conn.execute("ALTER TABLE rec_dismissed DROP COLUMN title")
    conn.execute(
        "INSERT INTO rec_dismissed (kind, item_key, dismissed_at) "
        "VALUES ('anime', '203', '2026-01-01 00:00:00')"
    )
    db.apply_schema(conn)
    column = next(r for r in conn.execute("PRAGMA table_info(rec_dismissed)") if r[1] == "title")
    assert column[2:5] == ("TEXT", 1, "''")
    assert conn.execute("SELECT title FROM rec_dismissed").fetchone()[0] == ""


# ---------------------------------------------------------------------------
# Task 2: the hidden list and undo
# ---------------------------------------------------------------------------


def test_hidden_titles_are_newest_first_with_fallback_names(conn, anime_world):  # noqa: F811
    item(conn, "book", "99")  # an older dismissal's name from core_items
    saved(conn, "music_discover", "example new x")  # ... or from the newest saved run
    recommend.dismiss(conn, "film", "11", "Invented Stored Film")
    recommend.dismiss(conn, "anime", "203")  # named by MAL's staging row
    recommend.dismiss(conn, "book", "99")
    recommend.dismiss(conn, "artist", "example new x")
    recommend.dismiss(conn, "tv", "77")  # nothing knows it
    for day, key in enumerate(("11", "203", "99", "example new x", "77"), 1):
        conn.execute(
            "UPDATE rec_dismissed SET dismissed_at = ? WHERE item_key = ?",
            (f"2026-11-0{day} 12:00:00", key),
        )
    rows, left_out = recommend.hidden_titles(conn, include_nsfw=True)
    assert left_out == 0
    assert [(r.kind, r.item_key, r.title, r.medium) for r in rows] == [
        ("tv", "77", "Hidden title", "TV show"),
        ("artist", "example new x", "Invented pick example new x", "Artist"),
        ("book", "99", "Invented core book 99", "Book"),
        ("anime", "203", "Example Drama A Season 2", "Anime"),
        ("film", "11", "Invented Stored Film", "Film"),
    ]
    assert rows[0].dismissed_at == "2026-11-05 12:00:00"


def test_nsfw_titles_are_counted_not_named(conn, anime_world):  # noqa: F811
    recommend.dismiss(conn, "anime", "206", "Example Adult Show")  # MAL rates it 'black'
    recommend.dismiss(conn, "anime", "203")
    rows, left_out = recommend.hidden_titles(conn, include_nsfw=False)
    assert [r.item_key for r in rows] == ["203"] and left_out == 1
    assert all("Adult" not in r.title for r in rows)
    rows, left_out = recommend.hidden_titles(conn, include_nsfw=True)
    assert {r.item_key for r in rows} == {"203", "206"} and left_out == 0


def test_a_title_recorded_as_an_adult_anime_is_counted_not_named(conn, anime_world):  # noqa: F811
    # A TV show recorded as the same item as the adult anime 206 is that anime too.
    adult = item(conn, "anime", "206")
    core.add_item_external_id(conn, adult, "tmdb", "tmdb_tv_id", "31")
    recommend.dismiss(conn, "tv", "31", "Invented Adult Alias")
    # An anime with no MAL row to read a rating from counts as shown.
    recommend.dismiss(conn, "anime", "999", "Invented Unrated Anime")
    rows, left_out = recommend.hidden_titles(conn, include_nsfw=False)
    assert [r.title for r in rows] == ["Invented Unrated Anime"] and left_out == 1
    rows, left_out = recommend.hidden_titles(conn, include_nsfw=True)
    assert {r.item_key for r in rows} == {"31", "999"} and left_out == 0


def test_undo_brings_a_title_back_after_compute_all(conn, anime_world):  # noqa: F811
    settings.set_value(conn, "include_nsfw", True)
    recommend.compute_all(conn, kinds=("anime",))
    recommend.dismiss(conn, "anime", "203", "Example Drama A Season 2")
    recommend.compute_all(conn, kinds=("anime",))
    assert "203" not in shown(conn, "anime")
    recommend.undismiss(conn, "anime", "203")
    assert recommend.hidden_titles(conn, include_nsfw=True) == ([], 0)
    recommend.compute_all(conn, kinds=("anime",))  # from the cache: tests block the network
    assert shown(conn, "anime") == ["201", "203", "104", "206"]


# ---------------------------------------------------------------------------
# Pruning old runs: the database stopped growing with every refresh
# ---------------------------------------------------------------------------


def test_only_the_last_twenty_runs_per_list_stay_and_hidden_names_survive(conn):
    from taste.recommend import runs

    old = [Rec(kind="anime", item_key="777", title="Invented old name", score=7.0)]
    recommend.save_run(conn, "anime", old)
    recommend.save_run(conn, "film", [Rec(kind="film", item_key="12", title="Invented film")])
    recommend.dismiss(conn, "anime", "777")  # saved without a name: the old run has it
    recommend.dismiss(conn, "anime", "888", "Kept as typed")
    for n in range(24):
        saved(conn, "anime", str(100 + n))
    ids = [r[0] for r in conn.execute("SELECT rec_run_id FROM rec_runs WHERE kind = 'anime'")]
    assert len(ids) == runs.KEEP_RUNS == 20
    assert ids == sorted(ids)[-20:] and min(ids) > 5  # the newest ones
    film_runs = conn.execute("SELECT COUNT(*) FROM rec_runs WHERE kind = 'film'").fetchone()[0]
    assert film_runs == 1  # other lists keep their own twenty
    orphans = conn.execute(
        "SELECT COUNT(*) FROM rec_items WHERE rec_run_id NOT IN (SELECT rec_run_id FROM rec_runs)"
    ).fetchone()[0]
    assert orphans == 0
    # The old run is gone, but its title was copied onto the dismissal first.
    titles = dict(conn.execute("SELECT item_key, title FROM rec_dismissed").fetchall())
    assert titles == {"777": "Invented old name", "888": "Kept as typed"}
    names = {h.item_key: h.title for h in recommend.hidden_titles(conn, include_nsfw=True)[0]}
    assert names["777"] == "Invented old name"


def test_pruning_leaves_the_latest_list_as_it_was(conn):
    for n in range(19):
        saved(conn, "film", str(n))
    saved(conn, "film", "500", "501")
    before = recommend.latest(conn, "film")
    for _ in range(6):
        saved(conn, "film", "500", "501")
    after = recommend.latest(conn, "film")
    assert [r.item_key for r in after[0]] == [r.item_key for r in before[0]] == ["500", "501"]
    assert conn.execute("SELECT COUNT(*) FROM rec_runs WHERE kind = 'film'").fetchone()[0] == 20
