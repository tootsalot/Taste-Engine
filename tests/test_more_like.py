"""More like this (taste.recommend.more_like): the saved similar links as cards, most similar
first, with what I already have or hid left out; one ask of the service when nothing is
saved; and no error when it can't be asked. Fake HTTP only, on the made-up library in
tests/search_world.py plus a few linked titles that aren't in it."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from taste import credentials, enrich, settings
from taste.http_client import HttpClient
from taste.recommend import more_like
from taste.recommend.model import Rec
from taste.secrets_store import SecretStore
from taste.sources import hardcover
from taste.sources.hardcover_auth import Tokens
from tests import fake_hardcover, fake_recs, fake_tmdb, search_world
from tests.conftest import FakeKeyring, FakeTransport

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def linked_anime(conn, mal_id, title, mean=7.8, nsfw="white"):
    """A show I don't have, with its details fetched (as a suggestion's are)."""
    conn.execute(
        "INSERT INTO stg_mal_anime (mal_anime_id, title, media_type, num_episodes, "
        "start_season_year, community_mean, num_scoring_users, num_list_users, "
        "main_picture_url, nsfw_rating, loaded_at, synopsis) "
        "VALUES (?, ?, 'tv', 24, 2021, ?, 5000, 15000, ?, ?, ?, 'A made-up plot.')",
        (mal_id, title, mean, f"https://cdn.myanimelist.net/images/anime/{mal_id}.jpg", nsfw,
         search_world.NOW),
    )  # fmt: skip


def mal_links(conn, seed, links):
    conn.executemany(
        "INSERT INTO stg_mal_anime_recommendations (mal_anime_id, recommended_id, "
        "recommended_title, num_recommendations) VALUES (?, ?, ?, ?)",
        [(seed, i, f"Linked {i}", votes) for i, votes in links],
    )


class Services:
    """The fake services, and every request made of them."""

    def __init__(self):
        self.mal = fake_recs.FakeMal(details={})
        self.lastfm = fake_recs.FakeLastfmApi()
        self.tmdb = fake_tmdb.FakeTmdb()
        self.hardcover = fake_hardcover.FakeHardcover()
        self.transports: list[FakeTransport] = []

    def handler(self, url, params):
        if "myanimelist" in url:
            return self.mal(url, params)
        if "hardcover" in url:
            return self.hardcover(url, params)
        if "themoviedb" in url:
            return self.tmdb(url, params)
        return self.lastfm(url, params)

    def factory(self, secrets):
        transport = FakeTransport(self.handler)
        self.transports.append(transport)
        return HttpClient(transport, secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0)

    @property
    def requests(self) -> int:
        return sum(len(t.calls) for t in self.transports)


@pytest.fixture
def world(conn):
    search_world.seed(conn)
    store = SecretStore(backend=FakeKeyring())
    services = Services()

    def find(medium, key, title, now=NOW, **kwargs):
        return more_like.find(
            conn, "me", medium, str(key), title, store=store,
            client_factory=services.factory, now=now, **kwargs,
        )  # fmt: skip

    return conn, store, services, find


def connect(conn, store):
    store.set("me", "MAL_CLIENT_ID", "fake-mal-client-id")
    store.set("me", "LASTFM_API_KEY", "fake-lastfm-key-0123456789")
    store.set("me", "TMDB_READ_TOKEN", "fake-tmdb-read-token")
    store.set("me", "TMDB_USER_TOKEN", "fake-tmdb-user-token")
    settings.set_value(conn, "mal_username", "example_user")
    settings.set_value(conn, "lastfm_username", "example_user")
    credentials.save_hardcover(
        "me", store, Tokens("fake-hc-access", "fake-hc-refresh", "2099-01-01 00:00:00")
    )


def test_anime_lists_saved_links_by_votes_and_leaves_out_what_i_have(world):
    conn, store, services, find = world
    connect(conn, store)
    linked_anime(conn, 900, "Example Tide", mean=8.04)
    linked_anime(conn, 901, "Example Adult", nsfw="black")
    linked_anime(conn, 903, "Example Hidden")
    conn.execute("INSERT INTO rec_dismissed (kind, item_key, dismissed_at) VALUES "
                 "('anime', '903', '2026-10-01 10:00:00')")  # fmt: skip
    # 102 is on my list (scored), 105 on my Plan to Watch, 902 has no details yet.
    mal_links(conn, 100, [(900, 50), (901, 40), (102, 30), (105, 20), (902, 10), (903, 5)])
    result = find("anime", 100, "Neon Garden")
    assert [r.item_key for r in result.recs] == ["900", "105"]
    assert services.requests == 0  # links were saved: nothing asked
    tide, plan = result.recs
    assert tide.score == 8.04 and tide.facts["mal_mean"] == 8.04
    assert tide.reasons == ["50 MAL users who liked Neon Garden recommend it."]
    assert tide.subtitle == "TV · 2021 · 24 eps"
    assert tide.facts["like"] == {"seed": "Neon Garden", "medium": "anime"}
    assert tide.url == "https://myanimelist.net/anime/900"
    assert plan.badge == "On your Plan to Watch"
    assert result.linked == 6 and not result.asked and not result.unreachable
    assert more_like.note(result) == (
        "2 shows MyAnimeList links to Neon Garden, most similar first."
    )
    settings.set_value(conn, "include_nsfw", True)
    shown = [r.item_key for r in find("anime", 100, "Neon Garden").recs]
    assert shown == ["900", "901", "105"]


def test_anime_without_links_asks_mal_once(world):
    conn, store, services, find = world
    connect(conn, store)
    linked_anime(conn, 911, "Example Known")
    services.mal.details[103] = fake_recs.anime(
        103, "Garden of Neon", 7.5, ["Drama"], [],
        recommendations=[(911, "Example Known", 12), (912, "Example Unfetched", 3)],
    )  # fmt: skip
    result = find("anime", 103, "Garden of Neon")
    assert result.asked and services.mal.detail_calls == [103]
    assert [r.item_key for r in result.recs] == ["911"]
    assert result.recs[0].reasons == ["12 MAL users who liked Garden of Neon recommend it."]
    again = find("anime", 103, "Garden of Neon")
    assert not again.asked and services.mal.detail_calls == [103]


def test_no_links_and_asked_lately_is_not_asked_again(world):
    conn, store, services, find = world
    connect(conn, store)
    services.mal.details[106] = fake_recs.anime(106, "Neon", 7.0, ["Drama"], [])
    first = find("anime", 106, "Neon")
    assert first.asked and first.recs == [] and first.linked == 0
    assert more_like.note(first) == "MyAnimeList has nothing linked to Neon yet."
    find("anime", 106, "Neon", now=NOW + timedelta(days=5))
    assert services.mal.detail_calls == [106]
    find("anime", 106, "Neon", now=NOW + timedelta(days=more_like.ASK_AGAIN_DAYS + 1))
    assert services.mal.detail_calls == [106, 106]


def test_a_service_that_cant_be_asked_never_raises(world):
    conn, _store, services, find = world  # nothing connected
    result = find("anime", 103, "Garden of Neon")
    assert result.unreachable and not result.asked and result.recs == []
    assert services.requests == 0
    assert more_like.note(result) == (
        "Couldn't ask MyAnimeList about Garden of Neon just now. Try again in a moment."
    )


def test_films_follow_tmdb_order_and_skip_rated_and_japanese_animation(world):
    conn, store, services, find = world
    connect(conn, store)
    conn.execute(
        "INSERT INTO stg_tmdb_movies (tmdb_id, title, release_date, runtime, vote_average, "
        "vote_count, poster_path, genres_json, directors_json, original_language, fetched_at) "
        "VALUES (210, 'Example Harbor Film', '2019-02-02', 95, 7.1, 800, '/p210.jpg', "
        "'[\"Drama\"]', '[{\"name\": \"Example Maker\"}]', 'en', ''), "
        "(211, 'Example Anime Film', '2019-02-02', 95, 8.0, 800, '/p211.jpg', "
        "'[\"Animation\"]', '[]', 'ja', '')"
    )
    conn.executemany(
        "INSERT INTO stg_tmdb_movie_recommendations (tmdb_id, recommended_id, "
        "recommended_title, position) VALUES (900, ?, ?, ?)",
        [(211, "Example Anime Film", 0), (200, "Neon Frontier Film", 1),
         (210, "Example Harbor Film", 2)],
    )  # fmt: skip
    result = find("film", 900, "Example Seed Film")
    assert [r.item_key for r in result.recs] == ["210"]
    harbor = result.recs[0]
    assert harbor.subtitle == "2019 · 1h 35m · Example Maker"
    assert harbor.facts["tmdb_mean"] == 7.1 and harbor.score == 7.1
    assert harbor.reasons == ["TMDB recommends it alongside Example Seed Film."]
    assert services.requests == 0


def test_a_film_without_links_asks_tmdb_once(world):
    conn, store, services, find = world
    connect(conn, store)
    result = find("film", 11, "Example Night Train")
    assert result.asked
    assert [r.title for r in result.recs] == ["Example Candidate Film", "Example Second Pick"]
    asked = [c for c in services.tmdb.calls if c[1].endswith("/recommendations")]
    assert asked == [("GET", "/3/movie/11/recommendations")]
    find("film", 11, "Example Night Train")
    assert len([c for c in services.tmdb.calls if c[1].endswith("/recommendations")]) == 1


def test_books_follow_similar_order_and_keep_want_to_read(world):
    conn, store, services, find = world
    connect(conn, store)
    search_world.book(conn, 600, "Example Linked Book", "Ida Example", None)
    conn.execute("DELETE FROM stg_hardcover_user_books WHERE book_id = 600")  # not mine
    conn.execute(
        "UPDATE stg_hardcover_books SET similar_json = ? WHERE book_id = 500",
        (json.dumps([600, 500, 501, 601]),),
    )
    result = find("book", 500, "The Garden Atlas")
    assert [r.item_key for r in result.recs] == ["600", "501"]
    assert result.recs[0].reasons == ["Hardcover lists it as similar to The Garden Atlas."]
    assert result.recs[0].score == 4.1
    assert result.recs[1].badge == "On your Want to Read"
    assert services.requests == 0


def test_a_book_without_links_asks_hardcover_for_it_and_its_similar_books(world):
    conn, store, services, find = world
    connect(conn, store)
    catalog = services.hardcover.catalog
    catalog[700] = fake_hardcover.book(700, "Example Seed Book", (7, "Ana"), similar=[701, 702])
    catalog[701] = fake_hardcover.book(701, "Example First Similar", (8, "Bo"))
    catalog[702] = fake_hardcover.book(702, "Example Second Similar", (9, "Cy"))
    result = find("book", 700, "Example Seed Book")
    assert result.asked
    assert [r.title for r in result.recs] == ["Example First Similar", "Example Second Similar"]
    assert [c for c in services.hardcover.calls if c.startswith("books")] == [
        "books:1",
        "books:2",
    ]
    find("book", 700, "Example Seed Book")
    assert len([c for c in services.hardcover.calls if c.startswith("books")]) == 2


def test_the_similar_query_asks_for_similar_books():
    assert "cached_similar_book_ids" in hardcover.SIMILAR
    assert "cached_similar_book_ids" not in hardcover.BOOKS


def test_artists_without_links_ask_lastfm_and_leave_out_what_i_play(world):
    conn, store, services, find = world
    connect(conn, store)
    result = find("artist", "Example Seed One", "Example Seed One")
    assert result.asked
    assert ("artist.getsimilar", "Example Seed One") in services.lastfm.calls
    assert [r.title for r in result.recs] == [
        "Example Seed Two",
        "Example New X",
        "Example Dismissed Z",
        "Example New Y",
    ]
    first = result.recs[0]
    assert first.facts["best_match"] == 0.9 and first.kind == "artist"
    assert first.reasons == ["Last.fm rates it a 90% match for Example Seed One."]
    assert first.url == "https://www.last.fm/music/Example+Seed+Two"
    conn.execute(
        "INSERT INTO stg_lastfm_similar_artists (artist_key, similar_key, similar_name, match) "
        "VALUES (?, 'neon ferry', 'Neon Ferry', 0.99)",
        (enrich.artist_key("Example Seed One"),),
    )
    again = find("artist", "Example Seed One", "Example Seed One")
    assert not again.asked
    assert "Neon Ferry" not in [r.title for r in again.recs]  # I play them


@pytest.mark.parametrize(
    ("list_kind", "rec", "expected"),
    [
        ("anime", Rec("anime", "100", "Neon Garden"), ("anime", "100")),
        ("book", Rec("book", "500", "The Garden Atlas"), ("book", "500")),
        ("music_discover", Rec("artist", "neon ferry", "Neon Ferry"), ("artist", "Neon Ferry")),
        ("music_rediscover", Rec("artist", "neon ferry", "Neon Ferry"), ("artist", "Neon Ferry")),
        (
            "everything",
            Rec("film", "film:200", "Neon Frontier Film",
                facts={"list_kind": "film", "source_item_key": "200"}),
            ("film", "200"),
        ),
        ("everything", Rec("film", "film:x", "Odd", facts={"list_kind": "film"}), None),
    ],
)  # fmt: skip
def test_medium_of_a_pick(list_kind, rec, expected):
    assert more_like.medium_of(list_kind, rec) == expected


def test_note_when_everything_linked_is_already_mine():
    result = more_like.Result("book", "500", "The Garden Atlas", linked=3)
    assert more_like.note(result) == (
        "Everything Hardcover links to The Garden Atlas is already in your library, hidden, "
        "or not looked up yet."
    )
