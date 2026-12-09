import math

import pytest

from taste import settings
from taste.config import LastfmSettings
from taste.sources import lastfm
from tests.conftest import FAKE_LASTFM_KEY, FakeResponse, load_fixture

SETTINGS = LastfmSettings(api_key=FAKE_LASTFM_KEY, username="example_user")
NOW_1 = 1791500000  # "now" for the first run
NOW_2 = 1791700000  # "now" for the second run
TABLES = [
    "stg_lastfm_scrobbles",
    "core_items",
    "core_item_external_ids",
    "core_item_links",
    "core_creators",
    "core_creator_external_ids",
    "core_item_creators",
    "core_behavior_events",
]


class FakeLastfm:
    """A tiny Last.fm stand-in built from fixture tracks.

    Honors from (inclusive), to (exclusive), page, and limit like the real API,
    and puts any now-playing track at the top of page 1.
    """

    def __init__(self, *fixtures):
        self.now_playing = []
        self.scrobbles = []
        for name in fixtures:
            self.add(name)
        self.fail = None  # optional callable(params) -> FakeResponse or None

    def add(self, fixture):
        seen = {self._key(t) for t in self.scrobbles}
        for track in load_fixture(fixture)["recenttracks"]["track"]:
            if "date" not in track:
                self.now_playing.append(track)
            elif self._key(track) not in seen:
                self.scrobbles.append(track)

    @staticmethod
    def _key(track):
        return (track["date"]["uts"], track["artist"]["#text"], track["name"])

    def __call__(self, url, params):
        if self.fail:
            response = self.fail(params)
            if response is not None:
                return response
        lo, hi = int(params["from"]), int(params["to"])
        limit, page = int(params["limit"]), int(params["page"])
        matching = sorted(
            (t for t in self.scrobbles if lo <= int(t["date"]["uts"]) < hi),
            key=lambda t: int(t["date"]["uts"]),
            reverse=True,
        )
        total_pages = math.ceil(len(matching) / limit)
        chunk = matching[(page - 1) * limit : page * limit]
        if page == 1:
            chunk = self.now_playing + chunk
        attr = {
            "user": "example_user",
            "page": str(page),
            "perPage": str(limit),
            "totalPages": str(total_pages),
            "total": str(len(matching)),
        }
        return FakeResponse(200, {"recenttracks": {"track": chunk, "@attr": attr}})


def run_sync(conn, client, now=NOW_1, **kwargs):
    return lastfm.sync(conn, client, SETTINGS, out=lambda msg: None, now=lambda: now, **kwargs)


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def recorded_pages_handler(url, params):
    name = "lastfm_recent_page1.json" if params["page"] == 1 else "lastfm_recent_page2.json"
    return FakeResponse(200, load_fixture(name))


def test_pagination_follows_total_pages(conn, make_client):
    client, transport = make_client(recorded_pages_handler)
    result = run_sync(conn, client)
    assert result.status == "success"
    assert result.mode == "full"
    assert [c["params"]["page"] for c in transport.calls] == [1, 2]
    for call in transport.calls:
        params = call["params"]
        assert params["method"] == "user.getrecenttracks"
        assert params["limit"] == 200
        assert params["format"] == "json"
        assert params["from"] == 0
        assert params["to"] == NOW_1  # fixed for the whole window
    assert result.pages_fetched == 2
    assert result.rows_inserted == 5
    window = conn.execute("SELECT * FROM sync_lastfm_windows").fetchone()
    assert window["status"] == "complete"
    assert window["cursor_unix"] == 1791400000


def test_now_playing_is_skipped(conn, make_client):
    client, _ = make_client(recorded_pages_handler)
    result = run_sync(conn, client)
    assert result.rows_fetched == 5  # page 1 had 4 tracks, one of them now-playing
    names = [r[0] for r in conn.execute("SELECT track_name FROM stg_lastfm_scrobbles")]
    assert "Slow Fade" not in names


def test_single_track_object_is_handled():
    track = load_fixture("lastfm_recent_page2.json")["recenttracks"]["track"][0]
    assert len(lastfm.parse_tracks(track)) == 1


def test_idempotent_resync(conn, make_client):
    server = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")
    client, _ = make_client(server)
    run_sync(conn, client, now=NOW_1)
    before = counts(conn)
    result = run_sync(conn, client, now=NOW_1 + 60)
    assert counts(conn) == before
    assert result.rows_inserted == 0
    assert result.events_loaded == 0


def test_incremental_sync_only_adds_newer_scrobbles(conn, make_client):
    server = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")
    client, transport = make_client(server)
    run_sync(conn, client, now=NOW_1)

    server.add("lastfm_recent_newer.json")
    transport.calls.clear()
    result = run_sync(conn, client, now=NOW_2)

    assert result.mode == "incremental"
    first = transport.calls[0]["params"]
    assert first["from"] == NOW_1 - 14 * lastfm.DAY_SECONDS  # default lookback setting
    assert first["to"] == NOW_2
    assert result.rows_inserted == 2  # Neon Rain again (new time) and Undertow
    assert conn.execute("SELECT COUNT(*) FROM stg_lastfm_scrobbles").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM core_behavior_events").fetchone()[0] == 7


def test_lookback_catches_late_scrobbles(conn, make_client):
    server = FakeLastfm("lastfm_recent_page2.json")
    client, _ = make_client(server)
    run_sync(conn, client, now=NOW_1)
    # Page 1's scrobbles are older than NOW_1 but arrive late, inside the lookback.
    server.add("lastfm_recent_page1.json")
    result = run_sync(conn, client, now=NOW_2)
    assert result.rows_inserted == 3


def test_interrupted_sync_resumes_without_gaps_or_duplicates(conn, make_client):
    server = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")
    server.fail = lambda params: FakeResponse(503, {}) if params["page"] == 2 else None
    client, transport = make_client(server)

    first = run_sync(conn, client, now=NOW_1, page_limit=2)
    assert first.status == "failed"
    assert "gave up" in first.error
    window = conn.execute("SELECT * FROM sync_lastfm_windows").fetchone()
    assert window["status"] == "open"
    assert window["cursor_unix"] == 1791400200  # oldest scrobble on the committed page
    assert conn.execute("SELECT COUNT(*) FROM stg_lastfm_scrobbles").fetchone()[0] == 2

    server.fail = None
    transport.calls.clear()
    second = run_sync(conn, client, now=NOW_2, page_limit=2)
    assert second.status == "success"
    assert second.mode == "resume"
    resume_call = transport.calls[0]["params"]
    assert resume_call["from"] == 0
    assert resume_call["to"] == 1791400201  # cursor + 1, because `to` is exclusive

    stored = conn.execute(
        "SELECT played_at_unix FROM stg_lastfm_scrobbles ORDER BY played_at_unix"
    ).fetchall()
    assert [r[0] for r in stored] == [1791400000, 1791400050, 1791400100, 1791400200, 1791400300]
    statuses = [r[0] for r in conn.execute("SELECT status FROM sync_lastfm_windows")]
    assert statuses == ["complete", "complete"]
    assert conn.execute("SELECT COUNT(*) FROM core_behavior_events").fetchone()[0] == 5


def test_backs_off_on_rate_limit_error(conn, make_client, sleeper):
    server = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")
    hits = []

    def rate_limit_once(params):
        if not hits:
            hits.append(1)
            return FakeResponse(200, load_fixture("lastfm_error_29.json"))
        return None

    server.fail = rate_limit_once
    client, transport = make_client(server)
    result = run_sync(conn, client)
    assert result.status == "success"
    assert 2.0 in sleeper.delays
    assert len(transport.calls) == 2


def test_gives_up_and_logs_after_repeated_rate_limits(conn, make_client, sleeper):
    client, transport = make_client(
        lambda url, params: FakeResponse(429, load_fixture("lastfm_error_29.json"))
    )
    result = run_sync(conn, client)
    assert result.status == "failed"
    assert len(transport.calls) == lastfm.RETRIES + 1
    assert [d for d in sleeper.delays if d >= 1] == [2.0, 4.0]
    row = conn.execute(
        "SELECT status, error_message FROM sync_runs ORDER BY sync_run_id DESC LIMIT 1"
    ).fetchone()
    assert row["status"] == "failed"
    assert f"gave up after {lastfm.RETRIES} retries" in row["error_message"]
    assert "Last.fm error 29" in row["error_message"]
    assert FAKE_LASTFM_KEY not in row["error_message"]


def test_invalid_key_fails_without_retry(conn, make_client):
    client, transport = make_client(
        lambda url, params: FakeResponse(403, {"error": 10, "message": "Invalid API key"})
    )
    result = run_sync(conn, client)
    assert result.status == "failed"
    assert len(transport.calls) == 1


def test_raw_pages_never_store_the_api_key(conn, make_client):
    client, _ = make_client(recorded_pages_handler)
    run_sync(conn, client)
    rows = conn.execute("SELECT request_params, payload FROM raw_api_pages").fetchall()
    assert len(rows) == 2
    for row in rows:
        assert FAKE_LASTFM_KEY not in row["request_params"]
        assert "api_key" not in row["request_params"]


def test_core_tracks_artists_albums_and_scope(conn, make_client):
    settings.set_value(conn, "lastfm_capture_scope", "desktop_only")
    client, _ = make_client(recorded_pages_handler)
    run_sync(conn, client)

    # "Signal" and "signal" by "The Example Band" / "the example band" are one track and one
    # artist. The oldest scrobble's spelling is the display name, so it never flips later.
    tracks = conn.execute("SELECT title FROM core_items WHERE media_type = 'track'").fetchall()
    assert sorted(r[0] for r in tracks) == ["Neon Rain", "Static", "Untitled Demo", "signal"]
    artists = conn.execute("SELECT name FROM core_creators ORDER BY name").fetchall()
    assert [r[0] for r in artists] == ["Night Driver", "Some Indie Artist", "the example band"]
    plays = conn.execute(
        "SELECT COUNT(*) FROM core_behavior_events e JOIN core_items i ON i.item_id = e.item_id "
        "WHERE i.title = 'signal'"
    ).fetchone()[0]
    assert plays == 2

    # Empty album name: no album item and no link.
    albums = conn.execute("SELECT title FROM core_items WHERE media_type = 'album'").fetchall()
    assert sorted(r[0] for r in albums) == ["After Hours Drive", "First Light"]
    assert conn.execute("SELECT COUNT(*) FROM core_item_links").fetchone()[0] == 3

    # MBIDs are extra IDs, not the identity.
    mbids = conn.execute(
        "SELECT id_type, COUNT(*) FROM core_item_external_ids "
        "WHERE id_type LIKE 'musicbrainz%' GROUP BY id_type ORDER BY id_type"
    ).fetchall()
    assert [tuple(r) for r in mbids] == [("musicbrainz_recording", 1), ("musicbrainz_release", 1)]

    scopes = conn.execute(
        "SELECT DISTINCT capture_scope, time_basis, event_type FROM core_behavior_events"
    ).fetchall()
    assert [tuple(r) for r in scopes] == [("desktop_only", "source_timestamp", "play")]


def test_capture_scope_applies_to_new_scrobbles_only(conn, make_client):
    server = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")
    client, _ = make_client(server)
    settings.set_value(conn, "lastfm_capture_scope", "desktop_only")
    run_sync(conn, client, now=NOW_1)
    settings.set_value(conn, "lastfm_capture_scope", "all_devices")
    server.add("lastfm_recent_newer.json")
    run_sync(conn, client, now=NOW_2)
    scopes = conn.execute(
        "SELECT capture_scope, COUNT(*) FROM core_behavior_events GROUP BY capture_scope "
        "ORDER BY capture_scope"
    ).fetchall()
    assert [tuple(r) for r in scopes] == [("all_devices", 2), ("desktop_only", 5)]
    assert conn.execute("SELECT capture_scopes FROM rpt_lastfm_scope").fetchone()[0] == "mixed"


def test_lookback_days_setting_is_used(conn, make_client):
    server = FakeLastfm("lastfm_recent_page1.json")
    client, transport = make_client(server)
    run_sync(conn, client, now=NOW_1)
    settings.set_value(conn, "lastfm_lookback_days", 3)
    transport.calls.clear()
    run_sync(conn, client, now=NOW_2)
    assert transport.calls[0]["params"]["from"] == NOW_1 - 3 * lastfm.DAY_SECONDS


def test_history_setting_limits_the_first_sync_and_a_longer_one_reads_older_plays_once(
    conn, make_client
):
    server = FakeLastfm("lastfm_recent_page1.json")
    client, transport = make_client(server)
    settings.set_value(conn, "lastfm_history", "1")
    run_sync(conn, client, now=NOW_1)
    assert transport.calls[0]["params"]["from"] == NOW_1 - lastfm.YEAR_SECONDS
    # A shorter span never deletes plays already synced; a longer one fills in the gap.
    settings.set_value(conn, "lastfm_history", "all")
    transport.calls.clear()
    run_sync(conn, client, now=NOW_2)
    backfill = [c["params"] for c in transport.calls if c["params"]["from"] == 0]
    assert backfill and backfill[0]["to"] == NOW_1 - lastfm.YEAR_SECONDS
    transport.calls.clear()
    run_sync(conn, client, now=NOW_2 + 1)
    assert all(c["params"]["from"] != 0 for c in transport.calls)


def test_a_page_that_doesnt_say_how_many_pages_leaves_the_window_open(conn, make_client):
    def no_attr(url, params):
        body = load_fixture("lastfm_recent_page1.json")
        del body["recenttracks"]["@attr"]
        return FakeResponse(200, body)

    client, _ = make_client(no_attr)
    assert run_sync(conn, client).status == "failed"
    statuses = [r[0] for r in conn.execute("SELECT status FROM sync_lastfm_windows")]
    assert statuses == ["open"]


def test_a_new_username_reads_its_own_history_from_the_start(conn, make_client):
    client, _ = make_client(recorded_pages_handler)
    run_sync(conn, client)
    client, transport = make_client(recorded_pages_handler)
    other = LastfmSettings(api_key=FAKE_LASTFM_KEY, username="Another_User")
    lastfm.sync(conn, client, other, out=lambda msg: None, now=lambda: NOW_2)
    assert transport.calls[0]["params"]["from"] == 0  # not the first account's cursor
    owners = {r[0] for r in conn.execute("SELECT username FROM sync_lastfm_windows")}
    assert owners == {"example_user", "another_user"}


def test_names_with_a_pipe_never_share_a_play_key():
    assert lastfm.event_key(1, "A|B", "C") != lastfm.event_key(1, "A", "B|C")
    assert lastfm.event_key(1, "A", "B") == "1|A|B"  # unchanged for every other name


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27): odd tracks and a page cap
# ---------------------------------------------------------------------------


def a_track(uts, artist="Example Artist", name="Example Track"):
    return {
        "artist": {"#text": artist, "mbid": ""} if not isinstance(artist, list) else artist,
        "name": name,
        "album": {"#text": "Example Album", "mbid": ""},
        "date": {"uts": uts},
        "url": "https://www.last.fm/music/example",
    }


def one_page(tracks):
    attr = {"page": "1", "totalPages": "1", "perPage": "200", "total": str(len(tracks))}
    return FakeResponse(200, {"recenttracks": {"track": tracks, "@attr": attr}})


@pytest.mark.parametrize(
    "bad",
    [
        a_track("soon"),
        a_track(str(10**30)),
        a_track("1791400100", artist=None),
        a_track("1791400100", name=None),
        a_track("1791400100", name={"#text": "nested"}),
        a_track("1791400100", artist=["not", "an", "object"]),
        "not a track",
        {**a_track("1791400100"), "date": "yesterday"},
    ],
)
def test_one_unreadable_scrobble_is_skipped_and_the_rest_sync(conn, make_client, bad):
    good = a_track("1791400000", name="Readable Track")
    messages = []
    client, _ = make_client(lambda url, params: one_page([good, bad]))
    result = lastfm.sync(conn, client, SETTINGS, out=messages.append, now=lambda: NOW_1)
    assert result.status == "success"
    names = [r[0] for r in conn.execute("SELECT track_name FROM stg_lastfm_scrobbles")]
    assert names == ["Readable Track"]
    assert any("skipped 1" in m for m in messages)


def test_a_window_stops_at_max_pages_and_the_next_sync_carries_on(conn, make_client, monkeypatch):
    """A page count that never ends (or a huge one) used to keep one sync reading forever."""
    monkeypatch.setattr(lastfm, "MAX_PAGES", 3)
    calls = []

    def endless(url, params):
        calls.append(params["page"])
        assert len(calls) <= 20, "paging never stopped"
        uts = 1791400000 - 10 * len(calls)
        attr = {"page": str(params["page"]), "totalPages": "1000000"}
        track = a_track(str(uts), name=f"Track {len(calls)}")
        return FakeResponse(200, {"recenttracks": {"track": [track], "@attr": attr}})

    messages = []
    client, _ = make_client(endless)
    result = lastfm.sync(conn, client, SETTINGS, out=messages.append, now=lambda: NOW_1)
    assert result.status == "success"
    assert calls == [1, 2, 3]
    window = conn.execute("SELECT status, cursor_unix FROM sync_lastfm_windows").fetchone()
    assert window["status"] == "open" and window["cursor_unix"] == 1791400000 - 30
    assert any("carries on" in m for m in messages)


def error_8(url, params):
    return FakeResponse(
        200, {"error": 8, "message": "Operation failed - Most likely the backend failed."}
    )


def test_a_last_fm_outage_is_said_plainly_and_gives_up_quickly(conn, make_client, sleeper):
    client, transport = make_client(error_8)
    messages = []
    result = lastfm.sync(conn, client, SETTINGS, out=messages.append, now=lambda: NOW_1)
    assert result.status == "failed"
    assert len(transport.calls) == lastfm.RETRIES + 1
    assert sum(sleeper.delays) <= 10  # seconds waited in all, not half a minute
    line = messages[-1]
    assert "having trouble" in line and "error 8" in line
    assert "gave up" not in line and "Most likely" not in line
    assert f"{lastfm.RETRIES + 1} times" in line
    assert "next sync" in line
    # The log of runs keeps the full technical text.
    error = conn.execute("SELECT error_message FROM sync_runs ORDER BY sync_run_id DESC").fetchone()
    assert "Last.fm error 8" in error[0]


def test_a_bad_key_still_says_what_is_wrong(conn, make_client):
    client, _ = make_client(
        lambda url, params: FakeResponse(403, {"error": 10, "message": "Invalid API key"})
    )
    messages = []
    lastfm.sync(conn, client, SETTINGS, out=messages.append, now=lambda: NOW_1)
    assert "Last.fm refused the API key (error 10)" in messages[-1]
    assert "having trouble" not in messages[-1]


def test_covers_are_filled_from_stored_pages_and_a_second_pass_writes_nothing(conn, make_client):
    """The backfill parses only the scrobbles still missing a cover: every track on those
    pages used to come back and be updated again, about 17,000 writes that changed
    nothing under the write lock on a real library."""
    cover = "https://lastfm.freetls.fastly.net/i/u/300x300/example-{}.png"
    tracks = [
        {**a_track(str(1791400000 + n), name=f"Track {n}"), "image": [
            {"size": "extralarge", "#text": cover.format(n)}
        ]}
        for n in range(4)
    ] + [a_track("1791400009", name="No cover"), "not a track"]  # fmt: skip
    client, _ = make_client(lambda url, params: one_page(tracks))
    lastfm.sync(conn, client, SETTINGS, out=lambda line: None, now=lambda: NOW_1)
    conn.execute(
        "UPDATE stg_lastfm_scrobbles SET image_url = NULL "
        "WHERE track_name IN ('Track 1', 'Track 3')"
    )
    conn.execute("UPDATE core_item_images SET url = 'https://example.invalid/old.png'")
    found = lastfm.stored_images(conn)
    assert sorted(found) == [
        (cover.format(1), 1791400001, "Example Artist", "Track 1"),
        (cover.format(3), 1791400003, "Example Artist", "Track 3"),
    ]
    assert lastfm.backfill_images(conn, found) == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM stg_lastfm_scrobbles WHERE image_url IS NULL"
    ).fetchone()[0] == 1  # fmt: skip
    assert [row[0] for row in conn.execute("SELECT url FROM core_item_images")] == [
        cover.format(3)  # the album's newest play
    ]
    changes = conn.total_changes
    assert lastfm.stored_images(conn) == []
    assert lastfm.backfill_images(conn, []) == 1
    assert conn.total_changes == changes
