"""MyAnimeList sync: my full anime list via the official API v2.

MAL has no "changed since" filter and the list is small (under 1,000 entries),
so every sync pulls the whole list and upserts it. Steps:

1. Fetch every page (following paging.next) and store each one in raw_api_pages.
2. In one transaction, upsert staging, detect removed entries, and load core.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, quote, urlparse

from taste import core, local_time, sync_report
from taste.config import MalSettings
from taste.db import transaction, utc_now, utc_to_unix
from taste.http_client import (
    RETRYABLE_HTTP_STATUSES,
    ApiError,
    HttpClient,
)
from taste.raw import store_page
from taste.sources.coerce import (
    BadRow,
    RowGuard,
    as_id,
    as_int,
    as_str,
    as_utc,
    lost_most,
    opt_float,
    opt_id,
    opt_int,
    opt_str,
)
from taste.sync_log import SyncRun

SOURCE = "mal"
API_BASE = "https://api.myanimelist.net/v2"
ENDPOINT = "/users/{username}/animelist"
PAGE_LIMIT = 1000  # the API's maximum; 1001 returns HTTP 400
SCORE_MIN, SCORE_MAX = 1.0, 10.0
CAPTURE_SCOPE = "self_reported"
API_HOST = "api.myanimelist.net"
MAX_PAGES = 100  # a safety stop: 100,000 entries
# Episode events one entry can add in a sync: never past the show's length, or this many
# when MAL doesn't know it. A count far past either made millions of rows.
MAX_EPISODE_EVENTS = 10_000

LIST_STATUS_FIELDS = [
    "status",
    "score",
    "num_episodes_watched",
    "is_rewatching",
    "start_date",
    "finish_date",
    "updated_at",
    "num_times_rewatched",
    "priority",
    "rewatch_value",
    "tags",
    "comments",
]
ANIME_FIELDS = [
    "title",
    "alternative_titles",
    "media_type",
    "num_episodes",
    "start_season",
    "broadcast",
    "genres",
    "studios",
    "mean",
    "num_scoring_users",
    "status",
    "start_date",
    "end_date",
    "rating",
    "source",
    "average_episode_duration",
    "main_picture",
    "nsfw",
    "num_list_users",
    "popularity",
    "rank",
]
FIELDS = f"list_status{{{','.join(LIST_STATUS_FIELDS)}}},{','.join(ANIME_FIELDS)}"

_DATE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")


@dataclass
class SyncResult:
    source: str
    status: str
    run_id: int
    pages_fetched: int
    rows_fetched: int
    rows_inserted: int
    rows_updated: int
    rows_removed: int = 0
    error: str | None = None


def check_response(status: int, data: Any) -> None:
    if status in RETRYABLE_HTTP_STATUSES:
        raise ApiError(f"MAL HTTP {status}", retryable=True, status=status)
    if status >= 400:
        detail = data.get("message") or data.get("error") if isinstance(data, dict) else ""
        raise ApiError(f"MAL HTTP {status}: {detail}", retryable=False, status=status)
    if not isinstance(data, dict) or "data" not in data:
        raise ApiError("MAL response is missing the 'data' key", retryable=True, status=status)


def sync(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: MalSettings,
    out: Callable[[str], None] = print,
) -> SyncResult:
    run = SyncRun(conn, SOURCE, "full")
    removed = 0
    try:
        pages, complete = _fetch_all_pages(conn, client, settings, run, out)
        if complete:
            extra, complete = _confirm_missing(conn, client, settings, run, out, pages)
            pages += extra
        with transaction(conn):
            removed = _load(conn, run, pages, complete, out)
            local_time.refresh(conn)
            run.save()
        run.finish("success")
        out(
            f"MAL: {run.rows_fetched} entries, {run.rows_inserted} new, "
            f"{run.rows_updated} changed, {removed} removed"
        )
        status, error = "success", None
    except ApiError as exc:
        status, error = "failed", str(exc)
        run.finish(status, error)
        out(
            sync_report.failed(
                "MyAnimeList",
                "sync",
                exc,
                "nothing from MyAnimeList was saved this time, and the next sync tries again",
            )
        )
    except Exception as exc:
        # Unexpected bug: record it (redacted) and let the traceback through.
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    return SyncResult(
        SOURCE,
        status,
        run.run_id,
        run.pages_fetched,
        run.rows_fetched,
        run.rows_inserted,
        run.rows_updated,
        removed,
        error,
    )


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------


def _next_page(value: Any) -> str | None:
    """paging.next, only when it's another page of a MAL user's list. Any other link
    would get the client ID header, so it's refused rather than fetched."""
    if value in (None, ""):
        return None
    try:
        parts = urlparse(value) if isinstance(value, str) else None
        port = parts.port if parts else None
    except ValueError:
        parts = None
    if (
        parts is None
        or parts.scheme != "https"
        or parts.hostname != API_HOST
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or not parts.path.startswith("/v2/users/")
        or not parts.path.endswith("/animelist")
    ):
        raise ApiError("MAL sent a next page somewhere else", retryable=False)
    return value


def _fetch_all_pages(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: MalSettings,
    run: SyncRun,
    out: Callable[[str], None],
) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
    """Every page of the list, each stored raw, and whether the read reached the last
    page (False when MAX_PAGES stopped it, so nothing counts as removed)."""
    url: str | None = f"{API_BASE}/users/{quote(settings.username, safe='')}/animelist"
    # Always with adult shows: without nsfw=true MAL silently leaves them out, and a sync
    # would then treat them as removed and delete their history. "Include NSFW anime"
    # only decides whether they're shown (the user's call, 2026-10-19).
    params: dict[str, Any] | None = {"limit": PAGE_LIMIT, "fields": FIELDS, "nsfw": "true"}
    headers = {"X-MAL-CLIENT-ID": settings.client_id}
    pages: list[tuple[int, dict[str, Any]]] = []
    page_number = 1
    while url:
        if page_number > MAX_PAGES:
            out(f"MAL: stopped after {MAX_PAGES} pages; nothing counts as removed this time")
            return pages, False
        response = client.get_json(url, params=params, headers=headers, checker=check_response)
        # paging.next already carries every query parameter, so record those for later pages.
        recorded = params if params is not None else dict(parse_qsl(urlparse(url).query))
        entries = response.data["data"]
        if not isinstance(entries, list):
            raise ApiError("MAL sent a page without a list of entries", retryable=False)
        with transaction(conn):
            raw_id = store_page(
                conn,
                sync_run_id=run.run_id,
                source=SOURCE,
                endpoint=ENDPOINT,
                params=recorded,
                page_number=page_number,
                http_status=response.status,
                payload=response.data,
            )
            run.pages_fetched += 1
            run.rows_fetched += len(entries)
            run.save()
        out(f"MAL: page {page_number} fetched ({len(entries)} entries)")
        pages.append((raw_id, response.data))
        paging = response.data.get("paging")
        url = _next_page(paging.get("next") if isinstance(paging, dict) else None)
        params = None
        page_number += 1
    return pages, True


def _confirm_missing(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: MalSettings,
    run: SyncRun,
    out: Callable[[str], None],
    pages: list[tuple[int, dict[str, Any]]],
) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
    """MAL pages by offset, so an edit between two page requests can shift the list and
    leave an entry on neither page; it would then be treated as removed, history and all.
    When a read of several pages misses entries that were on the list, or any read misses
    most of them (an empty answer, say), the list is read again, and the missing entries
    it does find are kept (as extra pages). An entry missing from both reads really
    was removed. Also returns whether the second read was whole."""
    seen = {_entry_id(entry) for _, payload in pages for entry in payload["data"]}
    listed = {
        r[0]
        for r in conn.execute(
            "SELECT mal_anime_id FROM stg_mal_list_entries WHERE removed_at IS NULL"
        )
    }
    missing = listed - seen
    if not missing or (len(pages) == 1 and not lost_most(missing, listed)):
        return [], True
    out(f"MAL: {len(missing)} entries weren't in that read; reading the list again to be sure")
    fetched = run.rows_fetched
    again, complete = _fetch_all_pages(conn, client, settings, run, out)
    found = [
        (raw_id, {"data": [e for e in payload["data"] if _entry_id(e) in missing]})
        for raw_id, payload in again
    ]
    run.rows_fetched = fetched + sum(len(p["data"]) for _, p in found)
    return [(raw_id, payload) for raw_id, payload in found if payload["data"]], complete


def _entry_id(entry: Any) -> int | None:
    node = entry.get("node") if isinstance(entry, dict) else None
    return opt_id(node.get("id")) if isinstance(node, dict) else None


# ---------------------------------------------------------------------------
# Staging and core
# ---------------------------------------------------------------------------


def _load(
    conn: sqlite3.Connection,
    run: SyncRun,
    pages: list[tuple[int, dict[str, Any]]],
    complete: bool = True,
    out: Callable[[str], None] = print,
) -> int:
    """Load every fetched entry into staging and core. Returns the number of removals.

    An entry that can't be read is skipped (and said so), and then nothing counts as
    removed: the skipped one wasn't seen, but it's still on the list."""
    now = utc_now()
    guard = RowGuard(conn)
    for raw_id, payload in pages:
        for entry in payload["data"]:
            with guard.row():
                if not isinstance(entry, dict):
                    raise BadRow("entry")
                node, list_status = entry.get("node"), entry.get("list_status")
                if not isinstance(node, dict):
                    raise BadRow("node")
                if not isinstance(list_status, dict):
                    raise BadRow("list_status")
                anime_id = upsert_stg_anime(conn, node, raw_id, now)
                change, before = _upsert_stg_list_entry(
                    conn, anime_id, list_status, run.run_id, raw_id, now
                )
                if change == "inserted":
                    run.rows_inserted += 1
                elif change == "updated":
                    run.rows_updated += 1
                _load_core(conn, anime_id, before)
    guard.report("MAL", "entries", out)
    if guard.skipped or not complete:
        return 0
    # Only reached when every page came back, so a missing entry really was removed.
    return _apply_removals(conn, run.run_id, now)


def _none_if_blank(value: Any) -> Any:
    return value if value not in ("", None) else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def poster_url(node: dict[str, Any]) -> str | None:
    picture = _dict(node.get("main_picture"))
    return opt_str(picture.get("medium")) or opt_str(picture.get("large"))


def upsert_stg_anime(conn: sqlite3.Connection, node: dict[str, Any], raw_id: int, now: str) -> int:
    """Upsert one anime from a list entry's node or a details response (same shape).
    Returns its id. Raises BadRow for a node without a usable id or title."""
    alt = _dict(node.get("alternative_titles"))
    season = _dict(node.get("start_season"))
    broadcast = _dict(node.get("broadcast"))
    anime_id = as_id(node.get("id"), "id")
    title = as_str(node.get("title"), "title")
    synonyms = alt.get("synonyms")
    conn.execute(
        "INSERT INTO stg_mal_anime (mal_anime_id, title, title_en, title_ja, synonyms_json, "
        "media_type, num_episodes, start_season_year, start_season, airing_status, start_date, "
        "end_date, content_rating, source_material, avg_episode_seconds, community_mean, "
        "num_scoring_users, main_picture_url, nsfw_rating, last_raw_page_id, loaded_at, "
        "num_list_users, popularity_rank, score_rank, synopsis, broadcast_day, broadcast_time) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (mal_anime_id) DO UPDATE SET title = excluded.title, "
        "title_en = excluded.title_en, title_ja = excluded.title_ja, "
        "synonyms_json = excluded.synonyms_json, media_type = excluded.media_type, "
        "num_episodes = excluded.num_episodes, start_season_year = excluded.start_season_year, "
        "start_season = excluded.start_season, airing_status = excluded.airing_status, "
        "start_date = excluded.start_date, end_date = excluded.end_date, "
        "content_rating = excluded.content_rating, source_material = excluded.source_material, "
        "avg_episode_seconds = excluded.avg_episode_seconds, "
        "community_mean = excluded.community_mean, "
        "num_scoring_users = excluded.num_scoring_users, "
        "main_picture_url = COALESCE(excluded.main_picture_url, stg_mal_anime.main_picture_url), "
        "nsfw_rating = COALESCE(excluded.nsfw_rating, stg_mal_anime.nsfw_rating), "
        "last_raw_page_id = excluded.last_raw_page_id, loaded_at = excluded.loaded_at, "
        "num_list_users = COALESCE(excluded.num_list_users, stg_mal_anime.num_list_users), "
        "popularity_rank = COALESCE(excluded.popularity_rank, stg_mal_anime.popularity_rank), "
        "score_rank = COALESCE(excluded.score_rank, stg_mal_anime.score_rank), "
        # The list doesn't send synopses (details do), so a list sync keeps the one we have.
        "synopsis = COALESCE(excluded.synopsis, stg_mal_anime.synopsis), "
        "broadcast_day = excluded.broadcast_day, broadcast_time = excluded.broadcast_time",
        (
            anime_id,
            title,
            _none_if_blank(opt_str(alt.get("en"))),
            _none_if_blank(opt_str(alt.get("ja"))),
            json.dumps(synonyms if isinstance(synonyms, list) else [], ensure_ascii=False),
            opt_str(node.get("media_type")),
            opt_int(node.get("num_episodes")) or None,  # 0 means unknown
            opt_int(season.get("year")),
            opt_str(season.get("season")),
            opt_str(node.get("status")),
            opt_str(node.get("start_date")),
            opt_str(node.get("end_date")),
            opt_str(node.get("rating")),
            opt_str(node.get("source")),
            opt_int(node.get("average_episode_duration")) or None,
            opt_float(node.get("mean")),
            opt_int(node.get("num_scoring_users")),
            poster_url(node),
            opt_str(node.get("nsfw")),
            raw_id,
            now,
            opt_int(node.get("num_list_users")),
            opt_int(node.get("popularity")),
            opt_int(node.get("rank")),
            _none_if_blank((opt_str(node.get("synopsis")) or "").strip()),
            _none_if_blank(opt_str(broadcast.get("day_of_the_week"))),
            _none_if_blank(opt_str(broadcast.get("start_time"))),
        ),
    )
    for table, column, key in (
        ("stg_mal_anime_genres", "genre", "genres"),
        ("stg_mal_anime_studios", "studio", "studios"),
    ):
        conn.execute(f"DELETE FROM {table} WHERE mal_anime_id = ?", (anime_id,))
        listed = node.get(key)
        for named in listed if isinstance(listed, list) else []:
            # One genre or studio that can't be read is left out, not the whole show.
            named = _dict(named)
            named_id, name = opt_id(named.get("id")), opt_str(named.get("name"))
            if named_id is None or name is None:
                continue
            conn.execute(
                f"INSERT INTO {table} (mal_anime_id, {column}_id, {column}_name) "
                f"VALUES (?, ?, ?) ON CONFLICT (mal_anime_id, {column}_id) DO NOTHING",
                (anime_id, named_id, name),
            )
    return anime_id


# Columns compared to decide whether a list entry changed since the last sync.
_TRACKED = [
    "status",
    "score",
    "num_episodes_watched",
    "is_rewatching",
    "num_times_rewatched",
    "priority",
    "rewatch_value",
    "tags_json",
    "comments",
    "start_date",
    "finish_date",
    "mal_updated_at",
]


def _upsert_stg_list_entry(
    conn: sqlite3.Connection,
    anime_id: int,
    ls: dict[str, Any],
    run_id: int,
    raw_id: int,
    now: str,
) -> tuple[str, sqlite3.Row | None]:
    """Upsert one list entry. Returns ('inserted', 'updated', or 'unchanged') and the
    entry as it was before this sync (None for an entry seen for the first time)."""
    watched = ls.get("num_episodes_watched")
    # Never below 0: a negative count would read as episodes un-watched.
    watched = 0 if watched is None else max(0, as_int(watched, "episodes watched"))
    tags = ls.get("tags")
    values = {
        "status": as_str(ls.get("status"), "status"),
        "score": opt_int(ls.get("score")) or None,  # MAL uses 0 for "not scored"
        "num_episodes_watched": watched,
        "is_rewatching": int(bool(ls.get("is_rewatching"))),
        "num_times_rewatched": opt_int(ls.get("num_times_rewatched")),
        "priority": opt_int(ls.get("priority")),
        "rewatch_value": opt_int(ls.get("rewatch_value")),
        "tags_json": json.dumps(tags if isinstance(tags, list) else [], ensure_ascii=False),
        "comments": opt_str(ls.get("comments")) or "",
        "start_date": _none_if_blank(opt_str(ls.get("start_date"))),
        "finish_date": _none_if_blank(opt_str(ls.get("finish_date"))),
        "mal_updated_at": as_utc(ls.get("updated_at"), "updated_at"),
    }
    existing = conn.execute(
        f"SELECT {', '.join(_TRACKED)}, removed_at FROM stg_mal_list_entries "
        "WHERE mal_anime_id = ?",
        (anime_id,),
    ).fetchone()

    if existing is None:
        cols = ["mal_anime_id", *_TRACKED, "first_seen_at", "last_seen_run_id", "last_raw_page_id"]
        conn.execute(
            f"INSERT INTO stg_mal_list_entries ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            (anime_id, *values.values(), now, run_id, raw_id),
        )
        return "inserted", None

    changed = existing["removed_at"] is not None or any(
        existing[col] != values[col] for col in _TRACKED
    )
    assignments = ", ".join(f"{col} = ?" for col in _TRACKED)
    conn.execute(
        f"UPDATE stg_mal_list_entries SET {assignments}, last_seen_run_id = ?, "
        "last_raw_page_id = ?, removed_at = NULL WHERE mal_anime_id = ?",
        (*values.values(), run_id, raw_id, anime_id),
    )
    before = None if existing["removed_at"] is not None else existing
    return ("updated" if changed else "unchanged"), before


def date_event_time(value: str | None) -> tuple[str, str] | None:
    """Turn a MAL date (possibly partial) into (occurred_at_utc, precision).

    These are calendar dates I typed in, with no time of day or time zone, so the
    time part is always 00:00:00 and the precision says how much to trust it.
    """
    if not value or not _DATE.fullmatch(value):
        return None
    if len(value) == 10:
        return f"{value} 00:00:00", "day"
    if len(value) == 7:
        return f"{value}-01 00:00:00", "month"
    return f"{value}-01-01 00:00:00", "year"


def load_anime_core(conn: sqlite3.Connection, anime_id: int) -> int:
    """Load one anime's own facts (not my opinion of it) into core. Returns its item_id.

    Used for shows on my list and for recommendation candidates that aren't.
    """
    anime = conn.execute(
        "SELECT * FROM stg_mal_anime WHERE mal_anime_id = ?", (anime_id,)
    ).fetchone()
    release_year = anime["start_season_year"]
    start = anime["start_date"]
    if release_year is None and isinstance(start, str) and start[:4].isdigit():
        release_year = int(start[:4])
    item_id = core.upsert_item(
        conn,
        source=SOURCE,
        id_type="mal_anime_id",
        external_id=str(anime_id),
        media_type="anime",
        title=anime["title"],
        title_alt=anime["title_en"],
        release_year=release_year,
    )

    studios = conn.execute(
        "SELECT studio_id, studio_name FROM stg_mal_anime_studios WHERE mal_anime_id = ?",
        (anime_id,),
    ).fetchall()
    creator_ids = [
        core.upsert_creator(
            conn,
            source=SOURCE,
            id_type="mal_studio_id",
            external_id=str(s["studio_id"]),
            name=s["studio_name"],
        )
        for s in studios
    ]
    core.set_item_creators(conn, item_id, SOURCE, "studio", creator_ids)

    genres = conn.execute(
        "SELECT genre_name FROM stg_mal_anime_genres WHERE mal_anime_id = ?", (anime_id,)
    ).fetchall()
    core.set_item_tags(
        conn, item_id, SOURCE, [core.tag_id(conn, g["genre_name"], "genre") for g in genres]
    )

    if anime["community_mean"] is not None:
        core.upsert_community_rating(
            conn,
            item_id=item_id,
            source=SOURCE,
            mean_score=anime["community_mean"],
            scale_min=SCORE_MIN,
            scale_max=SCORE_MAX,
            num_raters=anime["num_scoring_users"],
        )
    else:
        core.delete_community_rating(conn, item_id, SOURCE)
    if anime["main_picture_url"]:
        core.set_item_image(conn, item_id, SOURCE, "poster", anime["main_picture_url"])
    return item_id


def _load_core(conn: sqlite3.Connection, anime_id: int, before: sqlite3.Row | None = None) -> None:
    """Load one anime and my list entry for it from staging into core. `before` is the
    list entry as it was before this sync."""
    item_id = load_anime_core(conn, anime_id)
    anime = conn.execute(
        "SELECT num_episodes FROM stg_mal_anime WHERE mal_anime_id = ?", (anime_id,)
    ).fetchone()
    entry = conn.execute(
        "SELECT * FROM stg_mal_list_entries WHERE mal_anime_id = ?", (anime_id,)
    ).fetchone()

    if entry["score"] is not None:
        core.upsert_rating(
            conn,
            item_id=item_id,
            source=SOURCE,
            raw_score=entry["score"],
            scale_min=SCORE_MIN,
            scale_max=SCORE_MAX,
            source_updated_at=entry["mal_updated_at"],
        )
    else:
        core.delete_rating(conn, item_id, SOURCE)

    core.upsert_curation(
        conn,
        item_id=item_id,
        source=SOURCE,
        curation_type="list_status",
        value=entry["status"],
        progress=entry["num_episodes_watched"],
        progress_total=anime["num_episodes"],
        is_repeat=bool(entry["is_rewatching"]),
        repeat_count=entry["num_times_rewatched"],
        source_updated_at=entry["mal_updated_at"],
    )

    _load_events(conn, item_id, anime_id, entry)
    _load_episode_events(conn, item_id, anime_id, entry, before, anime["num_episodes"])


def _watch_cycle(entry: sqlite3.Row, before: sqlite3.Row) -> str:
    """Which watch new episodes belong to: 'w' for the first, 'r1', 'r2'... for rewatches.

    Finishing a rewatch turns is_rewatching off and counts it in num_times_rewatched in
    the same edit, so the episodes that finished it still belong to that rewatch, not to
    the first watch."""
    times_before = before["num_times_rewatched"] or 0
    times = entry["num_times_rewatched"] or 0
    if before["is_rewatching"]:
        return f"r{times_before + 1}"
    if entry["is_rewatching"]:
        return f"r{times + 1}"
    if times > times_before:
        return f"r{times}"
    return "w"


def _load_episode_events(
    conn: sqlite3.Connection,
    item_id: int,
    anime_id: int,
    entry: sqlite3.Row,
    before: sqlite3.Row | None,
    num_episodes: int | None = None,
) -> None:
    """One episode_watched event per episode my progress went up by since the last sync,
    never past the show's length (MAX_EPISODE_EVENTS when MAL doesn't know it).

    MAL keeps only the current count, not a history, so each new episode is dated at
    the entry's last edit (an upper bound: I may have watched it a little earlier). A
    first sync records nothing: there's no telling when the episodes already on the
    list were watched. Rewatches get their own keys, so watching again counts again.
    """
    after = entry["num_episodes_watched"] or 0
    if before is None or after <= (before["num_episodes_watched"] or 0):
        return
    watch = _watch_cycle(entry, before)
    occurred_at = entry["mal_updated_at"]
    last = min(after, min(num_episodes or MAX_EPISODE_EVENTS, MAX_EPISODE_EVENTS))
    for episode in range(before["num_episodes_watched"] + 1, last + 1):
        core.upsert_event(
            conn,
            item_id=item_id,
            source=SOURCE,
            event_type="episode_watched",
            occurred_at_utc=occurred_at,
            occurred_at_unix=utc_to_unix(occurred_at),
            time_precision="second",
            time_basis="observed_list_updated_at",
            capture_scope=CAPTURE_SCOPE,
            source_event_key=f"{anime_id}:ep:{watch}:{episode}",
        )


def _load_events(conn: sqlite3.Connection, item_id: int, anime_id: int, entry: sqlite3.Row) -> None:
    """watch_started / watch_finished events.

    A completed show with no finish date falls back to the entry's last edit time when
    it is first seen completed (labeled as a fallback, and kept through later edits).
    Start dates have no fallback.
    """
    started_key = f"{anime_id}:started"
    started = date_event_time(entry["start_date"])
    if started:
        core.upsert_event(
            conn,
            item_id=item_id,
            source=SOURCE,
            event_type="watch_started",
            occurred_at_utc=started[0],
            occurred_at_unix=None,
            time_precision=started[1],
            time_basis="user_entered",
            capture_scope=CAPTURE_SCOPE,
            source_event_key=started_key,
        )
    else:
        # No fallback for start dates: nothing in the data says when I started.
        core.delete_event(conn, SOURCE, started_key)

    finished_key = f"{anime_id}:finished"
    finished = date_event_time(entry["finish_date"])
    if finished:
        occurred_at, unix, precision, basis = finished[0], None, finished[1], "user_entered"
    elif entry["status"] == "completed":
        # Fallback: the entry's last edit when the show is first seen completed. Set
        # once and never moved: a later edit (changing my score, say) isn't watching it
        # again, so it must not make the show "recently finished".
        kept = conn.execute(
            "SELECT occurred_at_utc FROM core_behavior_events WHERE source = ? "
            "AND source_event_key = ? AND time_basis = 'fallback_list_updated_at'",
            (SOURCE, finished_key),
        ).fetchone()
        occurred_at = kept[0] if kept else entry["mal_updated_at"]
        unix = utc_to_unix(occurred_at)
        precision, basis = "second", "fallback_list_updated_at"
    else:
        core.delete_event(conn, SOURCE, finished_key)
        return
    core.upsert_event(
        conn,
        item_id=item_id,
        source=SOURCE,
        event_type="watch_finished",
        occurred_at_utc=occurred_at,
        occurred_at_unix=unix,
        time_precision=precision,
        time_basis=basis,
        capture_scope=CAPTURE_SCOPE,
        source_event_key=finished_key,
    )


def _apply_removals(conn: sqlite3.Connection, run_id: int, now: str) -> int:
    """Entries this complete run didn't see were removed from my list.

    Staging keeps the row (with removed_at set). Core drops my current-state
    signals for it: rating, curation, and watch and episode events.
    """
    gone = conn.execute(
        "SELECT mal_anime_id FROM stg_mal_list_entries "
        "WHERE removed_at IS NULL AND last_seen_run_id <> ?",
        (run_id,),
    ).fetchall()
    for row in gone:
        anime_id = row["mal_anime_id"]
        conn.execute(
            "UPDATE stg_mal_list_entries SET removed_at = ? WHERE mal_anime_id = ?",
            (now, anime_id),
        )
        item_id = core.find_item(conn, SOURCE, "mal_anime_id", str(anime_id))
        if item_id is not None:
            core.delete_rating(conn, item_id, SOURCE)
            core.delete_curation(conn, item_id, SOURCE)
            core.delete_event(conn, SOURCE, f"{anime_id}:started")
            core.delete_event(conn, SOURCE, f"{anime_id}:finished")
            core.delete_events_with_prefix(conn, SOURCE, f"{anime_id}:ep:")
    return len(gone)
