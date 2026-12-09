"""Last.fm sync: scrobbles from user.getrecenttracks.

Last.fm only knows about plays from devices that scrobble to it, which varies by
person. Every play event is stored with the profile's capture scope setting
(desktop_only, mobile_only, all_devices, or unknown) as it was when synced.

Why windows instead of "fetch everything newer than my latest scrobble"?
Last.fm returns newest first. If a first full sync dies on page 5 of 40, only the
newest scrobbles are stored, and a naive "newer than latest" query would never go
back for the older pages. So each run fetches a fixed time window [from, to) and
records a cursor (the oldest scrobble committed so far) in sync_lastfm_windows.
An interrupted window stays 'open' and the next run finishes it first.

API behavior this relies on (checked against the live API): `from` is inclusive,
`to` is exclusive.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from taste import core, local_time, raw, sync_report
from taste import settings as profile_settings
from taste.config import LastfmSettings
from taste.db import transaction, unix_to_utc, utc_now
from taste.http_client import RETRYABLE_HTTP_STATUSES, ApiError, HttpClient
from taste.raw import discard_if_unused, store_page
from taste.sources.coerce import BadRow, as_int, opt_int, opt_str, say_skipped
from taste.sync_log import SyncRun

SOURCE = "lastfm"
API_URL = "https://ws.audioscrobbler.com/2.0/"
METHOD = "user.getrecenttracks"
PAGE_LIMIT = 200
# Pages one window reads in a sync: 2 million plays at 200 a page. A window stopped here
# stays open, and the next sync carries on from its cursor.
MAX_PAGES = 10_000
LATEST_UNIX = 253402300799  # 9999-12-31 23:59:59 UTC, the last time our text format holds
# Last.fm accepts scrobbles timestamped up to 14 days in the past, so by default
# each incremental run re-checks that far back (the lastfm_lookback_days setting).
# Dedupe makes the overlap harmless.
DAY_SECONDS = 24 * 60 * 60
YEAR_SECONDS = 365 * DAY_SECONDS
KEY_SEPARATOR = "\x1f"  # joins names into identity keys; can't appear in a title
# Last.fm returns this image for anything it has no picture for (all artists, some albums).
PLACEHOLDER_IMAGE = "2a96cbd8b46e442fc41c2b86b821562f"


def image_url(images: Any) -> str | None:
    """Best real image from a Last.fm image list, or None for missing or placeholder."""
    if not isinstance(images, list):
        return None
    by_size = {i.get("size"): i.get("#text") for i in images if isinstance(i, dict)}
    for size in ("extralarge", "large", "mega", "medium"):
        url = by_size.get(size)
        if url and isinstance(url, str) and PLACEHOLDER_IMAGE not in url:
            return url
    return None


# Last.fm error codes that mean "try again later".
RETRYABLE_ERRORS = {
    8: "operation failed",
    11: "service offline",
    16: "service temporarily unavailable",
    29: "rate limit exceeded",
}


# Waits before a retry are 2, 4, ... seconds, so 2 retries is a few seconds in all. Last.fm
# outages last minutes to days, and a sync that stops carries on from its saved place,
# so waiting half a minute on every request just made an outage look like a hang.
RETRIES = 2


def limit_retries(client: HttpClient) -> None:
    """Make this client give up on Last.fm after RETRIES retries."""
    client.max_retries = min(client.max_retries, RETRIES)


@dataclass
class SyncResult:
    source: str
    status: str
    run_id: int
    mode: str
    pages_fetched: int
    rows_fetched: int
    rows_inserted: int
    events_loaded: int = 0
    error: str | None = None


def check_error(status: int, data: Any) -> None:
    """Raise for Last.fm errors. Shared by every Last.fm call."""
    # Last.fm can return an error body with HTTP 200, so check the body first.
    if isinstance(data, dict) and "error" in data:
        code = data.get("error")
        message = data.get("message", "")
        raise ApiError(
            f"Last.fm error {code}: {message}",
            retryable=code in RETRYABLE_ERRORS,
            status=status,
        )
    if status in RETRYABLE_HTTP_STATUSES:
        raise ApiError(f"Last.fm HTTP {status}", retryable=True, status=status)
    if status >= 400:
        raise ApiError(f"Last.fm HTTP {status}", retryable=False, status=status)


def check_response(status: int, data: Any) -> None:
    check_error(status, data)
    if not isinstance(data, dict) or "recenttracks" not in data:
        # Seen once during API probing: a response without the expected key that
        # worked on the next try.
        raise ApiError("Last.fm response is missing 'recenttracks'", retryable=True, status=status)


def sync(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: LastfmSettings,
    out: Callable[[str], None] = print,
    *,
    now: Callable[[], int] = lambda: int(time.time()),
    lookback_seconds: int | None = None,
    page_limit: int = PAGE_LIMIT,
) -> SyncResult:
    """Sync scrobbles. `lookback_seconds` overrides the profile setting (for tests)."""
    limit_retries(client)
    run = SyncRun(conn, SOURCE, "incremental")
    events_loaded = 0
    scope = profile_settings.get(conn, "lastfm_capture_scope")
    if lookback_seconds is None:
        lookback_seconds = profile_settings.get(conn, "lastfm_lookback_days") * DAY_SECONDS
    history = profile_settings.get(conn, "lastfm_history")
    floor = 0 if history == "all" else max(0, now() - int(history) * YEAR_SECONDS)
    account = settings.username.lower()  # Last.fm usernames ignore case
    try:
        # Catch up on anything a crashed run left in staging but not in core.
        with transaction(conn):
            events_loaded += load_core(conn, scope)
            # Windows say what one account's history covers. Those from before windows
            # kept a username were this account's; another account's open windows stop.
            conn.execute(
                "UPDATE sync_lastfm_windows SET username = ? WHERE username = ''", (account,)
            )
            conn.execute(
                "UPDATE sync_lastfm_windows SET status = 'superseded' "
                "WHERE status = 'open' AND username <> ?",
                (account,),
            )

        open_windows = conn.execute(
            "SELECT * FROM sync_lastfm_windows WHERE status = 'open' AND username = ? "
            "ORDER BY window_id",
            (account,),
        ).fetchall()
        high_water = conn.execute(
            "SELECT MAX(to_unix) FROM sync_lastfm_windows WHERE status = 'complete' "
            "AND username = ?",
            (account,),
        ).fetchone()[0]
        if open_windows:
            run.set_mode("resume")
        elif high_water is None:
            run.set_mode("full")

        for window in open_windows:
            out(f"Last.fm: resuming an interrupted sync (window {window['window_id']})")
            _fetch_window(conn, client, settings, run, window, out, page_limit)

        high_water = conn.execute(
            "SELECT MAX(to_unix) FROM sync_lastfm_windows WHERE status = 'complete' "
            "AND username = ?",
            (account,),
        ).fetchone()[0]
        from_unix = floor if high_water is None else max(0, high_water - lookback_seconds)
        window = _open_window(conn, run, account, from_unix, now())
        _fetch_window(conn, client, settings, run, window, out, page_limit)
        oldest = conn.execute(
            "SELECT MIN(from_unix) FROM sync_lastfm_windows WHERE status = 'complete' "
            "AND username = ?",
            (account,),
        ).fetchone()[0]
        if oldest is not None and oldest > floor:
            # A longer history was chosen after the first sync: read the older plays once.
            out("Last.fm: reading older plays for the longer history setting")
            window = _open_window(conn, run, account, floor, oldest)
            _fetch_window(conn, client, settings, run, window, out, page_limit)

        with transaction(conn):
            events_loaded += load_core(conn, scope)
            local_time.refresh(conn)
        run.finish("success")
        status, error = "success", None
        out(
            f"Last.fm: {run.rows_fetched} scrobbles fetched, {run.rows_inserted} new "
            f"(capture scope: {profile_settings.CAPTURE_SCOPES[scope].lower()})"
        )
    except ApiError as exc:
        status, error = "failed", str(exc)
        run.finish(status, error)
        out(
            sync_report.failed(
                "Last.fm",
                "sync",
                exc,
                "the plays after the last saved page. Nothing is lost: the next sync picks up "
                "where this one stopped",
            )
        )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    return SyncResult(
        SOURCE,
        status,
        run.run_id,
        run.mode,
        run.pages_fetched,
        run.rows_fetched,
        run.rows_inserted,
        events_loaded,
        error,
    )


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------


def _open_window(
    conn: sqlite3.Connection, run: SyncRun, account: str, from_unix: int, to_unix: int
):
    window_id = conn.execute(
        "INSERT INTO sync_lastfm_windows (opened_by_run_id, from_unix, to_unix, status, "
        "username) VALUES (?, ?, ?, 'open', ?)",
        (run.run_id, from_unix, to_unix, account),
    ).lastrowid
    return conn.execute(
        "SELECT * FROM sync_lastfm_windows WHERE window_id = ?", (window_id,)
    ).fetchone()


def _fetch_window(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: LastfmSettings,
    run: SyncRun,
    window: sqlite3.Row,
    out: Callable[[str], None],
    page_limit: int,
) -> None:
    """Fetch one window newest-first, committing each page with the window cursor."""
    window_id = window["window_id"]
    cursor = window["cursor_unix"]
    # `to` is exclusive, so +1 re-fetches the cursor's own second. Dedupe drops repeats.
    upper = window["to_unix"] if cursor is None else min(window["to_unix"], cursor + 1)
    page = 1
    skipped: list[str] = []
    while True:
        params = {
            "method": METHOD,
            "user": settings.username,
            "api_key": settings.api_key,
            "format": "json",
            "limit": page_limit,
            "from": window["from_unix"],
            "to": upper,
            "page": page,
            "extended": 0,
        }
        response = client.get_json(API_URL, params=params, checker=check_response)
        recent = response.data["recenttracks"]
        # A page that doesn't say how many pages there are, or has none of its tracks,
        # can't close the window: read as complete, the history would skip those plays.
        attr = recent.get("@attr") if isinstance(recent, dict) else None
        try:
            total_pages = int(attr["totalPages"])
        except (KeyError, TypeError, ValueError):
            total_pages = -1
        tracks = recent.get("track") if isinstance(recent, dict) else None
        if total_pages < 0 or (page <= total_pages and not tracks):
            raise ApiError("Last.fm sent an incomplete page of plays", retryable=False)
        scrobbles = parse_tracks(tracks, skipped)

        with transaction(conn):
            raw_id = store_page(
                conn,
                sync_run_id=run.run_id,
                source=SOURCE,
                endpoint=METHOD,
                params=params,
                page_number=page,
                http_status=response.status,
                payload=response.data,
            )
            inserted = _insert_scrobbles(conn, scrobbles, raw_id)
            if inserted == 0:
                # Nothing new (usually a lookback page): don't keep a copy of it.
                discard_if_unused(conn, raw_id)
            run.rows_inserted += inserted
            run.pages_fetched += 1
            run.rows_fetched += len(scrobbles)
            if scrobbles:
                oldest = min(s["played_at_unix"] for s in scrobbles)
                cursor = oldest if cursor is None else min(cursor, oldest)
            done = page >= total_pages
            conn.execute(
                "UPDATE sync_lastfm_windows SET cursor_unix = ?, status = ?, completed_at = ? "
                "WHERE window_id = ?",
                (cursor, "complete" if done else "open", utc_now() if done else None, window_id),
            )
            run.save()

        out(
            f"Last.fm: page {page} of {max(total_pages, 1)} "
            f"({run.rows_inserted} new scrobbles so far)"
        )
        if done:
            say_skipped("Last.fm", "scrobbles", skipped, out)
            return
        if page >= MAX_PAGES:
            say_skipped("Last.fm", "scrobbles", skipped, out)
            out(f"Last.fm: stopped after {MAX_PAGES} pages; the next sync carries on from there")
            return
        page += 1


def parse_tracks(tracks: Any, skipped: list[str] | None = None) -> list[dict[str, Any]]:
    """Clean scrobbles from a recenttracks page, skipping the now-playing track.

    Now-playing has no timestamp and isn't a finished scrobble. A track that can't be
    read (no usable time, a name that isn't text) is left out, and the field that was
    wrong goes in `skipped`.
    """
    if tracks is None:
        return []
    if isinstance(tracks, dict):  # Last.fm sends a bare object when there's only one
        tracks = [tracks]
    if not isinstance(tracks, list):
        tracks = [tracks]
    scrobbles = []
    for track in tracks:
        try:
            scrobble = _scrobble(track)
        except BadRow as exc:
            if skipped is not None:
                skipped.append(exc.field)
            continue
        if scrobble is not None:
            scrobbles.append(scrobble)
    return scrobbles


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _name(value: Any, field: str) -> str:
    """A name Last.fm sent, '' when it sent none. Anything but text can't be stored."""
    if isinstance(value, str):
        return value
    raise BadRow(field)


def _scrobble(track: Any) -> dict[str, Any] | None:
    if not isinstance(track, dict):
        raise BadRow("track")
    if _dict(track.get("@attr")).get("nowplaying") == "true" or "date" not in track:
        return None
    date = track["date"]
    if not isinstance(date, dict):
        raise BadRow("date")
    uts = as_int(date.get("uts"), "date")
    if not 0 <= uts <= LATEST_UNIX:
        raise BadRow("date")
    artist = track.get("artist") or {}
    if not isinstance(artist, dict):
        raise BadRow("artist")
    album = _dict(track.get("album"))
    return {
        "played_at_unix": uts,
        "played_at_utc": unix_to_utc(uts),
        "artist_name": _name(artist.get("#text", ""), "artist"),
        "artist_mbid": opt_str(artist.get("mbid")) or "",
        "track_name": _name(track.get("name", ""), "name"),
        "track_mbid": opt_str(track.get("mbid")) or "",
        "album_name": opt_str(album.get("#text")) or "",
        "album_mbid": opt_str(album.get("mbid")) or "",
        "track_url": opt_str(track.get("url")),
        "image_url": image_url(track.get("image")),
    }


def _insert_scrobbles(conn: sqlite3.Connection, scrobbles: list[dict[str, Any]], raw_id: int):
    inserted = 0
    now = utc_now()
    for s in scrobbles:
        cursor = conn.execute(
            "INSERT INTO stg_lastfm_scrobbles (played_at_unix, played_at_utc, artist_name, "
            "artist_mbid, track_name, track_mbid, album_name, album_mbid, track_url, image_url, "
            "raw_page_id, loaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (played_at_unix, artist_name, track_name) DO NOTHING",
            (
                s["played_at_unix"],
                s["played_at_utc"],
                s["artist_name"],
                s["artist_mbid"],
                s["track_name"],
                s["track_mbid"],
                s["album_name"],
                s["album_mbid"],
                s["track_url"],
                s["image_url"],
                raw_id,
                now,
            ),
        )
        inserted += cursor.rowcount
    return inserted


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------


def _pipe_key(played_at_unix: int, artist_name: str, track_name: str) -> str:
    return f"{played_at_unix}|{artist_name}|{track_name}"


def event_key(played_at_unix: int, artist_name: str, track_name: str) -> str:
    """'unix|artist|track'. A name with '|' in it would make two plays share that key
    ('A|B' + 'C' and 'A' + 'B|C'), so those use KEY_SEPARATOR instead. Every other key
    keeps the form it always had."""
    if "|" in artist_name or "|" in track_name:
        return KEY_SEPARATOR.join((str(played_at_unix), artist_name, track_name))
    return _pipe_key(played_at_unix, artist_name, track_name)


# event_key in SQL, for the staging rows not yet in core.
_EVENT_KEY_SQL = (
    "CASE WHEN instr(s.artist_name, '|') > 0 OR instr(s.track_name, '|') > 0 "
    "THEN CAST(s.played_at_unix AS TEXT) || char(31) || s.artist_name || char(31) || s.track_name "
    "ELSE CAST(s.played_at_unix AS TEXT) || '|' || s.artist_name || '|' || s.track_name END"
)


def load_core(conn: sqlite3.Connection, capture_scope: str) -> int:
    """Load staging scrobbles that aren't in core yet. Returns how many events were added.

    New events get `capture_scope`. Events already in core keep the scope they had.
    """
    rows = conn.execute(
        "SELECT s.* FROM stg_lastfm_scrobbles s WHERE NOT EXISTS ("
        "  SELECT 1 FROM core_behavior_events e WHERE e.source = ? AND e.source_event_key = "
        f"  {_EVENT_KEY_SQL}"
        ") ORDER BY s.played_at_unix",
        (SOURCE,),
    ).fetchall()

    artists: dict[str, int] = {}
    tracks: dict[str, int] = {}
    albums: dict[str, int] = {}
    album_links: set[tuple[int, int]] = set()
    added = 0
    for row in rows:
        artist_key = row["artist_name"].lower()
        creator_id = artists.get(artist_key)
        if creator_id is None:
            creator_id = core.upsert_creator(
                conn,
                source=SOURCE,
                id_type="lastfm_artist_key",
                external_id=artist_key,
                name=row["artist_name"],
            )
            artists[artist_key] = creator_id
        if row["artist_mbid"]:
            core.add_creator_external_id(
                conn, creator_id, SOURCE, "musicbrainz_artist", row["artist_mbid"]
            )

        track_key = f"{artist_key}{KEY_SEPARATOR}{row['track_name'].lower()}"
        track_id = tracks.get(track_key)
        if track_id is None:
            # refresh=False: rows load oldest first, so the oldest scrobble's spelling
            # becomes the display title and doesn't flip when a new spelling shows up.
            track_id = core.upsert_item(
                conn,
                source=SOURCE,
                id_type="lastfm_track_key",
                external_id=track_key,
                media_type="track",
                title=row["track_name"],
                refresh=False,
            )
            core.link_item_creator(conn, track_id, creator_id, "artist", SOURCE)
            tracks[track_key] = track_id
        if row["track_mbid"]:
            core.add_item_external_id(
                conn, track_id, SOURCE, "musicbrainz_recording", row["track_mbid"]
            )

        if row["album_name"]:
            album_key = f"{artist_key}{KEY_SEPARATOR}{row['album_name'].lower()}"
            album_id = albums.get(album_key)
            if album_id is None:
                album_id = core.upsert_item(
                    conn,
                    source=SOURCE,
                    id_type="lastfm_album_key",
                    external_id=album_key,
                    media_type="album",
                    title=row["album_name"],
                    refresh=False,
                )
                core.link_item_creator(conn, album_id, creator_id, "artist", SOURCE)
                albums[album_key] = album_id
            if (album_id, track_id) not in album_links:
                core.link_items(conn, album_id, track_id, "appears_on", SOURCE)
                album_links.add((album_id, track_id))
            if row["album_mbid"]:
                core.add_item_external_id(
                    conn, album_id, SOURCE, "musicbrainz_release", row["album_mbid"]
                )
            if row["image_url"]:
                core.set_item_image(conn, album_id, SOURCE, "cover", row["image_url"])

        key = event_key(row["played_at_unix"], row["artist_name"], row["track_name"])
        legacy = _pipe_key(row["played_at_unix"], row["artist_name"], row["track_name"])
        if key != legacy:
            # Loaded before under the shared '|' key: replace that event. Only names with
            # '|' make a key with more than two, so it can't be another play's own key.
            core.delete_event(conn, SOURCE, legacy)
        added += core.upsert_event(
            conn,
            item_id=track_id,
            source=SOURCE,
            event_type="play",
            occurred_at_utc=row["played_at_utc"],
            occurred_at_unix=row["played_at_unix"],
            time_precision="second",
            time_basis="source_timestamp",
            capture_scope=capture_scope,
            source_event_key=key,
        )
    return added


def stored_images(conn: sqlite3.Connection) -> list[tuple[str, int, str, str]]:
    """(cover, played at, artist, track) from the raw pages of scrobbles that have no
    cover yet. Only reads, so it can run before the write lock is taken: the pages are
    parsed again on every enrichment (a scrobble Last.fm gave no cover keeps none).

    Only those scrobbles: their pages hold hundreds that already have a cover, and
    setting those again was about 17,000 updates that changed nothing, under the write
    lock, on every enrichment (2026-12-09). Tracks played at another time are left out
    before the full parse, which was most of the time this took.
    """
    missing = {
        (row[0], row[1], row[2])
        for row in conn.execute(
            "SELECT played_at_unix, artist_name, track_name FROM stg_lastfm_scrobbles "
            "WHERE image_url IS NULL"
        )
    }
    times = {key[0] for key in missing}
    pages = conn.execute(
        "SELECT DISTINCT p.raw_page_id, p.payload, p.payload_encoding FROM raw_api_pages p "
        "JOIN stg_lastfm_scrobbles s ON s.raw_page_id = p.raw_page_id "
        "WHERE s.image_url IS NULL"
    ).fetchall()
    found = []
    for page in pages:
        recent = raw.read_page(page["payload"], page["payload_encoding"]).get("recenttracks") or {}
        tracks = recent.get("track")
        if isinstance(tracks, list):  # a track parse_tracks can't time is skipped there too
            tracks = [t for t in tracks if opt_int(_dict(_dict(t).get("date")).get("uts")) in times]
        for s in parse_tracks(tracks):
            key = (s["played_at_unix"], s["artist_name"], s["track_name"])
            if s["image_url"] and key in missing:
                found.append((s["image_url"], *key))
    return found


def backfill_images(
    conn: sqlite3.Connection, found: list[tuple[str, int, str, str]] | None = None
) -> int:
    """Fill in cover art for scrobbles stored before covers were kept, from raw pages
    (`found`, from stored_images; read here when not given).

    No API calls: the raw layer already holds every page as fetched. Returns how
    many album covers were set.
    """
    conn.executemany(
        "UPDATE stg_lastfm_scrobbles SET image_url = ? WHERE played_at_unix = ? "
        "AND artist_name = ? AND track_name = ? AND image_url IS NULL",
        stored_images(conn) if found is None else found,
    )
    covers = conn.execute(
        "SELECT artist_name, album_name, image_url FROM stg_lastfm_scrobbles "
        "WHERE album_name <> '' AND image_url IS NOT NULL ORDER BY played_at_unix"
    ).fetchall()
    latest: dict[str, str] = {}
    for row in covers:  # newest wins
        key = f"{row['artist_name'].lower()}{KEY_SEPARATOR}{row['album_name'].lower()}"
        latest[key] = row["image_url"]
    # Every album's id and cover in two reads, and only a changed cover is written: one
    # lookup and one upsert per album held the write lock about 27 ms for 2,000 albums
    # whose covers were already right (2026-12-09).
    albums = dict(
        conn.execute(
            "SELECT external_id, item_id FROM core_item_external_ids "
            "WHERE source = ? AND id_type = 'lastfm_album_key'",
            (SOURCE,),
        ).fetchall()
    )
    stored = dict(
        conn.execute(
            "SELECT item_id, url FROM core_item_images WHERE source = ? AND kind = 'cover'",
            (SOURCE,),
        ).fetchall()
    )
    count = 0
    for key, url in latest.items():
        item_id = albums.get(key)
        if item_id is not None:
            if stored.get(item_id) != url:
                core.set_item_image(conn, item_id, SOURCE, "cover", url)
            count += 1
    return count
