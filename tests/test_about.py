"""The About text a details sheet fetches when it is missing (taste.about): what the cache
says, what one request fills in, that an answer is asked for once, and that a missing key,
an outage, or a title the service has nothing for never raises. Fake HTTP only, on the small
made-up library in tests/search_world.py with its synopses and descriptions taken out."""

from datetime import datetime, timedelta, timezone

import pytest

from taste import about, credentials, enrich, item_details, local_time, search, settings
from taste.http_client import HttpClient
from taste.secrets_store import SecretStore
from taste.sources.hardcover_auth import Tokens
from tests import fake_hardcover, fake_recs, search_world
from tests.conftest import FakeKeyring, FakeResponse, FakeTransport

NOW = datetime.now(timezone.utc)  # the sheet reads the clock itself


class World:
    """The library, the fake services, and a way to count what was asked of them."""

    def __init__(self, conn, store) -> None:
        self.conn = conn
        self.store = store
        details = {
            100: fake_recs.anime(100, "Neon Garden", 8.1, ["Drama"], []),
            101: fake_recs.anime(101, "Kafe Orbit", 7.0, ["Drama"], []),
            102: fake_recs.anime(102, "Neon Genesis Example", 7.0, ["Drama"], []),
        }
        details[101]["synopsis"] = ""  # MAL has no synopsis for this one
        self.mal = fake_recs.FakeMal(details=details, missing=[108])
        self.lastfm = fake_recs.FakeLastfmApi()
        self.hardcover = fake_hardcover.FakeHardcover()
        self.hardcover.catalog[500] = fake_hardcover.book(500, "The Garden Atlas", (1, "Ada"))
        self.hardcover.catalog[501] = fake_hardcover.book(501, "Quiet Letters", (2, "Zoe"))
        self.hardcover.catalog[501]["description"] = None
        self.transports: list[FakeTransport] = []

    def handler(self, url, params):
        if "myanimelist" in url:
            return self.mal(url, params)
        if "hardcover" in url:
            return self.hardcover(url, params)
        return self.lastfm(url, params)

    def factory(self, secrets):
        transport = FakeTransport(self.handler)
        self.transports.append(transport)
        return HttpClient(transport, secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0)

    @property
    def requests(self) -> int:
        return sum(len(t.calls) for t in self.transports)

    def fetch(self, medium, key, now=NOW):
        return about.fetch(
            self.conn, "me", medium, key, store=self.store, client_factory=self.factory, now=now
        )


def connect_everything(conn, store) -> None:
    store.set("me", "MAL_CLIENT_ID", "fake-mal-client-id")
    store.set("me", "LASTFM_API_KEY", "fake-lastfm-key-0123456789")
    settings.set_value(conn, "mal_username", "example_user")
    settings.set_value(conn, "lastfm_username", "example_user")
    credentials.save_hardcover(
        "me", store, Tokens("fake-hc-access", "fake-hc-refresh", "2099-01-01 00:00:00")
    )


@pytest.fixture
def world(conn):
    search_world.seed(conn)
    conn.execute("UPDATE stg_mal_anime SET synopsis = NULL")
    conn.execute("UPDATE stg_hardcover_books SET description = NULL")
    search_world.anime(conn, 108, "Gone From Mal", score=6, synopsis=None)
    search_world.music(conn, "Example Unknown", "Nothing Song", 1)
    local_time.refresh(conn)
    store = SecretStore(backend=FakeKeyring())
    connect_everything(conn, store)
    return World(conn, store)


def sheet(conn, medium, key):
    return item_details.describe(conn, medium, key)


# -- anime ---------------------------------------------------------------------------------


def test_a_show_without_a_synopsis_is_worth_asking_for(world):
    card = sheet(world.conn, "anime", 100)
    assert card.about == "" and card.about_fetch
    assert card.about_missing == "MyAnimeList has no synopsis for this one."


def test_one_request_fills_a_synopsis_and_it_is_asked_once(world):
    found = world.fetch("anime", 100)
    assert found.text == "A made-up story about Neon Garden."
    assert world.mal.detail_calls == [100]
    card = sheet(world.conn, "anime", 100)
    assert card.about == found.text and not card.about_fetch
    # The row is the one enrichment keeps, so enrichment doesn't fetch it again.
    assert enrich._needs_details(world.conn, [100], NOW) == []
    assert about.cached(world.conn, "anime", 100, NOW).pending is False


def test_a_show_mal_has_no_synopsis_for_is_recorded_and_not_asked_again(world):
    found = world.fetch("anime", 101)
    assert found.text == "" and found.pending is False
    card = sheet(world.conn, "anime", 101)
    assert not card.about and not card.about_fetch
    assert world.mal.detail_calls == [101]
    # Thirty days on, it is worth asking again.
    later = NOW + timedelta(days=about.ASK_AGAIN_DAYS + 1)
    assert about.cached(world.conn, "anime", 101, later).pending is True


def test_a_show_mal_no_longer_has_is_noted_and_not_asked_again(world):
    found = world.fetch("anime", 108)
    assert found.text == "" and found.pending is False
    assert world.mal.detail_calls == [108]
    row = world.conn.execute(
        "SELECT unavailable_at FROM stg_mal_anime_details WHERE mal_anime_id = 108"
    ).fetchone()
    assert row["unavailable_at"]


def test_details_fetched_before_synopses_existed_are_fetched_once_more(world):
    world.conn.execute(
        "INSERT INTO stg_mal_anime_details (mal_anime_id, fetched_at, fields_version) "
        "VALUES (100, '2026-10-13 10:00:00', 1)"
    )
    assert about.cached(world.conn, "anime", 100, NOW).pending is True
    assert world.fetch("anime", 100).text


def test_no_mal_key_means_no_request_and_nothing_recorded(world):
    world.store.delete("me", "MAL_CLIENT_ID")
    found = world.fetch("anime", 100)
    assert found.pending and found.text == ""
    assert world.requests == 0
    assert world.conn.execute("SELECT COUNT(*) FROM stg_mal_anime_details").fetchone()[0] == 0


def test_an_outage_records_nothing_so_the_next_open_asks_again(world):
    world.mal.details = {}
    world.mal.missing = set()

    def down(url, params):
        return FakeResponse(503, {})

    world.handler = down
    found = world.fetch("anime", 100)
    assert found.pending and found.text == ""
    assert world.conn.execute("SELECT COUNT(*) FROM stg_mal_anime_details").fetchone()[0] == 0


def test_the_request_is_logged_as_enrichment_not_a_sync(world):
    world.fetch("anime", 100)
    modes = {r[0] for r in world.conn.execute("SELECT mode FROM sync_runs WHERE source = 'mal'")}
    assert "enrich" in modes
    assert world.conn.execute("SELECT status FROM sync_runs WHERE mode = 'enrich'").fetchone()[
        0
    ] == ("success")


# -- books ---------------------------------------------------------------------------------


def test_a_book_without_a_description_is_fetched_once(world):
    card = sheet(world.conn, "book", 500)
    assert card.about == "" and card.about_fetch
    found = world.fetch("book", 500)
    assert found.text == "A made-up book called The Garden Atlas."
    assert world.hardcover.calls == ["books:1"]
    assert not sheet(world.conn, "book", 500).about_fetch
    # The library's own fields survived the details lookup.
    assert dict(sheet(world.conn, "book", 500).facts)["My rating"] == "4.5★"


def test_a_book_with_no_description_is_recorded_as_a_miss(world):
    found = world.fetch("book", 501)
    assert found.text == "" and found.pending is False
    assert not sheet(world.conn, "book", 501).about_fetch
    assert world.hardcover.calls == ["books:1"]
    assert about.cached(world.conn, "book", 501, NOW).pending is False


def test_a_book_is_not_fetched_without_a_hardcover_account(world):
    credentials.forget_hardcover("me", world.store)
    found = world.fetch("book", 500)
    assert found.pending and world.requests == 0


# -- artists and tracks --------------------------------------------------------------------


def test_an_artist_bio_is_fetched_as_plain_text_once(world):
    assert sheet(world.conn, "artist", "Neon Ferry").about_fetch
    found = world.fetch("artist", "Neon Ferry")
    assert found.text == "Neon Ferry is a made-up band & friends."
    assert world.lastfm.calls == [("artist.getinfo", "Neon Ferry")]
    assert not sheet(world.conn, "artist", "Neon Ferry").about_fetch


def test_an_artist_last_fm_does_not_know_is_a_recorded_miss(world):
    found = world.fetch("artist", "Example Unknown")
    assert found.text == "" and found.pending is False
    card = sheet(world.conn, "artist", "Example Unknown")
    assert not card.about_fetch
    assert card.about_missing == "Last.fm has no bio for this artist."


def track_id(conn, text):
    index = search.build(conn)
    return index.search(text, include_nsfw=False, limit=3)[0].hits[0].key


def test_a_track_shows_last_fm_s_description_of_it(world):
    world.lastfm.wikis["Signal 1"] = 'A made-up song. <a href="https://x">Read more on Last.fm</a>'
    key = track_id(world.conn, "signal")
    found = world.fetch("track", key)
    assert found.text == "A made-up song." and found.title == "About"
    assert world.lastfm.track_calls == [("Neon Ferry", "Signal 1")]
    assert world.lastfm.calls == []  # no need for the artist's bio
    card = sheet(world.conn, "track", key)
    assert card.about == "A made-up song." and not card.about_fetch


def test_a_track_without_a_description_shows_its_artist_s_bio(world):
    key = track_id(world.conn, "signal")
    found = world.fetch("track", key)
    assert found.title == "About the artist"
    assert found.text == "Neon Ferry is a made-up band & friends."
    before = world.requests
    card = sheet(world.conn, "track", key)
    assert card.about_title == "About the artist" and not card.about_fetch
    # Opening it again, or another track of the same artist, asks for nothing more.
    other = track_id(world.conn, "static")
    assert world.fetch("track", other).text == found.text
    assert world.requests == before + 1  # only the other track's own description


def test_a_track_with_no_text_anywhere_is_recorded_and_not_asked_again(world):
    key = track_id(world.conn, "nothing song")
    found = world.fetch("track", key)
    assert found.text == "" and found.pending is False
    card = sheet(world.conn, "track", key)
    assert not card.about_fetch and card.about_missing.startswith("Last.fm has no description")
    before = world.requests
    assert about.cached(world.conn, "track", key, NOW).pending is False
    assert world.requests == before


def test_a_track_length_already_known_is_kept(world):
    key = track_id(world.conn, "signal")
    names = about.track_names(world.conn, key)
    world.conn.execute(
        "INSERT INTO stg_lastfm_track_info (track_key, artist_name, track_name, duration_ms, "
        "fetched_at) VALUES (?, ?, ?, 111000, '2026-10-01 00:00:00')",
        (names[0], names[1], names[2]),
    )
    world.lastfm.lengths["Signal 1"] = 222_000
    world.fetch("track", key)
    row = world.conn.execute(
        "SELECT duration_ms, wiki_checked_at FROM stg_lastfm_track_info WHERE track_key = ?",
        (names[0],),
    ).fetchone()
    assert row["duration_ms"] == 111_000 and row["wiki_checked_at"]


def test_the_older_database_gets_the_new_columns(tmp_path):
    from taste import db

    path = tmp_path / "old.db"
    conn = db.connect(path)
    conn.execute("DROP TABLE stg_lastfm_track_info")
    conn.execute(
        "CREATE TABLE stg_lastfm_track_info (track_key TEXT NOT NULL PRIMARY KEY, "
        "artist_name TEXT NOT NULL, track_name TEXT NOT NULL, duration_ms INTEGER, "
        "fetched_at TEXT NOT NULL)"
    )
    conn.execute("PRAGMA user_version = 0")
    conn.close()
    conn = db.connect(path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(stg_lastfm_track_info)")}
    assert {"wiki", "wiki_checked_at"} <= columns
    conn.close()


def test_a_tracks_sheet_says_it_is_a_track(world):
    card = sheet(world.conn, "track", track_id(world.conn, "signal"))
    assert card.medium == "track"  # it said "artist"; both are drawn in music's color
