"""TMDB: connecting an account, reading my ratings and lists, and details. Fake API."""

import json
import re

from taste import db, runner
from taste.sources import tmdb
from taste.sources.tmdb import TmdbSettings
from tests import fake_tmdb
from tests.conftest import FakeResponse
from tests.fake_tmdb import ACCOUNT, READ_TOKEN, USER_TOKEN, FakeTmdb

CFG = TmdbSettings(READ_TOKEN, USER_TOKEN, ACCOUNT)


def client_for(make_client, fake):
    client, transport = make_client(fake)
    client.secrets += [READ_TOKEN, USER_TOKEN]
    return client, transport


def test_connecting_an_account_takes_two_steps(make_client):
    fake = FakeTmdb()
    client, transport = client_for(make_client, fake)
    request = tmdb.request_token(client, READ_TOKEN)
    assert tmdb.APPROVE_URL.format(request).startswith("https://www.themoviedb.org/auth/access")
    assert tmdb.access_token(client, READ_TOKEN, request) == (USER_TOKEN, ACCOUNT)
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {READ_TOKEN}"
    fake.approved = False
    try:
        tmdb.access_token(client, READ_TOKEN, request)
    except tmdb.ApiError as exc:
        assert "Not approved" in str(exc) and READ_TOKEN not in str(exc)
    else:
        raise AssertionError("an unapproved request must fail")


def test_a_sync_reads_ratings_lists_and_details(conn, make_client):
    fake = FakeTmdb(page_size=2)  # several pages, as a bigger account would have
    client, _ = client_for(make_client, fake)
    result = tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert (result.status, result.rated, result.inserted) == ("success", 5, 5)
    ratings = conn.execute(
        "SELECT i.media_type, i.title, r.raw_score, r.scale_min, r.scale_max FROM core_ratings r "
        "JOIN core_items i ON i.item_id = r.item_id WHERE r.source = 'tmdb' ORDER BY i.title"
    ).fetchall()
    assert [tuple(r) for r in ratings][:2] == [
        ("film", "Example Glass Sky", 8.0, 0.5, 10.0),
        ("tv_show", "Example Harbor Series", 8.5, 0.5, 10.0),
    ]
    # "Rated" events at the time TMDB says I rated it, never called watching.
    events = conn.execute(
        "SELECT source_event_key, event_type, occurred_at_utc FROM core_behavior_events "
        "WHERE source = 'tmdb' ORDER BY source_event_key"
    ).fetchall()
    assert ("movie:11:rated", "rated", "2026-09-12 20:15:00") in [tuple(e) for e in events]
    # Details: directors, genres, posters, and the community average.
    night = conn.execute("SELECT * FROM stg_tmdb_movies WHERE tmdb_id = 11").fetchone()
    assert night["runtime"] == 110 and json.loads(night["directors_json"])[0]["name"] == (
        "Ida Director"
    )
    poster = conn.execute(
        "SELECT url FROM core_item_images WHERE source = 'tmdb' AND url LIKE '%poster11%'"
    ).fetchone()
    assert poster[0] == "https://image.tmdb.org/t/p/w342/poster11.jpg"
    lists = conn.execute(
        "SELECT i.title, c.curation_type FROM core_curation c JOIN core_items i "
        "ON i.item_id = c.item_id WHERE c.source = 'tmdb' ORDER BY i.title, c.curation_type"
    ).fetchall()
    assert [tuple(r) for r in lists] == [
        ("Example Candidate Film", "watchlist"),
        ("Example Night Train", "favorite"),
        ("Example Watchlist Series", "watchlist"),
    ]
    # Keys never reach the raw layer.
    raw = " ".join(
        r[0] for r in conn.execute("SELECT request_params || payload FROM raw_api_pages")
    )
    assert READ_TOKEN not in raw and USER_TOKEN not in raw and ACCOUNT not in raw


def test_a_rating_removed_on_tmdb_goes_from_core(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    fake.ratings = [r for r in fake.ratings if r[1] != 12]
    result = tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert result.removed == 1
    titles = [
        r[0]
        for r in conn.execute(
            "SELECT i.title FROM core_ratings r JOIN core_items i ON i.item_id = r.item_id "
            "WHERE r.source = 'tmdb'"
        )
    ]
    assert "Example Paper Moon" not in titles
    assert conn.execute(
        "SELECT removed_at FROM stg_tmdb_account_ratings WHERE tmdb_id = 12"
    ).fetchone()[0]


def test_sync_everything_leaves_tmdb_out_until_it_is_connected(conn, make_client):
    from taste.secrets_store import SecretStore

    store = SecretStore(backend=None)
    lines = []
    results = runner.sync_sources(conn, "me", "all", store=store, out=lines.append)
    assert "tmdb" not in results  # never set up: not a failure
    assert runner.sync_sources(conn, "me", "tmdb", store=store, out=lines.append) == {"tmdb": False}
    assert any("TMDB needs" in line for line in lines)


def test_film_suggestions_start_from_the_films_i_liked(conn, make_client):
    from taste import recommend

    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    # My average is 7.125, so Night Train (9) and Glass Sky (8) are the seeds.
    assert tmdb.recommendation_seeds(conn, "movie") == [11, 13]
    assert tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None) == 2
    assert tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None) == 0  # cached
    recs, metrics = recommend.film_recommendations(conn)
    by_title = {r.title: r for r in recs}
    # Rated Already is a recommendation too, but I rated it: never suggested.
    assert set(by_title) == {"Example Candidate Film", "Example Second Pick"}
    pick = by_title["Example Candidate Film"]
    assert pick.badge == "On your watchlist"
    assert pick.url == "https://www.themoviedb.org/movie/21"
    assert pick.image_url == "https://image.tmdb.org/t/p/w342/poster21.jpg"
    assert pick.subtitle == "2022 · 1h 50m · Ida Director"
    assert pick.reasons == [
        "You loved Example Night Train. This one is a lot like it.",
        "You often like drama films.",
    ]
    assert pick.facts["tmdb_mean"] == 7.6 and metrics["rated"] == 4
    recommend.dismiss(conn, "film", "21")
    recs, _ = recommend.film_recommendations(conn)
    assert [r.title for r in recs] == ["Example Second Pick"]


def test_a_sync_fetches_details_only_for_titles_on_my_account(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None)
    # A candidate known only from a recommendations list, never fetched in detail.
    conn.execute("UPDATE stg_tmdb_movies SET fetched_at = '' WHERE tmdb_id = 22")
    fake.calls.clear()
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert ("GET", "/3/movie/22") not in fake.calls  # that's the refresh's job, not a sync's


def test_a_title_gone_from_tmdb_isnt_asked_for_again_every_sync(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    # Its details are due again, but TMDB has removed it (404).
    conn.execute("UPDATE stg_tmdb_movies SET fetched_at = '' WHERE tmdb_id = 12")
    fake.gone = {("movie", 12)}
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    assert ("GET", "/3/movie/12") in fake.calls
    fake.calls.clear()
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert ("GET", "/3/movie/12") not in fake.calls  # noted, like MAL's removed shows


def test_film_picks_skip_unreleased_films_and_doubt_thin_averages(conn, make_client):
    from datetime import date

    from taste import recommend

    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None)
    today = date(2026, 10, 16)
    conn.execute("UPDATE stg_tmdb_movies SET release_date = '2026-12-18' WHERE tmdb_id = 22")
    recs, _ = recommend.film_recommendations(conn, today)
    assert [r.title for r in recs] == ["Example Candidate Film"]  # not out yet: left out

    def predicted(votes: int) -> float:
        conn.execute(
            "UPDATE stg_tmdb_movies SET vote_average = 9.5, vote_count = ? WHERE tmdb_id = 21",
            (votes,),
        )
        recs, _ = recommend.film_recommendations(conn, today)
        return next(r.score for r in recs if r.item_key == "21")

    # 9.5 from 300 early votes counts for much less than 9.5 from 30,000.
    assert predicted(300) < predicted(30_000) - 0.5
    pick = next(r for r in recommend.film_recommendations(conn, today)[0] if r.item_key == "21")
    assert pick.facts["tmdb_mean"] == 9.5  # the card still shows TMDB's own number


def test_a_thin_average_is_pulled_toward_the_typical_one():
    from taste import recommend

    typical = 6.9
    assert recommend.shrunk(9.1, 0, typical) == typical
    assert recommend.shrunk(9.1, recommend.FILM_PRIOR_VOTES, typical) == (9.1 + typical) / 2
    assert abs(recommend.shrunk(9.1, 1_000_000, typical) - 9.1) < 0.01


def test_film_caution_is_a_setting(conn, make_client):
    from datetime import date

    from taste import recommend, settings

    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None)
    conn.execute(
        "UPDATE stg_tmdb_movies SET vote_average = 9.5, vote_count = 300 WHERE tmdb_id = 21"
    )
    today = date(2026, 10, 16)

    def pick() -> float:
        recs, _ = recommend.film_recommendations(conn, today)
        return next(r.score for r in recs if r.item_key == "21")

    cautious = pick()
    settings.set_value(conn, "film_prior_votes", 0)  # trust every average as it is
    assert pick() > cautious + 0.5
    assert "film_prior_votes" in recommend.REC_SETTINGS  # changing it recomputes the lists


def test_the_approval_link_keeps_the_token_one_value_on_tmdb():
    """2.5: TMDB's token goes into the link encoded, so odd characters can't change it."""
    import urllib.parse

    url = tmdb.approve_url("abc&next=https://example.com/#x")
    parts = urllib.parse.urlsplit(url)
    assert (parts.scheme, parts.hostname) == ("https", "www.themoviedb.org")
    assert parts.path == "/auth/access"
    assert urllib.parse.parse_qs(parts.query) == {
        "request_token": ["abc&next=https://example.com/#x"]
    }
    assert parts.fragment == ""


def test_a_page_without_results_fails_the_sync_and_keeps_every_rating(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)

    def broken(url, params):
        response = fake(url, params)
        if "/rated" in url:
            response._body.pop("results")
        return response

    broken_client, _ = client_for(make_client, broken)
    result = tmdb.sync(conn, broken_client, CFG, out=lambda m: None)
    assert result.status == "failed"
    assert conn.execute(
        "SELECT COUNT(*) FROM stg_tmdb_account_ratings WHERE removed_at IS NULL"
    ).fetchone()[0] == len(fake.ratings)


def test_a_list_past_the_page_limit_removes_nothing(conn, make_client, monkeypatch):
    fake = FakeTmdb(page_size=1)
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    monkeypatch.setattr(tmdb, "MAX_PAGES", 1)  # the films' rated list has 4 pages now
    result = tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert result.status == "success" and result.removed == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM stg_tmdb_account_ratings WHERE removed_at IS NULL"
    ).fetchone()[0] == len(fake.ratings)


def test_a_removal_between_pages_doesnt_drop_the_entry_that_moved_up(conn, make_client):
    fake = FakeTmdb(page_size=2)
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    reads = {"n": 0}

    def shifting(url, params):
        # Film 11 is removed on TMDB after page 1 of the first read, so film 13 moves
        # from page 2 to page 1 and the first read sees it on neither page.
        if url.endswith("/movie/rated"):
            reads["n"] += 1
            if reads["n"] == 2:
                fake.ratings = [r for r in fake.ratings if r[1] != 11]
        return fake(url, params)

    shifting_client, _ = client_for(make_client, shifting)
    result = tmdb.sync(conn, shifting_client, CFG, out=lambda m: None)
    assert result.removed == 0  # 11 was read before it went; 13 was found again

    def removed():
        return {
            r[0]
            for r in conn.execute(
                "SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE removed_at IS NOT NULL"
            )
        }

    assert removed() == set()
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).removed == 1
    assert removed() == {11}


def test_tmdb_sync_and_enrichment_set_a_short_interval(conn, make_client):
    client, _ = client_for(make_client, FakeTmdb())
    assert client.min_interval == 0.3  # the client's default, which was the bottleneck
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert client.min_interval == tmdb.MIN_INTERVAL == 0.05
    enricher, _ = client_for(make_client, FakeTmdb())
    tmdb.enrich_recommendations(conn, enricher, CFG, out=lambda m: None)
    assert enricher.min_interval == tmdb.MIN_INTERVAL
    quick, _ = make_client(FakeTmdb(), min_interval=0.01)
    quick.secrets += [READ_TOKEN, USER_TOKEN]
    tmdb.sync(conn, quick, CFG, out=lambda m: None)
    assert quick.min_interval == 0.01  # a client already faster stays faster


def test_a_429_still_waits_after_the_interval_is_shortened(conn, make_client, sleeper):
    from tests.conftest import FakeResponse

    fake = FakeTmdb()
    calls = []

    def handler(url, params):
        calls.append(url)
        if len(calls) == 1:
            return FakeResponse(429, {}, headers={"Retry-After": "10"})
        return fake(url, params)

    client, _ = client_for(make_client, handler)
    result = tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert result.status == "success"
    assert client.min_interval == tmdb.MIN_INTERVAL
    assert 10.0 in sleeper.delays  # Retry-After still wins over the short spacing


def _many_films(count, first_id=1000):
    catalog = {
        ("movie", first_id + i): fake_tmdb.movie(
            first_id + i, f"Example Film {i}", 7.0, ["Drama"], "Ida Director"
        )
        for i in range(count)
    }
    ratings = [("movie", i, 7.0, "2026-01-01T00:00:00.000Z") for _, i in catalog]
    return catalog, ratings


def _detail_calls(fake):
    return [int(p.rsplit("/", 1)[1]) for m, p in fake.calls if re.fullmatch(r"/3/movie/\d+", p)]


def test_a_full_sync_refreshes_at_most_a_batch_of_stale_titles(conn, make_client):
    catalog, ratings = _many_films(150)
    fake = FakeTmdb(ratings=ratings, catalog=catalog, watchlist=[], favorites=[])
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    # All 150 are stale; the highest ids are the oldest.
    for i in range(150):
        conn.execute(
            "UPDATE stg_tmdb_movies SET fetched_at = ? WHERE tmdb_id = ?",
            (f"2020-01-01 00:{i // 60:02d}:{i % 60:02d}", 1149 - i),
        )
    fake.calls.clear()
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert sorted(_detail_calls(fake)) == list(range(1149 - 59, 1150))
    fake.calls.clear()
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    assert sorted(_detail_calls(fake)) == list(range(1149 - 119, 1149 - 59))


def test_new_and_keywordless_titles_are_always_fetched(conn, make_client):
    catalog, ratings = _many_films(80)
    fake = FakeTmdb(ratings=ratings[:70], catalog=catalog, watchlist=[], favorites=[])
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    conn.execute("UPDATE stg_tmdb_movies SET fetched_at = '2020-01-01 00:00:00'")
    conn.execute(
        "UPDATE stg_tmdb_movies SET fetched_at = '2026-01-01 00:00:00', keywords_json = NULL "
        "WHERE tmdb_id IN (1000, 1001, 1002)"
    )
    fake.ratings = ratings  # ten titles I rate after the first sync
    fake.calls.clear()
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    fetched = set(_detail_calls(fake))
    assert set(range(1070, 1080)) <= fetched and {1000, 1001, 1002} <= fetched
    assert len(fetched) == 60 + 10 + 3


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27): ids, odd values, and tokens
# ---------------------------------------------------------------------------


def test_the_account_id_is_one_path_segment(conn, make_client):
    fake = FakeTmdb()
    client, transport = client_for(make_client, fake)
    tmdb.sync(conn, client, TmdbSettings(READ_TOKEN, USER_TOKEN, "a/../b?c"), out=lambda m: None)
    account_urls = [c["url"] for c in transport.calls if "/4/account/" in c["url"]]
    assert account_urls and all("/4/account/a%2F..%2Fb%3Fc/" in u for u in account_urls)


class OddTmdb(FakeTmdb):
    """FakeTmdb, with `change(kind, path, results)` editing each account list page."""

    def __init__(self, change, **kwargs):
        super().__init__(**kwargs)
        self.change = change

    def __call__(self, url, params):
        response = super().__call__(url, params)
        body = response._body
        if "/4/account/" in url and isinstance(body, dict) and "results" in body:
            body["results"] = self.change(url, [dict(r) for r in body["results"]])
        return response


def edit_movie(tmdb_id, **fields):
    def change(url, results):
        if not url.endswith("/movie/rated"):
            return results
        for result in results:
            if result["id"] == tmdb_id:
                result.update(fields)
                if "account_rating" in fields:
                    result["account_rating"] = fields["account_rating"]
        return results

    return change


def test_an_unreadable_rating_is_skipped_and_never_counts_as_removed(conn, make_client):
    client, _ = client_for(make_client, FakeTmdb())
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    for odd in (
        {"account_rating": {"value": "six", "created_at": "2026-09-25T18:00:00.000Z"}},
        {"account_rating": {"value": float("inf"), "created_at": "2026-09-25T18:00:00.000Z"}},
        {"id": "12"},
        {"id": "../12"},
        {"id": 2**70},
    ):
        messages = []
        client, _ = client_for(make_client, OddTmdb(edit_movie(12, **odd)))
        result = tmdb.sync(conn, client, CFG, out=messages.append)
        assert result.status == "success", odd
        assert result.removed == 0, odd
        assert any("skipped 1" in m for m in messages), (odd, messages)
        assert (
            conn.execute(
                "SELECT rating FROM stg_tmdb_account_ratings WHERE media_type = 'movie' "
                "AND tmdb_id = 12 AND removed_at IS NULL"
            ).fetchone()[0]
            == 6.5
        )


def test_a_rating_with_an_unreadable_date_is_kept_and_removals_still_count(
    conn, make_client, tmp_path
):
    """Skipping the row marked the whole rated list incomplete, so a title I'd unrated
    was never removed. The rating stays, with its earlier date (or none at first)."""
    client, _ = client_for(make_client, FakeTmdb())
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"

    def change(url, results):
        results = edit_movie(12, account_rating={"value": 7.0, "created_at": "not a date"})(
            url, results
        )
        return [r for r in results if not (url.endswith("/movie/rated") and r["id"] == 13)]

    messages = []
    client, _ = client_for(make_client, OddTmdb(change))
    result = tmdb.sync(conn, client, CFG, out=messages.append)
    assert result.status == "success" and result.removed == 1
    assert not any("skipped" in m for m in messages), messages
    row = conn.execute(
        "SELECT rating, rated_at FROM stg_tmdb_account_ratings WHERE media_type = 'movie' "
        "AND tmdb_id = 12 AND removed_at IS NULL"
    ).fetchone()
    assert tuple(row) == (7.0, "2026-09-25 18:00:00")

    fresh = db.connect(tmp_path / "fresh.db")
    try:
        client, _ = client_for(make_client, OddTmdb(change))
        assert tmdb.sync(fresh, client, CFG, out=lambda m: None).status == "success"
        row = fresh.execute(
            "SELECT rating, rated_at FROM stg_tmdb_account_ratings WHERE media_type = 'movie' "
            "AND tmdb_id = 12"
        ).fetchone()
        assert tuple(row) == (7.0, None)
    finally:
        fresh.close()


def test_changing_a_rating_keeps_the_day_it_was_first_rated(conn, make_client):
    """A new score isn't a new watch: the film stays counted on the day I first rated
    it, and the core rated event doesn't move into this month."""
    client, _ = client_for(make_client, FakeTmdb())
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    before = conn.execute(
        "SELECT rated_at FROM stg_tmdb_account_ratings WHERE media_type = 'movie' AND tmdb_id = 12"
    ).fetchone()[0]
    assert before is not None

    rerated = edit_movie(
        12, account_rating={"value": 3.0, "created_at": "2026-12-06T21:00:00.000Z"}
    )
    client, _ = client_for(make_client, OddTmdb(rerated))
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    row = conn.execute(
        "SELECT rating, rated_at FROM stg_tmdb_account_ratings WHERE media_type = 'movie' "
        "AND tmdb_id = 12"
    ).fetchone()
    assert tuple(row) == (3.0, before)
    event = conn.execute(
        "SELECT occurred_at_utc FROM core_behavior_events WHERE source = 'tmdb' "
        "AND source_event_key = 'movie:12:rated'"
    ).fetchone()[0]
    assert event == before


def test_ids_that_are_not_numbers_never_reach_staging(conn, make_client):
    def change(url, results):
        if url.endswith("/movie/watchlist"):
            results.append({"id": "../../3/movie/1", "title": "Example Odd Entry"})
        return results

    client, transport = client_for(make_client, OddTmdb(change))
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    stored = conn.execute(
        "SELECT tmdb_id FROM stg_tmdb_account_lists UNION ALL SELECT tmdb_id FROM stg_tmdb_movies"
    ).fetchall()
    assert all(type(r[0]) is int for r in stored)
    assert not any(".." in c["url"] for c in transport.calls)


def test_a_poster_path_that_is_not_text_is_no_poster():
    assert tmdb.poster_url(5) is None
    assert tmdb.poster_url(["/x.jpg"]) is None
    assert tmdb.poster_url("/x.jpg") == f"{tmdb.IMAGE_BASE}/x.jpg"


def test_recommendations_with_odd_ids_never_stop_the_refresh(conn, make_client):
    class OddRecs(FakeTmdb):
        def __call__(self, url, params):
            response = super().__call__(url, params)
            if url.endswith("/recommendations"):
                response._body["results"] += [
                    {"id": "22", "title": "Example Text Id"},
                    {"id": None, "title": "Example No Id"},
                    {"id": True, "title": "Example True Id"},
                ]
            return response

    client, _ = client_for(make_client, OddRecs())
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    tmdb.enrich_recommendations(conn, client, CFG, out=lambda m: None)
    ids = conn.execute("SELECT recommended_id FROM stg_tmdb_movie_recommendations").fetchall()
    assert ids and all(type(r[0]) is int for r in ids)
    assert (
        conn.execute(
            "SELECT status FROM sync_runs WHERE source = 'tmdb' AND mode = 'enrich'"
        ).fetchone()[0]
        == "success"
    )


def test_a_request_token_that_is_not_text_is_refused(make_client):
    class OddToken(FakeTmdb):
        def __call__(self, url, params):
            if url.endswith("/4/auth/request_token"):
                return fake_tmdb.FakeResponse(200, {"success": True, "request_token": 12345})
            return super().__call__(url, params)

    client, _ = client_for(make_client, OddToken())
    try:
        tmdb.request_token(client, READ_TOKEN)
    except tmdb.ApiError as exc:
        assert "request token" in str(exc)
    else:
        raise AssertionError("a request token that isn't text must be refused")
    assert tmdb.approve_url(12345).endswith("request_token=12345")


def test_details_for_a_different_or_odd_id_are_skipped(conn, make_client):
    class OddDetails(FakeTmdb):
        def __call__(self, url, params):
            response = super().__call__(url, params)
            if re.search(r"/3/movie/13$", url):
                response._body["id"] = "13"
            return response

    messages = []
    client, _ = client_for(make_client, OddDetails())
    assert tmdb.sync(conn, client, CFG, out=messages.append).status == "success"
    assert (
        conn.execute("SELECT fetched_at FROM stg_tmdb_movies WHERE tmdb_id = 13").fetchone()[0]
        == ""
    )
    assert any("skipped" in m for m in messages)


def test_one_empty_answer_keeps_the_ratings(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    empty = [FakeResponse(200, {"page": 1, "results": [], "total_pages": 0, "total_results": 0})]

    def handler(url, params):
        return empty.pop() if empty and url.endswith("/movie/rated") else fake(url, params)

    before = tmdb._listed(conn, "movie/rated")
    client, _ = client_for(make_client, handler)
    assert tmdb.sync(conn, client, CFG, out=lambda m: None).status == "success"
    assert not empty and before and tmdb._listed(conn, "movie/rated") == before


def test_a_liked_title_gone_from_tmdb_doesnt_stop_the_other_suggestions(conn, make_client):
    fake = FakeTmdb()
    client, _ = client_for(make_client, fake)
    tmdb.sync(conn, client, CFG, out=lambda m: None)
    gone, *others = tmdb.recommendation_seeds(conn, "movie")
    asked = []

    def handler(url, params):
        if url.endswith("/recommendations"):
            asked.append(url)
            if f"/movie/{gone}/" in url:
                return FakeResponse(404, {"status_message": "Not found."})
        return fake(url, params)

    client, _ = client_for(make_client, handler)
    said = []
    tmdb.enrich_recommendations(conn, client, CFG, out=said.append)
    assert others and all(any(f"/movie/{i}/" in url for url in asked) for i in others)
    assert not any("Problem" in line for line in said)
    asked.clear()
    tmdb.enrich_recommendations(conn, client, CFG, out=said.append)
    assert asked == []  # noted, so the missing title isn't asked for every refresh
