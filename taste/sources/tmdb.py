"""TMDB: my film and TV ratings, watchlist, and favorites, and details for each title.

Two credentials, both kept in the OS credential store:
- an API read access token, free from my TMDB account's API settings, for details;
- a user access token, which the app gets when I approve it on themoviedb.org
  (TMDB's v4 sign-in: ask for a request token, open the approval page, then swap
  the approved request token for an access token and my account id). It reads only.

A sync reads my rated films and shows, watchlist, and favorites whole (they're
small, like the MAL list), then fetches details for anything new or stale. TMDB
keeps when I rated something, not when I watched it, so everything built on these
dates says "rated", never "watched". There's no diary: no watch dates, no rewatches.

Checked against TMDB's documentation, not yet against a live account: the response
fields read here (results[].account_rating.value and .created_at, total_pages,
account_id) need confirming with a test call before release.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from taste import core, local_time, raw, sync_report
from taste.db import TIMESTAMP_FORMAT, transaction, utc_now, utc_to_unix
from taste.http_client import RETRYABLE_HTTP_STATUSES, ApiError, HttpClient
from taste.raw import store_page
from taste.sources.coerce import (
    RowGuard,
    as_float,
    lost_most,
    opt_float,
    opt_id,
    opt_int,
    opt_str,
    opt_utc,
    say_skipped,
)
from taste.sync_log import SyncRun

SOURCE = "tmdb"
API = "https://api.themoviedb.org"
APPROVE_URL = "https://www.themoviedb.org/auth/access?request_token={}"
IMAGE_BASE = "https://image.tmdb.org/t/p/w342"
TITLE_URL = {
    "movie": "https://www.themoviedb.org/movie/{}",
    "tv": "https://www.themoviedb.org/tv/{}",
}
RATING_MIN, RATING_MAX = 0.5, 10.0
COMMUNITY_MIN, COMMUNITY_MAX = 0.0, 10.0
CAPTURE_SCOPE = "self_reported"
MEDIA = {"movie": "film", "tv": "tv_show"}
ID_TYPES = {"movie": "tmdb_movie_id", "tv": "tmdb_tv_id"}
LISTS = {"watchlist": "watchlist", "favorites": "favorite"}
REFRESH_DAYS = 30
# My details were all fetched on the same day, so they all went stale on the same day and one
# sync asked for hundreds of them. A full sync refreshes at most this many stale titles, oldest
# first, so the refresh spreads over several syncs. New titles and ones never asked for
# keywords are always fetched and don't count against it.
REFRESH_BATCH = 60
MAX_PAGES = 200  # a safety stop; 20 results a page
MAX_KEYWORDS = 64
# The client's default spacing of 0.3 s between requests was the bottleneck of a TMDB
# sync, and TMDB's own limit is far above that, so I space them 0.05 s apart. A 429
# still backs off: Retry-After and the retry delays don't depend on this spacing.
MIN_INTERVAL = 0.05


@dataclass(frozen=True)
class TmdbSettings:
    read_token: str
    user_token: str | None = None
    account_id: str | None = None


@dataclass
class SyncResult:
    source: str
    status: str
    run_id: int
    rated: int
    inserted: int
    removed: int
    error: str | None = None


def check_response(status: int, data: Any) -> None:
    if status in RETRYABLE_HTTP_STATUSES:
        raise ApiError(f"TMDB HTTP {status}", retryable=True, status=status)
    if status >= 400:
        message = data.get("status_message") if isinstance(data, dict) else ""
        raise ApiError(f"TMDB HTTP {status}: {message}", retryable=False, status=status)
    if isinstance(data, dict) and data.get("success") is False:
        raise ApiError(f"TMDB: {data.get('status_message', 'refused')}", retryable=False)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def poster_url(path: Any) -> str | None:
    return f"{IMAGE_BASE}{path}" if isinstance(path, str) and path.startswith("/") else None


# ---------------------------------------------------------------------------
# Connecting my account
# ---------------------------------------------------------------------------


def check_token(client: HttpClient, read_token: str) -> None:
    """One cheap call that fails on a bad read token."""
    client.get_json(f"{API}/3/authentication", headers=bearer(read_token), checker=check_response)


def approve_url(token: str) -> str:
    """The page where I approve a request token. The token is TMDB's own text, so it's
    encoded: whatever it holds stays one query value on TMDB's site (2.5)."""
    return APPROVE_URL.format(urllib.parse.quote(str(token), safe=""))


def request_token(client: HttpClient, read_token: str) -> str:
    """Step one: a request token to approve. Returns it; open APPROVE_URL with it."""
    response = client.request_json(
        "POST", f"{API}/4/auth/request_token", body={}, headers=bearer(read_token),
        checker=check_response,
    )  # fmt: skip
    token = response.data.get("request_token") if isinstance(response.data, dict) else None
    if not token or not isinstance(token, str):
        raise ApiError("TMDB sent no request token", retryable=False)
    return token


def access_token(client: HttpClient, read_token: str, approved: str) -> tuple[str, str]:
    """Step two, after approving on themoviedb.org: (user access token, account id)."""
    # The approved request token works once: a retry after a lost answer would only
    # get a confusing refusal, so this asks once (as Hardcover's exchange does).
    response = client.request_json(
        "POST",
        f"{API}/4/auth/access_token",
        body={"request_token": approved},
        headers=bearer(read_token),
        checker=check_response,
        max_retries=0,
    )
    data = response.data if isinstance(response.data, dict) else {}
    token, account = data.get("access_token"), data.get("account_id")
    if not token or not account:
        raise ApiError(
            "TMDB didn't return an access token. Was the request approved?", retryable=False
        )
    return token, str(account)


def revoke(client: HttpClient, read_token: str, user_token: str) -> None:
    """Disconnect: ask TMDB to forget the access token (best effort)."""
    client.request_json(
        "DELETE",
        f"{API}/4/auth/access_token",
        body={"access_token": user_token},
        headers=bearer(read_token),
        checker=check_response,
    )


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def _pages(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    run: SyncRun,
    path: str,
    out: Callable[[str], None],
    skipped: list[str] | None = None,
) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """Every page of one account list, each stored raw: ([(raw page id, result)], the
    list's total_pages, the most any page said: one that says fewer partway ends the read
    early, and the caller must know the list has more). Pages past MAX_PAGES aren't read. A
    result whose id isn't a number is left out and noted in `skipped`."""
    found: list[tuple[int, dict[str, Any]]] = []
    page, total, most = 1, 1, 0
    account = urllib.parse.quote(str(cfg.account_id), safe="")
    while page <= min(total, MAX_PAGES):
        params = {"page": page}
        response = client.get_json(
            f"{API}/4/account/{account}/{path}",
            params=params,
            headers=bearer(cfg.user_token),
            checker=check_response,
        )
        data = response.data if isinstance(response.data, dict) else {}
        results, total = data.get("results"), data.get("total_pages")
        # A page without these can't say what is on the list, so it can't be used to
        # decide what was removed from it.
        if not isinstance(results, list) or type(total) is not int or total < 0:
            raise ApiError(f"TMDB sent an incomplete page of {path}", retryable=False)
        most = max(most, total)
        with transaction(conn):
            raw_id = store_page(
                conn,
                sync_run_id=run.run_id,
                source=SOURCE,
                endpoint=f"/4/account/{{id}}/{path}",
                params=params,
                page_number=page,
                http_status=response.status,
                payload=response.data,
            )
            run.pages_fetched += 1
            run.save()
        for result in results:
            if not isinstance(result, dict) or opt_id(result.get("id")) is None:
                if skipped is not None:
                    skipped.append("id")
                continue
            found.append((raw_id, result))
        out(f"TMDB: {path.replace('/', ' ')}, page {page} of {max(total, 1)}")
        page += 1
    return found, most


def _listed(conn: sqlite3.Connection, path: str) -> set[Any]:
    """What staging has on one account list now ("movie/rated", "tv/watchlist")."""
    kind, name = path.split("/")
    if name == "rated":
        rows = conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE media_type = ? "
            "AND removed_at IS NULL",
            (kind,),
        )
    else:
        rows = conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_lists WHERE media_type = ? "
            "AND list_name = ? AND removed_at IS NULL",
            (kind, name),
        )
    return {r[0] for r in rows}


def _read_list(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    run: SyncRun,
    path: str,
    out: Callable[[str], None],
) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
    """One account list, and whether the read saw all of it, so its removals can apply.

    TMDB pages by offset, like MAL (see mal._confirm_missing): a removal between two page
    requests shifts the list and can leave an entry on neither page. When a read of
    several pages misses entries that were on the list, or any read misses most of them,
    the list is read again, and the missing entries it does find are kept. A list with an
    entry that couldn't be read isn't whole either: that entry is still on it."""
    skipped: list[str] = []
    found, total = _pages(conn, client, cfg, run, path, out, skipped)
    if total <= MAX_PAGES:
        listed = _listed(conn, path)
        missing = listed - {item["id"] for _, item in found}
        if missing and (total > 1 or lost_most(missing, listed)):
            out(f"TMDB: {len(missing)} entries weren't in that read; reading it again")
            again, total = _pages(conn, client, cfg, run, path, out, skipped)
            found += [(raw_id, item) for raw_id, item in again if item["id"] in missing]
    say_skipped("TMDB", f"entries of {path.replace('/', ' ')}", skipped, out)
    return found, total <= MAX_PAGES and not skipped


def sync(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
    quick: bool = False,
) -> SyncResult:
    """Ratings and lists, then details: all that are due, or only new titles when `quick`."""
    client.min_interval = min(client.min_interval, MIN_INTERVAL)
    run = SyncRun(conn, SOURCE, "full")
    stamp = utc_now()
    try:
        reads = {
            path: _read_list(conn, client, cfg, run, path, out)
            for path in [f"{kind}/rated" for kind in MEDIA]
            + [f"{kind}/{name}" for kind in MEDIA for name in LISTS]
        }
        complete = {path for path, (_, whole) in reads.items() if whole}
        rated = {kind: reads[f"{kind}/rated"][0] for kind in MEDIA}
        lists = {(kind, name): reads[f"{kind}/{name}"][0] for kind in MEDIA for name in LISTS}
        with transaction(conn):
            # A rating or entry that can't be read is skipped, and its list then loses
            # nothing this time: the skipped one is still on it.
            loaded: list[tuple[str, int]] = []
            for kind, rows in rated.items():
                guard = RowGuard(conn)
                for raw_id, item in rows:
                    with guard.row():
                        new = _upsert_rating(conn, kind, item, run.run_id, raw_id, stamp)
                        run.rows_fetched += 1
                        run.rows_inserted += new
                        loaded.append((kind, item["id"]))
                guard.report("TMDB", f"{kind} ratings", out)
                if guard.skipped:
                    complete.discard(f"{kind}/rated")
            for (kind, name), rows in lists.items():
                guard = RowGuard(conn)
                for _, item in rows:
                    with guard.row():
                        _upsert_list(conn, kind, name, item, run.run_id)
                        loaded.append((kind, item["id"]))
                guard.report("TMDB", f"entries of {kind} {name}", out)
                if guard.skipped:
                    complete.discard(f"{kind}/{name}")
            removed = _apply_removals(conn, run.run_id, stamp, complete)
            for kind, tmdb_id in loaded:
                _load_core(conn, kind, tmdb_id)
            local_time.refresh(conn)
            run.save()
        ids = _detail_ids(conn, now or datetime.now(timezone.utc), new_only=True) if quick else None
        fetch_details(conn, client, cfg, run, out, now=now, ids=ids)
        run.finish("success")
        out(f"TMDB: {run.rows_fetched} ratings, {run.rows_inserted} new, {removed} removed")
        return SyncResult(
            SOURCE, "success", run.run_id, run.rows_fetched, run.rows_inserted, removed
        )
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "TMDB",
                "sync",
                exc,
                "the rest of this TMDB sync. What was saved before it stopped is kept, "
                "and the next sync tries again",
            )
        )
        return SyncResult(SOURCE, "failed", run.run_id, run.rows_fetched, 0, 0, str(exc))
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise


def _title(item: dict[str, Any]) -> str:
    return opt_str(item.get("title")) or opt_str(item.get("name")) or f"TMDB #{item.get('id')}"


def _upsert_rating(
    conn: sqlite3.Connection, kind: str, item: dict, run_id: int, raw_id: int, now: str
) -> int:
    """Returns 1 for a rating seen for the first time."""
    account = item.get("account_rating")
    account = account if isinstance(account, dict) else {}
    value = account.get("value", item.get("rating"))
    if value is None:
        return 0
    rating = as_float(value, "rating")
    created = account.get("created_at")
    # A date that can't be read still keeps the rating (skipping it held back every
    # removal from the list): with the date it had before, or none.
    rated_at = opt_utc(created) if created else None
    existing = conn.execute(
        "SELECT rated_at, first_seen_at FROM stg_tmdb_account_ratings WHERE media_type = ? "
        "AND tmdb_id = ? AND season = 0 AND episode = 0 AND removed_at IS NULL",
        (kind, item["id"]),
    ).fetchone()
    if rated_at is None and existing:
        rated_at = existing[0]
    elif existing and rated_at is not None:
        # Changing a rating isn't watching the title again: it keeps the day it was first
        # rated, so a new score never moves it into this month. The day the app first saw
        # the rating bounds it too (a rating changed before this rule moved its date).
        rated_at = min(d for d in (rated_at, existing[0], existing[1]) if d)
    conn.execute(
        "INSERT INTO stg_tmdb_account_ratings (media_type, tmdb_id, season, episode, title, "
        "rating, rated_at, first_seen_at, last_seen_run_id, last_raw_page_id) "
        "VALUES (?, ?, 0, 0, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (media_type, tmdb_id, season, episode) DO UPDATE SET "
        "title = excluded.title, rating = excluded.rating, rated_at = excluded.rated_at, "
        "last_seen_run_id = excluded.last_seen_run_id, "
        "last_raw_page_id = excluded.last_raw_page_id, "
        # Rated again after it was removed: a new rating, so its first day is this one.
        "first_seen_at = CASE WHEN stg_tmdb_account_ratings.removed_at IS NULL "
        "THEN stg_tmdb_account_ratings.first_seen_at ELSE excluded.first_seen_at END, "
        "removed_at = NULL",
        (kind, item["id"], _title(item), rating, rated_at, now, run_id, raw_id),
    )
    # Until details arrive, what the list said about the title is enough for core.
    _seed_details(conn, kind, item, raw_id)
    return 0 if existing else 1


def _upsert_list(conn: sqlite3.Connection, kind: str, name: str, item: dict, run_id: int) -> None:
    conn.execute(
        "INSERT INTO stg_tmdb_account_lists (media_type, tmdb_id, list_name, title, "
        "last_seen_run_id) VALUES (?, ?, ?, ?, ?) ON CONFLICT (media_type, tmdb_id, list_name) "
        "DO UPDATE SET title = excluded.title, last_seen_run_id = excluded.last_seen_run_id, "
        "removed_at = NULL",
        (kind, item["id"], name, _title(item), run_id),
    )
    _seed_details(conn, kind, item, None)


def _seed_details(conn: sqlite3.Connection, kind: str, item: dict, raw_id: int | None) -> None:
    """A details row from a list entry, kept only until real details are fetched."""
    if kind == "movie":
        conn.execute(
            "INSERT INTO stg_tmdb_movies (tmdb_id, title, original_title, release_date, "
            "vote_average, vote_count, poster_path, original_language, raw_page_id, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '') ON CONFLICT (tmdb_id) DO NOTHING",
            (
                item["id"],
                _title(item),
                opt_str(item.get("original_title")),
                opt_str(item.get("release_date")) or None,
                opt_float(item.get("vote_average")),
                opt_int(item.get("vote_count")),
                opt_str(item.get("poster_path")),
                opt_str(item.get("original_language")),
                raw_id,
            ),
        )
    else:
        conn.execute(
            "INSERT INTO stg_tmdb_tv (tmdb_id, name, original_name, first_air_date, "
            "vote_average, vote_count, poster_path, original_language, origin_country_json, "
            "raw_page_id, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '') ON CONFLICT (tmdb_id) DO NOTHING",
            (
                item["id"],
                _title(item),
                opt_str(item.get("original_name")),
                opt_str(item.get("first_air_date")) or None,
                opt_float(item.get("vote_average")),
                opt_int(item.get("vote_count")),
                opt_str(item.get("poster_path")),
                *_origin(item),
                raw_id,
            ),
        )


def _apply_removals(conn: sqlite3.Connection, run_id: int, now: str, complete: set[str]) -> int:
    """Ratings and list entries this run didn't see were removed on TMDB. Only lists in
    `complete` ("movie/rated", "tv/watchlist") were read whole, so only they lose entries."""
    removed = 0
    for kind in MEDIA:
        if f"{kind}/rated" not in complete:
            continue
        gone = conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_ratings "
            "WHERE media_type = ? AND removed_at IS NULL AND last_seen_run_id <> ?",
            (kind, run_id),
        ).fetchall()
        conn.execute(
            "UPDATE stg_tmdb_account_ratings SET removed_at = ? "
            "WHERE media_type = ? AND removed_at IS NULL AND last_seen_run_id <> ?",
            (now, kind, run_id),
        )
        for (tmdb_id,) in gone:
            item_id = core.find_item(conn, SOURCE, ID_TYPES[kind], str(tmdb_id))
            if item_id is not None:
                core.delete_rating(conn, item_id, SOURCE)
                core.delete_event(conn, SOURCE, f"{kind}:{tmdb_id}:rated")
        removed += len(gone)
    for kind in MEDIA:
        for name in LISTS:
            if f"{kind}/{name}" not in complete:
                continue
            lists_gone = conn.execute(
                "SELECT tmdb_id FROM stg_tmdb_account_lists WHERE media_type = ? "
                "AND list_name = ? AND removed_at IS NULL AND last_seen_run_id <> ?",
                (kind, name, run_id),
            ).fetchall()
            conn.execute(
                "UPDATE stg_tmdb_account_lists SET removed_at = ? WHERE media_type = ? "
                "AND list_name = ? AND removed_at IS NULL AND last_seen_run_id <> ?",
                (now, kind, name, run_id),
            )
            for (tmdb_id,) in lists_gone:
                item_id = core.find_item(conn, SOURCE, ID_TYPES[kind], str(tmdb_id))
                if item_id is not None:
                    conn.execute(
                        "DELETE FROM core_curation WHERE item_id = ? AND source = ? "
                        "AND curation_type = ?",
                        (item_id, SOURCE, LISTS[name]),
                    )
    return removed


# ---------------------------------------------------------------------------
# Details
# ---------------------------------------------------------------------------


def _detail_ids(
    conn: sqlite3.Connection,
    now: datetime,
    account_only: bool = True,
    new_only: bool = False,
    batch: bool = False,
) -> list[tuple[str, int]]:
    """Titles with missing keywords, missing details, or details older than REFRESH_DAYS.

    `account_only`: just what's on my account (rated, watchlist, favorites). Suggestion
    candidates are known from lists too, and a sync must not fetch them all; the
    recommendations refresh fetches the strongest ones. `new_only` (a quick sync): only
    titles whose details were never fetched. `batch` (a full sync): of the titles that are only
    stale, the REFRESH_BATCH oldest; never-fetched and keywordless ones are all included.
    """
    due = "fetched_at = ?" if new_only else "(fetched_at < ? OR keywords_json IS NULL)"
    cutoff = (now - timedelta(days=REFRESH_DAYS)).strftime(TIMESTAMP_FORMAT)
    mine = (
        " AND tmdb_id IN (SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE media_type = ? "
        "AND removed_at IS NULL UNION SELECT tmdb_id FROM stg_tmdb_account_lists "
        "WHERE media_type = ? AND removed_at IS NULL)"
        if account_only
        else ""
    )
    found = []
    stale: list[tuple[str, str, int]] = []  # (fetched_at, kind, tmdb_id)
    for kind, table in (("movie", "stg_tmdb_movies"), ("tv", "stg_tmdb_tv")):
        first = "" if new_only else cutoff  # list-seeded rows have fetched_at ''
        params = (first, kind, kind) if account_only else (first,)
        # A title that answered 404 lately is gone from TMDB: not asked again for a while.
        gone = (
            " AND tmdb_id NOT IN (SELECT tmdb_id FROM stg_tmdb_fetches WHERE method = ? "
            "AND fetched_at >= ?)"
        )
        for r in conn.execute(
            f"SELECT tmdb_id, fetched_at, keywords_json IS NULL FROM {table} "
            f"WHERE {due}{mine}{gone} ORDER BY tmdb_id",
            (*params, f"gone_{kind}", cutoff),
        ):
            if type(r[0]) is not int:
                continue  # never put in a URL: stored before ids were checked
            if batch and r[1] != "" and not r[2]:
                stale.append((r[1], kind, r[0]))
            else:
                found.append((kind, r[0]))
    stale.sort(key=lambda t: (t[0], t[2]))
    return found + [(kind, tmdb_id) for _, kind, tmdb_id in stale[:REFRESH_BATCH]]


def fetch_details(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    run: SyncRun,
    out: Callable[[str], None],
    *,
    now: datetime | None = None,
    ids: list[tuple[str, int]] | None = None,
) -> int:
    now = now or datetime.now(timezone.utc)
    todo = ids if ids is not None else _detail_ids(conn, now, batch=True)
    skipped: list[str] = []
    for i, (kind, tmdb_id) in enumerate(todo, 1):
        if opt_id(tmdb_id) is None or kind not in MEDIA:
            skipped.append("id")
            continue
        params = {"append_to_response": "credits,keywords" if kind == "movie" else "keywords"}
        try:
            response = client.get_json(
                f"{API}/3/{kind}/{tmdb_id}", params=params, headers=bearer(cfg.read_token),
                checker=check_response,
            )  # fmt: skip
        except ApiError as exc:
            if exc.status == 404:
                # Removed from TMDB; the list's own fields stay. Noted so it isn't asked for
                # on every sync (fetched_at stays as it was, so it never counts as detailed).
                conn.execute(
                    "INSERT INTO stg_tmdb_fetches (tmdb_id, method, fetched_at) VALUES (?, ?, ?) "
                    "ON CONFLICT (tmdb_id, method) DO UPDATE SET fetched_at = excluded.fetched_at",
                    (tmdb_id, f"gone_{kind}", now.strftime(TIMESTAMP_FORMAT)),
                )
                continue
            raise
        data = response.data
        if not isinstance(data, dict) or opt_id(data.get("id")) != tmdb_id:
            skipped.append("id")  # an answer about some other title, or none
            continue
        with transaction(conn):
            raw_id = store_page(
                conn,
                sync_run_id=run.run_id,
                source=SOURCE,
                endpoint=f"/3/{kind}/{{id}}",
                params={"id": tmdb_id, **params},
                page_number=None,
                http_status=response.status,
                payload=response.data,
            )
            save_details(conn, kind, response.data, raw_id, now.strftime(TIMESTAMP_FORMAT))
            # Back on TMDB after a 404: suggestions may name it again.
            conn.execute(
                "DELETE FROM stg_tmdb_fetches WHERE tmdb_id = ? AND method = ?",
                (tmdb_id, f"gone_{kind}"),
            )
            _load_core(conn, kind, tmdb_id)
            run.pages_fetched += 1
            run.save()
        if i % 10 == 0 or i == len(todo):
            out(f"TMDB: details, {i} of {len(todo)}")
    say_skipped("TMDB", "details", skipped, out)
    return len(todo)


def _keyword_names(data: dict[str, Any], kind: str) -> list[str] | None:
    """Bound untrusted keyword names; None when the answer has no keyword data at all.

    TMDB's published response examples use keywords.keywords for films and
    keywords.results for TV. Appending keeps that subrequest's response shape.
    """
    block = data.get("keywords")
    if not isinstance(block, dict):
        return None
    values = block.get("keywords" if kind == "movie" else "results")
    if not isinstance(values, list):
        return None
    names, seen = [], set()
    for entry in values:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            continue
        name = name.strip()
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        names.append(name)
        if len(names) == MAX_KEYWORDS:
            break
    return names


def save_details(
    conn: sqlite3.Connection, kind: str, data: dict[str, Any], raw_id: int | None, fetched_at: str
) -> None:
    genres = json.dumps(
        [name for g in _dicts(data.get("genres")) if (name := opt_str(g.get("name")))],
        ensure_ascii=False,
    )  # a genre with no name is left out, not stored as null
    names = _keyword_names(data, kind)
    # Every details request appends keywords. An answer without them is recorded as none
    # ("[]"), keeping keywords already stored: left NULL, the title was fetched again on
    # every sync. NULL now only means never asked (rows from before keywords were read).
    missing = names is None
    keywords = "[]" if missing else json.dumps(names, ensure_ascii=False)
    if kind == "movie":
        credits = data.get("credits")
        crew = _dicts(credits.get("crew")) if isinstance(credits, dict) else []
        directors = [
            {"id": opt_id(c.get("id")), "name": c.get("name")}
            for c in crew
            if c.get("job") == "Director" and opt_str(c.get("name"))
        ]
        conn.execute(
            "INSERT INTO stg_tmdb_movies (tmdb_id, title, original_title, release_date, runtime, "
            "vote_average, vote_count, poster_path, original_language, imdb_id, genres_json, "
            "directors_json, raw_page_id, fetched_at, overview, popularity, keywords_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (tmdb_id) DO UPDATE SET title = excluded.title, "
            "original_title = excluded.original_title, release_date = excluded.release_date, "
            "runtime = excluded.runtime, vote_average = excluded.vote_average, "
            "vote_count = excluded.vote_count, poster_path = excluded.poster_path, "
            "original_language = excluded.original_language, imdb_id = excluded.imdb_id, "
            "genres_json = excluded.genres_json, directors_json = excluded.directors_json, "
            "raw_page_id = excluded.raw_page_id, fetched_at = excluded.fetched_at, "
            "overview = excluded.overview, popularity = excluded.popularity, "
            "keywords_json = CASE WHEN ? = 1 THEN COALESCE(stg_tmdb_movies.keywords_json, '[]') "
            "ELSE excluded.keywords_json END",
            (
                data["id"],
                _title(data),
                opt_str(data.get("original_title")),
                opt_str(data.get("release_date")) or None,
                opt_int(data.get("runtime")) or None,
                opt_float(data.get("vote_average")),
                opt_int(data.get("vote_count")),
                opt_str(data.get("poster_path")),
                opt_str(data.get("original_language")),
                opt_str(data.get("imdb_id")) or None,
                genres,
                json.dumps(directors, ensure_ascii=False),
                raw_id,
                fetched_at,
                (opt_str(data.get("overview")) or "").strip() or None,
                opt_float(data.get("popularity")),
                keywords,
                int(missing),
            ),
        )
        return
    run_time = data.get("episode_run_time")
    run_time = run_time if isinstance(run_time, list) else []
    creators = [
        {"id": opt_id(c.get("id")), "name": opt_str(c.get("name"))}
        for c in _dicts(data.get("created_by"))
    ]
    conn.execute(
        "INSERT INTO stg_tmdb_tv (tmdb_id, name, original_name, first_air_date, last_air_date, "
        "status, seasons, episodes, episode_run_time, vote_average, vote_count, poster_path, "
        "networks_json, genres_json, creators_json, raw_page_id, fetched_at, overview, "
        "original_language, origin_country_json, keywords_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (tmdb_id) DO UPDATE SET name = excluded.name, "
        "original_name = excluded.original_name, first_air_date = excluded.first_air_date, "
        "last_air_date = excluded.last_air_date, status = excluded.status, "
        "seasons = excluded.seasons, episodes = excluded.episodes, "
        "episode_run_time = excluded.episode_run_time, vote_average = excluded.vote_average, "
        "vote_count = excluded.vote_count, poster_path = excluded.poster_path, "
        "networks_json = excluded.networks_json, genres_json = excluded.genres_json, "
        "creators_json = excluded.creators_json, overview = excluded.overview, "
        "original_language = excluded.original_language, "
        "origin_country_json = excluded.origin_country_json, "
        "raw_page_id = excluded.raw_page_id, "
        "fetched_at = excluded.fetched_at, "
        "keywords_json = CASE WHEN ? = 1 THEN COALESCE(stg_tmdb_tv.keywords_json, '[]') "
        "ELSE excluded.keywords_json END",
        (
            data["id"],
            _title(data),
            opt_str(data.get("original_name")),
            opt_str(data.get("first_air_date")) or None,
            opt_str(data.get("last_air_date")) or None,
            opt_str(data.get("status")),
            opt_int(data.get("number_of_seasons")),
            opt_int(data.get("number_of_episodes")),
            opt_int(run_time[0]) if run_time else None,
            opt_float(data.get("vote_average")),
            opt_int(data.get("vote_count")),
            opt_str(data.get("poster_path")),
            json.dumps(
                [opt_str(n.get("name")) for n in _dicts(data.get("networks"))], ensure_ascii=False
            ),
            genres,
            json.dumps(creators, ensure_ascii=False),
            raw_id,
            fetched_at,
            (opt_str(data.get("overview")) or "").strip() or None,
            *_origin(data),
            keywords,
            int(missing),
        ),
    )


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------


def _dicts(value: Any) -> list[dict[str, Any]]:
    """The objects in a list TMDB sent; anything else in it (or no list) is left out."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _origin(data: dict[str, Any]) -> tuple[str, str]:
    """A show's original language and countries of origin, '' and '[]' when TMDB has
    none (so a stored row reads as checked, not as unknown)."""
    listed = data.get("origin_country")
    countries = [c for c in listed if isinstance(c, str)] if isinstance(listed, list) else []
    return opt_str(data.get("original_language")) or "", json.dumps(countries)


def backfill_origins(conn: sqlite3.Connection) -> int:
    """Language and origin for shows fetched before they were kept, read back from the
    stored details response (no network). Returns how many were filled."""
    rows = conn.execute(
        "SELECT t.tmdb_id, p.payload, p.payload_encoding FROM stg_tmdb_tv t "
        "JOIN raw_api_pages p ON p.raw_page_id = t.raw_page_id "
        "WHERE t.original_language IS NULL AND t.fetched_at <> ''"
    ).fetchall()
    for tmdb_id, payload, encoding in rows:
        try:
            data = raw.read_page(payload, encoding)
        except ValueError:
            continue
        conn.execute(
            "UPDATE stg_tmdb_tv SET original_language = ?, origin_country_json = ? "
            "WHERE tmdb_id = ?",
            (*_origin(data), tmdb_id),
        )
    return len(rows)


def backfill_overviews(conn: sqlite3.Connection) -> int:
    """Overviews for TV and films, plus film popularity, read back from
    the stored response (no network). Returns how many were filled."""
    rows = conn.execute(
        "SELECT m.tmdb_id, p.payload, p.payload_encoding FROM stg_tmdb_movies m "
        "JOIN raw_api_pages p ON p.raw_page_id = m.raw_page_id "
        "WHERE m.overview IS NULL AND m.popularity IS NULL AND m.fetched_at <> ''"
    ).fetchall()
    filled = 0
    for tmdb_id, payload, encoding in rows:
        try:
            data = raw.read_page(payload, encoding)
        except ValueError:
            continue
        overview = (data.get("overview") or "").strip() or None
        if overview is None and data.get("popularity") is None:
            # TMDB has neither: '' marks it as looked at, or every refresh read it again.
            conn.execute("UPDATE stg_tmdb_movies SET overview = '' WHERE tmdb_id = ?", (tmdb_id,))
            continue
        conn.execute(
            "UPDATE stg_tmdb_movies SET overview = ?, popularity = ? WHERE tmdb_id = ?",
            (overview, data.get("popularity"), tmdb_id),
        )
        filled += 1
    rows = conn.execute(
        "SELECT t.tmdb_id, p.payload, p.payload_encoding FROM stg_tmdb_tv t "
        "JOIN raw_api_pages p ON p.raw_page_id = t.raw_page_id "
        "WHERE t.overview IS NULL AND t.fetched_at <> ''"
    ).fetchall()
    for tmdb_id, payload, encoding in rows:
        try:
            data = raw.read_page(payload, encoding)
        except ValueError:
            continue
        overview = (data.get("overview") or "").strip()
        # '' when TMDB has none marks the show as looked at, or every refresh read it again.
        conn.execute("UPDATE stg_tmdb_tv SET overview = ? WHERE tmdb_id = ?", (overview, tmdb_id))
        filled += bool(overview)
    return filled


def load_title_core(conn: sqlite3.Connection, kind: str, tmdb_id: int) -> int | None:
    """A film or show's own facts (not my opinion of it). Returns its item_id."""
    if kind == "movie":
        row = conn.execute("SELECT * FROM stg_tmdb_movies WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
        if row is None:
            return None
        title, date_text, people, role = (
            row["title"],
            row["release_date"],
            row["directors_json"],
            "director",
        )
    else:
        row = conn.execute("SELECT * FROM stg_tmdb_tv WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
        if row is None:
            return None
        title, date_text, people, role = (
            row["name"],
            row["first_air_date"],
            row["creators_json"],
            "creator",
        )
    original = row["original_title"] if kind == "movie" else row["original_name"]
    item_id = core.upsert_item(
        conn,
        source=SOURCE,
        id_type=ID_TYPES[kind],
        external_id=str(tmdb_id),
        media_type=MEDIA[kind],
        title=title,
        title_alt=original if original and original != title else None,
        release_year=int(date_text[:4]) if date_text and date_text[:4].isdigit() else None,
    )
    if kind == "movie" and row["imdb_id"]:
        core.add_item_external_id(conn, item_id, SOURCE, "imdb_id", row["imdb_id"])
    creator_ids = [
        core.upsert_creator(
            conn, source=SOURCE, id_type="tmdb_person_id", external_id=str(p["id"]), name=p["name"]
        )
        for p in json.loads(people or "[]")
        if p.get("id") and p.get("name")
    ]
    core.set_item_creators(conn, item_id, SOURCE, role, creator_ids)
    genres = json.loads(row["genres_json"] or "[]")
    keywords = json.loads(row["keywords_json"] or "[]")
    core.set_item_tags(
        conn,
        item_id,
        SOURCE,
        [core.tag_id(conn, g, "genre") for g in genres if g]
        + [core.tag_id(conn, name, "keyword") for name in keywords],
    )
    if row["vote_average"] and row["vote_count"]:
        core.upsert_community_rating(
            conn,
            item_id=item_id,
            source=SOURCE,
            mean_score=row["vote_average"],
            scale_min=COMMUNITY_MIN,
            scale_max=COMMUNITY_MAX,
            num_raters=row["vote_count"],
        )
    poster = poster_url(row["poster_path"])
    if poster:
        core.set_item_image(conn, item_id, SOURCE, "poster", poster)
    return item_id


def _load_core(conn: sqlite3.Connection, kind: str, tmdb_id: int) -> None:
    item_id = load_title_core(conn, kind, tmdb_id)
    if item_id is None:
        return
    rating = conn.execute(
        "SELECT rating, rated_at FROM stg_tmdb_account_ratings WHERE media_type = ? "
        "AND tmdb_id = ? AND season = 0 AND episode = 0 AND removed_at IS NULL",
        (kind, tmdb_id),
    ).fetchone()
    key = f"{kind}:{tmdb_id}:rated"
    if rating:
        core.upsert_rating(
            conn,
            item_id=item_id,
            source=SOURCE,
            raw_score=rating[0],
            scale_min=RATING_MIN,
            scale_max=RATING_MAX,
            source_updated_at=rating[1],
        )
        if rating[1]:
            core.upsert_event(
                conn,
                item_id=item_id,
                source=SOURCE,
                event_type="rated",
                occurred_at_utc=rating[1],
                occurred_at_unix=utc_to_unix(rating[1]),
                time_precision="second",
                time_basis="rating_created_at",
                capture_scope=CAPTURE_SCOPE,
                source_event_key=key,
            )
    else:
        core.delete_rating(conn, item_id, SOURCE)
        core.delete_event(conn, SOURCE, key)
    for name, curation in LISTS.items():
        on = conn.execute(
            "SELECT 1 FROM stg_tmdb_account_lists WHERE media_type = ? AND tmdb_id = ? "
            "AND list_name = ? AND removed_at IS NULL",
            (kind, tmdb_id, name),
        ).fetchone()
        if on:
            core.upsert_curation(
                conn, item_id=item_id, source=SOURCE, curation_type=curation, value="1"
            )


# ---------------------------------------------------------------------------
# Film and TV suggestion candidates
# ---------------------------------------------------------------------------

CANDIDATE_DETAILS = 120  # details for this many of the strongest candidates


def my_rating_mean(conn: sqlite3.Connection, kind: str = "movie") -> float | None:
    return conn.execute(
        "SELECT AVG(rating) FROM stg_tmdb_account_ratings WHERE media_type = ? "
        "AND removed_at IS NULL",
        (kind,),
    ).fetchone()[0]


def recommendation_seeds(conn: sqlite3.Connection, kind: str = "movie") -> list[int]:
    """Films or shows rated above my own average for that medium, best first."""
    mean = my_rating_mean(conn, kind)
    if mean is None:
        return []
    return [
        r[0]
        for r in conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE media_type = ? "
            "AND removed_at IS NULL AND rating > ? ORDER BY rating DESC, tmdb_id",
            (kind, mean),
        )
        if type(r[0]) is int  # never put in a URL: stored before ids were checked
    ]


def candidate_support(conn: sqlite3.Connection, kind: str = "movie") -> dict[int, float]:
    """Unrated titles, by how strongly liked titles of that medium point at them. Each
    liked title adds (my rating - my average), a little less the further down its list."""
    mean = my_rating_mean(conn, kind)
    if mean is None:
        return {}
    rated = {
        r[0]
        for r in conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE media_type = ? "
            "AND removed_at IS NULL",
            (kind,),
        )
    }
    table = "stg_tmdb_movie_recommendations" if kind == "movie" else "stg_tmdb_tv_recommendations"
    support: dict[int, float] = {}
    for rec_id, position, rating in conn.execute(
        f"SELECT r.recommended_id, r.position, a.rating FROM {table} r "
        "JOIN stg_tmdb_account_ratings a ON a.tmdb_id = r.tmdb_id AND a.media_type = ? "
        "WHERE a.removed_at IS NULL AND a.rating > ?",
        (kind, mean),
    ):
        if type(rec_id) is int and rec_id not in rated:
            support[rec_id] = support.get(rec_id, 0.0) + (rating - mean) / (1 + position / 10)
    return support


def enrich_recommendations(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
) -> int:
    """Cache film and TV recommendation lists and fetch the strongest 120 of each."""
    client.min_interval = min(client.min_interval, MIN_INTERVAL)
    with transaction(conn):
        backfill_overviews(conn)
    return sum(
        _enrich_recommendations(conn, client, cfg, out, now=now, kind=kind)
        for kind in ("movie", "tv")
    )


RECOMMENDATION_TABLES = {
    "movie": "stg_tmdb_movie_recommendations",
    "tv": "stg_tmdb_tv_recommendations",
}
RECOMMENDATION_METHODS = {"movie": "recommendations", "tv": "tv_recommendations"}


def _fetch_recommendations(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    run: SyncRun,
    kind: str,
    tmdb_id: int,
    now: datetime,
) -> None:
    """TMDB's recommendations for one title (its first page), saved in one transaction."""
    table = RECOMMENDATION_TABLES[kind]
    params = {"page": 1}
    response = client.get_json(
        f"{API}/3/{kind}/{tmdb_id}/recommendations",
        params=params,
        headers=bearer(cfg.read_token),
        checker=check_response,
    )
    results = response.data.get("results") if isinstance(response.data, dict) else None
    if not isinstance(results, list):
        # Read as an empty list, this would drop the saved one and not ask again for a month.
        raise ApiError("TMDB sent recommendations without a list", retryable=False)
    with transaction(conn):
        raw_id = store_page(
            conn,
            sync_run_id=run.run_id,
            source=SOURCE,
            endpoint=f"/3/{kind}/{{id}}/recommendations",
            params={"id": tmdb_id, **params},
            page_number=1,
            http_status=response.status,
            payload=response.data,
        )
        conn.execute(f"DELETE FROM {table} WHERE tmdb_id = ?", (tmdb_id,))
        for position, item in enumerate(results):
            if not isinstance(item, dict) or opt_id(item.get("id")) is None:
                continue
            columns = "tmdb_id, recommended_id, recommended_title, position"
            values = (tmdb_id, item["id"], _title(item), position)
            if kind == "tv":
                columns += ", raw_page_id"
                values += (raw_id,)
            marks = ", ".join("?" for _ in values)
            conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({marks}) "
                "ON CONFLICT (tmdb_id, recommended_id) DO NOTHING",
                values,
            )
            _seed_details(conn, kind, item, raw_id)
        conn.execute(
            "INSERT INTO stg_tmdb_fetches (tmdb_id, method, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT (tmdb_id, method) DO UPDATE SET fetched_at = excluded.fetched_at",
            (tmdb_id, RECOMMENDATION_METHODS[kind], now.strftime(TIMESTAMP_FORMAT)),
        )
        run.pages_fetched += 1
        run.save()


def fetch_recommendations_now(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    kind: str,
    tmdb_id: int,
    *,
    now: datetime | None = None,
) -> None:
    """TMDB's recommendations for one film or show ("movie" or "tv"), asked for by More
    like this: the same request and rows as the enrichment above, so it is fetched once.
    A failure raises ApiError and records nothing, so the next ask tries again."""
    client.min_interval = min(client.min_interval, MIN_INTERVAL)
    client.max_retries = min(client.max_retries, 1)
    run = SyncRun(conn, SOURCE, "enrich")
    try:
        _fetch_recommendations(
            conn, client, cfg, run, kind, tmdb_id, now or datetime.now(timezone.utc)
        )
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise


def _enrich_recommendations(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: TmdbSettings,
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
    kind: str = "movie",
) -> int:
    """TMDB's recommendations for liked titles (cached 30 days), then details for
    the strongest candidates. Returns how many lists were fetched."""
    method = RECOMMENDATION_METHODS[kind]
    noun = "films" if kind == "movie" else "TV shows"
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=REFRESH_DAYS)).strftime(TIMESTAMP_FORMAT)
    fresh = {
        r[0]
        for r in conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_fetches WHERE method = ? AND fetched_at >= ?",
            (method, cutoff),
        )
    }
    todo = [i for i in recommendation_seeds(conn, kind) if i not in fresh]
    run = SyncRun(conn, SOURCE, "enrich")
    fetched = 0
    try:
        for i, tmdb_id in enumerate(todo, 1):
            try:
                _fetch_recommendations(conn, client, cfg, run, kind, tmdb_id, now)
                fetched += 1
            except ApiError as exc:
                if exc.status != 404:
                    raise
                # Removed from TMDB: noted as asked, so the rest go on and this one waits
                # as long as any other list. What was saved for it stays.
                conn.execute(
                    "INSERT INTO stg_tmdb_fetches (tmdb_id, method, fetched_at) VALUES (?, ?, ?) "
                    "ON CONFLICT (tmdb_id, method) DO UPDATE SET fetched_at = excluded.fetched_at",
                    (tmdb_id, method, now.strftime(TIMESTAMP_FORMAT)),
                )
            if i % 10 == 0 or i == len(todo):
                out(f"Recommendations: {noun} like the ones you liked, {i} of {len(todo)}")
        support = candidate_support(conn, kind)
        strongest = sorted(support, key=lambda i: (-support[i], i))[:CANDIDATE_DETAILS]
        stale = {i for media, i in _detail_ids(conn, now, account_only=False) if media == kind}
        fetch_details(
            conn, client, cfg, run, out, now=now,
            ids=[(kind, i) for i in strongest if i in stale],
        )  # fmt: skip
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "TMDB",
                "details for suggestions",
                exc,
                "the remaining film and TV details. Suggestions use what is saved, and the next "
                "sync tries again",
            )
        )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    return fetched  # not len(todo): TMDB stopping partway leaves the rest for next time
