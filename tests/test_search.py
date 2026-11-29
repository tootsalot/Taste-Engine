"""Search over my library: what matches, in what order, with what it hides. No Qt.

The library is the small made-up one in tests/search_world.py; the timings use the big
made-up one from the fill tests (400 shows, 20,000 plays).
"""

import time
from statistics import median

import pytest

from taste import db, item_details, search
from tests import search_world
from tests.test_fill import library  # noqa: F401 (the made-up library fixture)


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "search.db")
    search_world.seed(connection)
    yield connection
    connection.close()


def titles(groups, medium):
    for group in groups:
        if group.medium == medium:
            return [hit.title for hit in group.hits]
    return []


def find(conn, text, **kwargs):
    kwargs.setdefault("include_nsfw", False)
    kwargs.setdefault("limit", 8)
    return search.search(conn, text, **kwargs)


# -- matching ---------------------------------------------------------------------


def test_exact_then_prefix_then_contains_then_what_i_scored_higher(conn):
    # "Neon" is exact, "Neon Garden" (9) and "Neon Genesis Example" (6) start with it,
    # "Garden of Neon" (8) only holds it.
    assert titles(find(conn, "neon"), "anime") == [
        "Neon",
        "Neon Garden",
        "Neon Genesis Example",
        "Garden of Neon",
    ]


def test_an_empty_or_blank_query_finds_nothing(conn):
    assert find(conn, "") == []
    assert find(conn, "   ") == []


def test_case_and_accents_do_not_matter(conn):
    assert titles(find(conn, "cafe orbit"), "anime") == ["Café Orbit"]
    assert titles(find(conn, "CAFÉ"), "anime") == ["Café Orbit"]
    assert titles(find(conn, "beyonce"), "artist") == ["Beyoncé"]
    assert titles(find(conn, "zoe example"), "book") == ["Quiet Letters"]


def test_punctuation_and_spacing_do_not_matter(conn):
    assert titles(find(conn, "neon-garden"), "anime")[:1] == ["Neon Garden"]
    assert titles(find(conn, "  neon   garden "), "anime")[:1] == ["Neon Garden"]


def test_a_title_matches_by_its_original_name_too(conn):
    assert titles(find(conn, "ネオン"), "anime") == ["Neon Garden"]
    assert titles(find(conn, "resume frontiere"), "film") == ["Neon Frontier Film"]
    assert titles(find(conn, "papier"), "tv") == ["Paper Series"]


def test_a_book_matches_by_its_author(conn):
    assert titles(find(conn, "ada example"), "book") == ["The Garden Atlas"]


def test_every_medium_is_searched(conn):
    found = find(conn, "neon")
    assert {g.medium for g in found} == {"anime", "film", "artist", "track"}
    assert titles(found, "film") == ["Neon Frontier Film"]
    assert titles(found, "artist") == ["Neon Ferry"]
    assert titles(found, "track") == ["Neon Lights"]
    assert titles(find(conn, "garden"), "book") == ["The Garden Atlas"]
    assert titles(find(conn, "paper"), "tv") == ["Paper Series"]


def test_the_group_with_the_best_match_comes_first(conn):
    found = find(conn, "neon")
    assert found[0].medium == "anime"  # holds an exact match
    assert [g.medium for g in found] == ["anime", "film", "artist", "track"]
    # Only a prefix match in the others, so the usual order applies; for "garden" the
    # book (prefix of nothing, contains) comes after the anime's prefix match.
    assert [g.medium for g in find(conn, "garden")] == ["anime", "book"]


def test_a_show_removed_from_my_list_is_not_found(conn):
    assert "Removed Neon Show" not in titles(find(conn, "removed"), "anime")
    assert titles(find(conn, "removed"), "anime") == []


def test_a_group_is_cut_to_the_limit_and_says_how_many_there_were(conn):
    group = next(g for g in find(conn, "neon", limit=2) if g.medium == "anime")
    assert [hit.title for hit in group.hits] == ["Neon", "Neon Garden"]
    assert group.total == 4


# -- adult shows ------------------------------------------------------------------


def test_an_adult_show_is_never_named_while_nsfw_is_off(conn):
    assert titles(find(conn, "velvet"), "anime") == []
    # Everything else with that word still shows: only the adult show is kept back.
    assert titles(find(conn, "velvet"), "artist") == ["Velvet Static"]


def test_an_adult_show_is_found_when_nsfw_is_included(conn):
    found = find(conn, "velvet hidden", include_nsfw=True)
    assert titles(found, "anime") == ["Velvet Hidden"]
    assert found[0].hits[0].art is None  # MAL's adult posters are never pictured


# -- what a result says -------------------------------------------------------------


def hit(conn, text, medium, **kwargs):
    for group in find(conn, text, **kwargs):
        if group.medium == medium:
            return group.hits[0]
    raise AssertionError(f"no {medium} for {text!r}")


def test_lines_say_how_i_rated_it_against_the_crowd(conn):
    assert hit(conn, "neon garden", "anime").line == "You 9 · MAL 8.1"
    assert hit(conn, "neon frontier", "film").line == "You 8.5 · TMDB 7.4"
    assert hit(conn, "paper series", "tv").line == "You 7 · TMDB 7.4"
    assert hit(conn, "garden atlas", "book").line == "Ada Example · You 4.5★ · Hardcover 4.1"


def test_a_title_i_have_not_scored_says_where_it_stands(conn):
    assert hit(conn, "plan show", "anime").line == "Plan to watch"
    assert hit(conn, "quiet letters", "book").line == "Zoë Example · Want to read · Hardcover 4.1"


def test_artists_and_tracks_say_how_often_i_played_them(conn):
    assert hit(conn, "neon ferry", "artist").line == "5 plays"
    assert hit(conn, "signal", "track").line == "Neon Ferry · 3 plays"
    assert hit(conn, "velvet static", "artist").line == "1 play"


def test_pictures_come_with_the_result(conn):
    assert (
        hit(conn, "neon garden", "anime").art == "https://cdn.myanimelist.net/images/anime/100.jpg"
    )
    assert hit(conn, "neon frontier", "film").art == "https://image.tmdb.org/t/p/w342/p200.jpg"
    assert hit(conn, "garden atlas", "book").art == "https://assets.hardcover.app/500.jpg"
    cover = "https://lastfm.freetls.fastly.net/i/u/300x300/harbor.jpg"
    assert hit(conn, "neon ferry", "artist").art == cover  # their most played album's cover
    assert hit(conn, "signal", "track").art == cover


def test_results_carry_what_the_details_window_needs(conn):
    anime = hit(conn, "neon garden", "anime")
    assert (anime.medium, anime.key) == ("anime", 100)
    artist = hit(conn, "neon ferry", "artist")
    assert artist.medium == "artist" and artist.key == "Neon Ferry"


# -- an index is built once and searched many times -----------------------------------


def test_an_index_gives_the_same_answers_as_a_one_off_search(conn):
    index = search.build(conn)
    assert index.search("neon", include_nsfw=False, limit=8) == find(conn, "neon")
    # The setting is applied when searching, so one index serves both.
    assert titles(index.search("velvet", include_nsfw=True, limit=8), "anime") == ["Velvet Hidden"]
    assert titles(index.search("velvet", include_nsfw=False, limit=8), "anime") == []


# -- the details window's reads -----------------------------------------------------------


def test_a_title_describes_itself_with_its_dates_and_a_link(conn):
    card = item_details.describe(conn, "anime", 100)
    assert card.title == "Neon Garden"
    facts = dict(card.facts)
    assert facts["My score"] == "9 of 10"
    assert facts["MAL average"].startswith("8.12")
    assert facts["Status"] == "Completed"
    assert facts["Started"] == "2024-01-02"
    assert facts["Finished"] == "2024-02-03"
    assert card.about == "A made-up story."
    assert card.link == "https://myanimelist.net/anime/100"
    assert card.link_label == "Open on MyAnimeList"


def test_an_adult_show_cannot_be_described_while_hidden(conn):
    assert item_details.describe(conn, "anime", 104) is None
    search_world.settings.set_value(conn, "include_nsfw", True)
    card = item_details.describe(conn, "anime", 104)
    assert card is not None and card.art is None


def test_films_shows_and_books_describe_themselves(conn):
    film = item_details.describe(conn, "film", 200)
    assert dict(film.facts)["My rating"] == "8.5 of 10"
    assert film.about == "A made-up plot."
    assert film.link == "https://www.themoviedb.org/movie/200"
    assert film.link_label == "Open on TMDB"
    show = item_details.describe(conn, "tv", 300)
    assert show.link == "https://www.themoviedb.org/tv/300"
    book = item_details.describe(conn, "book", 500)
    facts = dict(book.facts)
    assert facts["My rating"] == "4.5★"
    assert facts["Authors"] == "Ada Example"
    assert facts["Pages"] == "320"
    assert facts["Finished"] == "2025-01-20"
    assert book.link == "https://hardcover.app/books/book-500"
    assert book.link_label == "Open on Hardcover"


def test_an_artist_describes_their_plays_tracks_and_albums(conn):
    card = item_details.describe(conn, "artist", "Neon Ferry")
    facts = dict(card.facts)
    assert facts["Plays"] == "5"
    assert facts["First played"] == "2025-10-01"
    assert facts["Last played"] == "2025-10-03"
    assert [s.title for s in card.sections] == ["Top tracks", "Top albums"]
    tracks, albums = card.sections
    assert [(r.title, r.value) for r in tracks.rows] == [
        ("Signal 1", "3 plays"),
        ("Static 2", "2 plays"),
    ]
    assert [(r.title, r.value) for r in albums.rows] == [("Harbor Lights", "5 plays")]
    assert card.link == "https://www.last.fm/music/Neon+Ferry"
    assert card.link_label == "Open on Last.fm"
    assert card.art == "https://lastfm.freetls.fastly.net/i/u/300x300/harbor.jpg"


def test_a_track_describes_itself(conn):
    index = search.build(conn)
    track = index.search("signal", include_nsfw=False, limit=3)[0].hits[0]
    card = item_details.describe(conn, "track", track.key)
    assert card.title == "Signal 1"
    assert dict(card.facts)["Plays"] == "3"
    assert dict(card.facts)["Artist"] == "Neon Ferry"


def test_something_that_is_gone_describes_as_nothing(conn):
    assert item_details.describe(conn, "anime", 99999) is None
    assert item_details.describe(conn, "artist", "Nobody At All") is None


# -- speed, on the big made-up library ---------------------------------------------------------


def test_typing_is_fast_and_the_index_builds_quickly(library):  # noqa: F811
    win = library
    conn = win.ctx.connect(win.current_profile())
    try:
        started = time.perf_counter()
        index = search.build(conn)
        built = time.perf_counter() - started
        words = ["a", "ne", "star", "garden", "velvet ferry", "x", "hollow parade 1", "ii", "sig"]
        times = []
        answered = 0
        for word in words:
            for _ in range(5):
                started = time.perf_counter()
                found = index.search(word, include_nsfw=False, limit=5)
                times.append(time.perf_counter() - started)
            answered += any(g.total for g in found)
        assert answered >= 4  # most of these words are in the made-up library
        print(
            f"index build {built * 1000:.0f} ms; typed query median "
            f"{median(times) * 1000:.2f} ms, worst {max(times) * 1000:.2f} ms"
        )
        # The median is the speed; one slow query on a loaded machine (a garbage
        # collection, another test's thread) is not a regression, so the worst gets room.
        assert median(times) < 0.010
        assert max(times) < 0.100
        assert built < 5.0
        assert titles(index.search("example", include_nsfw=False, limit=5), "book")
    finally:
        conn.close()


# -- a result always has a title ------------------------------------------------------


def test_shown_title_falls_back_to_another_name_then_untitled():
    assert search.shown_title("  Spaced  ") == "Spaced"
    assert search.shown_title("", ["", "Original Title", "Other"]) == "Original Title"
    assert search.shown_title(None, [None, "   "]) == search.UNTITLED == "Untitled"


def test_a_result_with_a_blank_title_is_listed_by_another_name_or_untitled(conn):
    search_world.anime(conn, 160, "", en="", ja="Kuro Original", score=5)  # only a Japanese title
    search_world.anime(conn, 161, "", en="", ja=None, score=4)  # no name at all
    search_world.anime(conn, 162, "", en="", ja=None, score=3)  # only a synonym
    conn.execute(
        "UPDATE stg_mal_anime SET synonyms_json = ? WHERE mal_anime_id = 162", ('["kk synonym"]',)
    )
    assert titles(find(conn, "kuro original"), "anime") == ["Kuro Original"]
    assert titles(find(conn, "kk synonym"), "anime") == ["kk synonym"]
    assert titles(find(conn, "untitled"), "anime") == ["Untitled"]
    every = search.build(conn).search("a", include_nsfw=True, limit=500)
    assert all(hit.title.strip() for group in every for hit in group.hits)


def test_an_artists_sheet_starts_from_the_artist_not_from_every_play(conn):
    """Without a fixed order SQLite started from every Last.fm play: 1 s to open one
    artist on 150,000 plays. The plan starts from the creators table, whatever the
    counts say."""
    plan = [
        row[3]
        for row in conn.execute("EXPLAIN QUERY PLAN " + item_details.ARTIST_TRACKS_SQL, ("x",))
    ]
    assert plan[0].startswith("SCAN c"), plan


def test_a_genre_without_a_name_does_not_stop_the_films_page(conn):
    """TMDB can send a genre with no name: it is stored as null, and a tie with a named
    genre made the sorted genre list compare text with None."""
    from taste import screenstats

    conn.execute("UPDATE stg_tmdb_movies SET genres_json = '[\"Drama\", null]'")
    conn.execute("UPDATE stg_tmdb_tv SET genres_json = '[null, \"Drama\"]'")
    stats = screenstats.load(conn)
    assert [share.name for share in stats.genres] == ["Drama"]
