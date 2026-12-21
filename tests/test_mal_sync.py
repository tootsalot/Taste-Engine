import pytest

from taste.config import MalSettings
from taste.sources import mal
from tests.conftest import FAKE_MAL_CLIENT_ID, FakeResponse, load_fixture

SETTINGS = MalSettings(client_id=FAKE_MAL_CLIENT_ID, username="example_user")
TABLES = [
    "stg_mal_anime",
    "stg_mal_anime_genres",
    "stg_mal_anime_studios",
    "stg_mal_list_entries",
    "core_items",
    "core_item_external_ids",
    "core_creators",
    "core_item_creators",
    "core_tags",
    "core_item_tags",
    "core_ratings",
    "core_community_ratings",
    "core_behavior_events",
    "core_curation",
]


def two_page_handler(url, params):
    if "offset=3" in url:
        return FakeResponse(200, load_fixture("mal_animelist_page2.json"))
    return FakeResponse(200, load_fixture("mal_animelist_page1.json"))


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def run_sync(conn, make_client, handler=two_page_handler):
    client, transport = make_client(handler)
    result = mal.sync(conn, client, SETTINGS, out=lambda msg: None)
    return result, transport


def test_pagination_follows_paging_next(conn, make_client):
    result, transport = run_sync(conn, make_client)
    assert result.status == "success"
    assert len(transport.calls) == 2
    first, second = transport.calls
    assert first["url"].endswith("/users/example_user/animelist")
    assert first["params"]["nsfw"] == "true"
    assert first["params"]["limit"] == 1000
    assert first["headers"] == {"X-MAL-CLIENT-ID": FAKE_MAL_CLIENT_ID}
    assert "offset=3" in second["url"]
    assert result.pages_fetched == 2
    assert result.rows_fetched == 5
    assert conn.execute("SELECT COUNT(*) FROM stg_mal_list_entries").fetchone()[0] == 5
    raw = conn.execute("SELECT page_number, request_params FROM raw_api_pages").fetchall()
    assert [r["page_number"] for r in raw] == [1, 2]
    assert all(FAKE_MAL_CLIENT_ID not in r["request_params"] for r in raw)


def test_score_zero_becomes_null(conn, make_client):
    run_sync(conn, make_client)
    score = conn.execute(
        "SELECT score FROM stg_mal_list_entries WHERE mal_anime_id = 10002"
    ).fetchone()[0]
    assert score is None
    item_id = conn.execute(
        "SELECT item_id FROM core_item_external_ids WHERE external_id = '10002'"
    ).fetchone()[0]
    assert (
        conn.execute("SELECT COUNT(*) FROM core_ratings WHERE item_id = ?", (item_id,)).fetchone()[
            0
        ]
        == 0
    )
    # Still on my list, just unscored.
    assert (
        conn.execute("SELECT value FROM core_curation WHERE item_id = ?", (item_id,)).fetchone()[0]
        == "completed"
    )


def test_ratings_are_min_max_normalized(conn, make_client):
    run_sync(conn, make_client)
    rows = conn.execute(
        "SELECT raw_score, normalized_score FROM core_ratings ORDER BY raw_score"
    ).fetchall()
    assert [(r[0], r[1]) for r in rows] == [
        (4.0, pytest.approx(3 / 9)),
        (5.0, pytest.approx(4 / 9)),
        (8.0, pytest.approx(7 / 9)),
    ]


def test_idempotent_resync(conn, make_client):
    run_sync(conn, make_client)
    before = counts(conn)
    result, _ = run_sync(conn, make_client)
    assert counts(conn) == before
    assert (result.rows_inserted, result.rows_updated, result.rows_removed) == (0, 0, 0)


def test_changed_and_removed_entries(conn, make_client):
    run_sync(conn, make_client)
    result, _ = run_sync(
        conn,
        make_client,
        lambda url, params: FakeResponse(200, load_fixture("mal_animelist_changed.json")),
    )
    assert (result.rows_inserted, result.rows_updated, result.rows_removed) == (0, 1, 1)
    assert (
        conn.execute(
            "SELECT score FROM stg_mal_list_entries WHERE mal_anime_id = 10001"
        ).fetchone()[0]
        == 6
    )
    assert (
        conn.execute(
            "SELECT r.raw_score FROM core_ratings r JOIN core_item_external_ids x "
            "ON x.item_id = r.item_id WHERE x.external_id = '10001'"
        ).fetchone()[0]
        == 6
    )
    removed = conn.execute(
        "SELECT removed_at FROM stg_mal_list_entries WHERE mal_anime_id = 50000"
    ).fetchone()[0]
    assert removed is not None
    assert conn.execute("SELECT COUNT(*) FROM core_curation").fetchone()[0] == 4


def test_failed_page_applies_no_removals(conn, make_client):
    run_sync(conn, make_client)

    def page_two_fails(url, params):
        if "offset=3" in url:
            return FakeResponse(503, {})
        return FakeResponse(200, load_fixture("mal_animelist_page1.json"))

    result, _ = run_sync(conn, make_client, page_two_fails)
    assert result.status == "failed"
    assert "gave up" in result.error
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NOT NULL"
        ).fetchone()[0]
        == 0
    )
    row = conn.execute(
        "SELECT status, error_message FROM sync_runs ORDER BY sync_run_id DESC LIMIT 1"
    ).fetchone()
    assert row["status"] == "failed"
    assert FAKE_MAL_CLIENT_ID not in row["error_message"]


def events_by_anime(conn):
    rows = conn.execute(
        "SELECT source_event_key, event_type, occurred_at_utc, occurred_at_unix, "
        "time_precision, time_basis, capture_scope FROM core_behavior_events"
    ).fetchall()
    return {r["source_event_key"]: dict(r) for r in rows}


def test_watch_date_events_and_fallback(conn, make_client):
    run_sync(conn, make_client)
    events = events_by_anime(conn)

    # Entered finish date, no start date: finish event only.
    assert events["10001:finished"]["time_basis"] == "user_entered"
    assert events["10001:finished"]["occurred_at_utc"] == "2021-01-15 00:00:00"
    assert events["10001:finished"]["time_precision"] == "day"
    assert "10001:started" not in events

    # Completed with no dates: finish falls back to updated_at, no start event.
    fallback = events["10002:finished"]
    assert fallback["time_basis"] == "fallback_list_updated_at"
    assert fallback["occurred_at_utc"] == "2025-06-01 12:00:00"
    assert fallback["occurred_at_unix"] == 1748779200
    assert "10002:started" not in events

    # Dropped: start date used, no finish fallback because it wasn't completed.
    assert events["30000:started"]["time_basis"] == "user_entered"
    assert "30000:finished" not in events

    # Partial start date keeps its real precision.
    assert events["40000:started"]["time_precision"] == "month"
    assert events["40000:started"]["occurred_at_utc"] == "2024-03-01 00:00:00"

    # On hold with no dates: nothing.
    assert not any(k.startswith("50000:") for k in events)
    assert {e["capture_scope"] for e in events.values()} == {"self_reported"}


def test_changing_a_score_never_moves_an_estimated_finish(conn, make_client):
    """A completed show with no finish date is dated at the edit where it was first seen
    completed. Changing my score later is a new edit, not a new watch: the date stays."""
    run_sync(conn, make_client)
    first = events_by_anime(conn)["10002:finished"]

    def rescored(url, params):
        page = load_fixture(
            "mal_animelist_page2.json" if "offset=3" in url else "mal_animelist_page1.json"
        )
        for entry in page["data"]:
            if entry["node"]["id"] == 10002:
                entry["list_status"]["score"] = 3
                entry["list_status"]["updated_at"] = "2026-12-01T09:30:00+00:00"
        return FakeResponse(200, page)

    run_sync(conn, make_client, rescored)
    after = events_by_anime(conn)["10002:finished"]
    assert after["occurred_at_utc"] == first["occurred_at_utc"] == "2025-06-01 12:00:00"
    assert after["time_basis"] == "fallback_list_updated_at"
    score = conn.execute(
        "SELECT r.raw_score FROM core_ratings r JOIN core_item_external_ids x "
        "ON x.item_id = r.item_id WHERE x.source = 'mal' AND x.external_id = '10002'"
    ).fetchone()[0]
    assert score == 3  # the new score itself is kept


def test_core_items_creators_and_tags(conn, make_client):
    run_sync(conn, make_client)
    item = conn.execute(
        "SELECT i.* FROM core_items i JOIN core_item_external_ids x ON x.item_id = i.item_id "
        "WHERE x.source = 'mal' AND x.id_type = 'mal_anime_id' AND x.external_id = '30000'"
    ).fetchone()
    assert item["media_type"] == "anime"
    assert item["title_alt"] is None  # blank English title stored as NULL
    assert item["release_year"] == 2019
    studios = conn.execute(
        "SELECT c.name FROM core_item_creators ic JOIN core_creators c "
        "ON c.creator_id = ic.creator_id WHERE ic.item_id = ? AND ic.role = 'studio' "
        "ORDER BY c.name",
        (item["item_id"],),
    ).fetchall()
    assert [s[0] for s in studios] == ["Example Studio", "Second Studio"]
    # "Example Studio" appears on two anime but is one creator.
    assert (
        conn.execute("SELECT COUNT(*) FROM core_creators WHERE name = 'Example Studio'").fetchone()[
            0
        ]
        == 1
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM core_tags WHERE tag_kind = 'genre'").fetchone()[0] == 5
    )
    # Unknown episode count (0 from MAL) is NULL in staging and in curation.
    assert (
        conn.execute(
            "SELECT num_episodes FROM stg_mal_anime WHERE mal_anime_id = 40000"
        ).fetchone()[0]
        is None
    )


def test_unknown_user_fails_without_retry(conn, make_client, sleeper):
    result, transport = run_sync(
        conn,
        make_client,
        lambda url, params: FakeResponse(404, {"message": "", "error": "not_found"}),
    )
    assert result.status == "failed"
    assert len(transport.calls) == 1


def test_an_entry_skipped_by_paging_is_not_removed(conn, make_client):
    """MAL pages by offset. An edit between two page requests can shift the list, so one
    entry is on neither page and the sync used to treat it as removed (deleting its
    history). A read that misses entries now reads the list again to be sure."""
    from urllib.parse import parse_qsl, urlparse

    from tests.fake_recs import FakeMal, anime, list_entry

    shows = [list_entry(anime(i, f"Example Show {i}", 7.0, ["Drama"], []), "completed", 7)
             for i in range(1, 6)]  # fmt: skip

    class Paged(FakeMal):
        """Two entries a page; the first read loses entry 3 between pages."""

        def __init__(self):
            super().__init__(entries=shows, details={})
            self.shift_once = False
            self.reads = 0

        def __call__(self, url, params):
            if "/animelist" not in url:
                return super().__call__(url, params)
            offset = int(dict(parse_qsl(urlparse(url).query)).get("offset", 0))
            if offset == 0:
                self.reads += 1
            entries = list(self.entries)
            if self.shift_once and self.reads == 1 and offset > 0:
                entries = entries[1:] + entries[:1]  # an edit moved show 1 to the end
            page = entries[offset : offset + 2]
            more = offset + 2 < len(entries)
            nxt = f"{mal.API_BASE}/users/example_user/animelist?offset={offset + 2}&limit=2"
            return FakeResponse(200, {"data": page, "paging": {"next": nxt} if more else {}})

    fake = Paged()
    client, _ = make_client(fake)
    cfg = MalSettings(FAKE_MAL_CLIENT_ID, "example_user")
    assert mal.sync(conn, client, cfg, out=lambda m: None).rows_removed == 0
    fake.shift_once, fake.reads = True, 0
    result = mal.sync(conn, client, cfg, out=lambda m: None)
    assert result.status == "success" and result.rows_removed == 0
    assert fake.reads == 2  # the list was read again to be sure
    active = conn.execute(
        "SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NULL"
    ).fetchone()[0]
    assert active == 5
    # Really removed: gone from both reads, so it goes.
    fake.entries = shows[:4]
    fake.shift_once, fake.reads = False, 0
    assert mal.sync(conn, client, cfg, out=lambda m: None).rows_removed == 1


def test_finishing_a_rewatch_keeps_the_first_watch_episodes(conn, make_client):
    node = load_fixture("mal_animelist_page1.json")["data"][0]["node"]
    states = [
        ("watching", 0, False, 0, "2026-01-01T10:00:00+00:00"),
        ("completed", 4, False, 0, "2026-01-02T10:00:00+00:00"),
        ("completed", 0, True, 0, "2026-02-01T10:00:00+00:00"),  # a rewatch starts over
        ("completed", 3, True, 0, "2026-02-02T10:00:00+00:00"),
        ("completed", 4, False, 1, "2026-02-03T10:00:00+00:00"),  # and finishes
    ]
    for status, episodes, rewatching, times, updated in states:
        list_status = {
            "status": status,
            "score": 8,
            "num_episodes_watched": episodes,
            "is_rewatching": rewatching,
            "num_times_rewatched": times,
            "updated_at": updated,
        }
        page = {"data": [{"node": node, "list_status": list_status}], "paging": {}}
        run_sync(conn, make_client, lambda url, params, page=page: FakeResponse(200, page))
    events = {k: v for k, v in events_by_anime(conn).items() if ":ep:" in k}
    prefix = f"{node['id']}:ep:"
    assert sorted(k.removeprefix(prefix) for k in events) == [
        "r1:1", "r1:2", "r1:3", "r1:4", "w:1", "w:2", "w:3", "w:4",
    ]  # fmt: skip
    assert events[f"{prefix}w:4"]["occurred_at_utc"] == "2026-01-02 10:00:00"
    assert events[f"{prefix}r1:4"]["occurred_at_utc"] == "2026-02-03 10:00:00"


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27): paging, odd values, and episode caps
# ---------------------------------------------------------------------------


def one_entry_page(node, list_status, nxt=None):
    page = {"data": [{"node": node, "list_status": list_status}], "paging": {}}
    if nxt:
        page["paging"]["next"] = nxt
    return page


def fixture_entry(index=0):
    entry = load_fixture("mal_animelist_page1.json")["data"][index]
    return entry["node"], entry["list_status"]


@pytest.mark.parametrize(
    "nxt",
    [
        "https://example.test/v2/users/example_user/animelist?offset=1",
        "http://api.myanimelist.net/v2/users/example_user/animelist?offset=1",
        "https://api.myanimelist.net.example.test/v2/users/example_user/animelist",
        "https://someone@api.myanimelist.net/v2/users/example_user/animelist",
        "https://api.myanimelist.net:8443/v2/users/example_user/animelist",
        "https://api.myanimelist.net/v2/anime/1?offset=1",
        42,
    ],
)
def test_a_next_page_somewhere_else_is_never_fetched(conn, make_client, nxt):
    """paging.next was fetched as it came, with the client ID header: a page pointing
    anywhere else would have sent the ID there."""
    node, list_status = fixture_entry()
    page = one_entry_page(node, list_status, nxt)
    calls = []

    def handler(url, params):
        calls.append(url)
        assert len(calls) <= 5, "paging never stopped"
        return FakeResponse(200, page)

    result, transport = run_sync(conn, make_client, handler)
    assert result.status == "failed"
    assert len(transport.calls) == 1
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NULL"
        ).fetchone()[0]
        == 0
    )


def test_a_username_is_one_path_segment(conn, make_client):
    client, transport = make_client(lambda url, params: FakeResponse(200, {"data": []}))
    mal.sync(conn, client, MalSettings(FAKE_MAL_CLIENT_ID, "a/../b?c"), out=lambda m: None)
    assert transport.calls[0]["url"].endswith("/users/a%2F..%2Fb%3Fc/animelist")


def test_paging_stops_at_max_pages_and_removes_nothing(conn, make_client, monkeypatch):
    node, list_status = fixture_entry()
    run_sync(conn, make_client, lambda url, params: FakeResponse(200, one_entry_page(
        node, list_status)))  # fmt: skip
    other, other_status = fixture_entry(1)
    monkeypatch.setattr(mal, "MAX_PAGES", 3)
    endless = one_entry_page(
        other, other_status, f"{mal.API_BASE}/users/example_user/animelist?offset=9"
    )
    messages = []

    def handler(url, params):
        assert len(transport.calls) <= 20, "paging never stopped"
        return FakeResponse(200, endless)

    client, transport = make_client(handler)
    result = mal.sync(conn, client, SETTINGS, out=messages.append)
    assert len(transport.calls) <= 2 * mal.MAX_PAGES  # the first read and one to be sure
    assert result.status == "success" and result.rows_removed == 0
    assert any("pages" in m for m in messages)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NULL"
        ).fetchone()[0]
        == 2
    )


@pytest.mark.parametrize(
    "change",
    [
        {"list_status": {"updated_at": "not a date"}},
        {"list_status": {"updated_at": 12}},
        {"list_status": {"num_episodes_watched": "many"}},
        {"list_status": {"num_episodes_watched": 2**70}},
        {"node": {"id": "10002"}},
        {"node": {"id": 1e999}},
        {"node": {"title": None}},
        {"list_status": {"status": ["completed"]}},
    ],
)
def test_one_unreadable_entry_is_skipped_and_the_rest_sync(conn, make_client, change):
    good_node, good_status = fixture_entry(0)
    bad_node, bad_status = fixture_entry(1)
    bad_node = {**bad_node, **change.get("node", {})}
    bad_status = {**bad_status, **change.get("list_status", {})}
    page = {
        "data": [
            {"node": good_node, "list_status": good_status},
            {"node": bad_node, "list_status": bad_status},
        ],
        "paging": {},
    }
    messages = []
    client, _ = make_client(lambda url, params: FakeResponse(200, page))
    result = mal.sync(conn, client, SETTINGS, out=messages.append)
    assert result.status == "success"
    ids = [r[0] for r in conn.execute("SELECT mal_anime_id FROM stg_mal_list_entries")]
    assert ids == [good_node["id"]]
    assert any("skipped 1" in m for m in messages)


def test_an_unreadable_entry_never_counts_as_removed(conn, make_client):
    node, list_status = fixture_entry()
    other, other_status = fixture_entry(1)
    both = {"data": [{"node": node, "list_status": list_status},
                     {"node": other, "list_status": other_status}], "paging": {}}  # fmt: skip
    run_sync(conn, make_client, lambda url, params: FakeResponse(200, both))
    broken = {**other_status, "updated_at": "not a date"}
    page = {"data": [{"node": node, "list_status": list_status},
                     {"node": other, "list_status": broken}], "paging": {}}  # fmt: skip
    result, _ = run_sync(conn, make_client, lambda url, params: FakeResponse(200, page))
    assert result.status == "success" and result.rows_removed == 0
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NULL"
        ).fetchone()[0]
        == 2
    )


def test_a_start_date_without_a_year_gives_no_release_year(conn, make_client):
    node, list_status = fixture_entry()
    node = {**node, "start_season": None, "start_date": "abcd-01-01"}
    result, _ = run_sync(
        conn, make_client, lambda url, params: FakeResponse(200, one_entry_page(node, list_status))
    )
    assert result.status == "success"
    assert conn.execute("SELECT release_year FROM core_items").fetchone()[0] is None


@pytest.mark.parametrize("episodes, expected", [(12, 12), (0, 50)])
def test_episode_events_stop_at_the_shows_length(conn, make_client, monkeypatch, episodes,
                                                 expected):  # fmt: skip
    """A count of watched episodes far past the show's length made one event per episode:
    millions of rows from one odd number."""
    monkeypatch.setattr(mal, "MAX_EPISODE_EVENTS", 50)
    node, list_status = fixture_entry()
    node = {**node, "num_episodes": episodes}
    for watched, updated in ((0, "2026-01-01T10:00:00+00:00"), (500, "2026-01-02T10:00:00+00:00")):
        status = {**list_status, "status": "watching", "num_episodes_watched": watched,
                  "updated_at": updated}  # fmt: skip
        page = one_entry_page(node, status)
        result, _ = run_sync(
            conn, make_client, lambda url, params, page=page: FakeResponse(200, page)
        )
        assert result.status == "success"
    count = conn.execute(
        "SELECT COUNT(*) FROM core_behavior_events WHERE source_event_key LIKE '%:ep:%'"
    ).fetchone()[0]
    assert count == expected


def test_one_empty_answer_keeps_the_list_and_its_episode_history(conn, make_client):
    """A list of one page used to be taken at its word, so a single empty answer removed
    every entry, and MAL can't give the episode history back."""
    node, list_status = fixture_entry()

    def watched(episodes):
        status = {**list_status, "status": "watching", "num_episodes_watched": episodes}
        return FakeResponse(200, one_entry_page(node, status))

    def episodes():
        return conn.execute(
            "SELECT COUNT(*) FROM core_behavior_events WHERE event_type = 'episode_watched'"
        ).fetchone()[0]

    run_sync(conn, make_client, lambda url, params: watched(1))
    run_sync(conn, make_client, lambda url, params: watched(3))
    history = episodes()
    assert history > 0

    answers = [FakeResponse(200, {"data": [], "paging": {}}), watched(3)]
    result, transport = run_sync(conn, make_client, lambda url, params: answers.pop(0))
    assert (result.status, result.rows_removed, len(transport.calls)) == ("success", 0, 2)
    assert episodes() == history
    # Empty both times: the list really was cleared.
    result, _ = run_sync(
        conn, make_client, lambda url, params: FakeResponse(200, {"data": [], "paging": {}})
    )
    assert result.rows_removed == 1
