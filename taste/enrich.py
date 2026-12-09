"""Enrichment: the extra API data recommendations and art need.

Everything here is cached in staging and refreshed slowly, so after the first
run each refresh is a few dozen calls:
- MAL show details (community recommendations, related shows, genres, studios)
  for shows I scored above my own average, then for the strongest candidates.
- Last.fm similar artists and top tags for the artists I play most.
- Deezer photos for suggested artists: the picture when Last.fm has none, else a backup.

Every response is stored in the raw layer like any sync, and each item commits
on its own, so an interrupted run picks up where it stopped.
"""

from __future__ import annotations

import contextlib
import html
import math
import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from taste import core, sync_report
from taste.config import LastfmSettings, MalSettings
from taste.db import TIMESTAMP_FORMAT, transaction, utc_now
from taste.http_client import RETRYABLE_HTTP_STATUSES, ApiError, HttpClient, Response
from taste.raw import store_page
from taste.sources import deezer, lastfm, mal
from taste.sync_log import SyncRun

REFRESH_DAYS = 30
MAL_MIN_INTERVAL = 0.5  # 2 requests a second; backoff slows it further if MAL pushes back
MAL_DETAIL_FIELDS = ",".join([*mal.ANIME_FIELDS, "synopsis", "recommendations", "related_anime"])
DETAIL_FIELDS_VERSION = 3  # bump when MAL_DETAIL_FIELDS gains something cached rows lack
# Relations worth suggesting. Summaries, character crossovers, and "other" aren't.
RELATED_KINDS = {
    "sequel",
    "prequel",
    "side_story",
    "spin_off",
    "alternative_version",
    "alternative_setting",
    "parent_story",
    "full_story",
}
HALF_LIFE_DAYS = 90  # a play from 90 days ago counts half as much as one today
TAGGED_SUGGESTIONS = 60  # suggested artists whose tags are looked up, best first
ARTIST_NOT_FOUND = 6  # Last.fm error code
STOPPED_MESSAGE = "stopped before it finished"


def _cutoff(now: datetime) -> str:
    return (now - timedelta(days=REFRESH_DAYS)).strftime(TIMESTAMP_FORMAT)


def _stamp(now: datetime) -> str:
    return now.strftime(TIMESTAMP_FORMAT)


def _stopped(run: SyncRun) -> None:
    """Mark a run failed when Ctrl+C or a closing app stops it, so it isn't left
    'running' for six hours. A database that can't be written keeps the first error."""
    with contextlib.suppress(sqlite3.Error):
        run.finish("failed", STOPPED_MESSAGE)


def refresh_slice(total: int) -> int:
    """How many stale entries to refresh per run, so all of them turn over in about a month."""
    return max(10, math.ceil(total / REFRESH_DAYS))


# ---------------------------------------------------------------------------
# MyAnimeList
# ---------------------------------------------------------------------------


def my_mean_score(conn: sqlite3.Connection) -> float | None:
    return conn.execute(
        "SELECT AVG(score) FROM stg_mal_list_entries WHERE removed_at IS NULL AND score IS NOT NULL"
    ).fetchone()[0]


def seed_ids(conn: sqlite3.Connection) -> list[int]:
    """Shows I scored above my own average, best first. Their recommendations drive mine."""
    mean = my_mean_score(conn)
    if mean is None:
        return []
    rows = conn.execute(
        "SELECT mal_anime_id FROM stg_mal_list_entries WHERE removed_at IS NULL "
        "AND score > ? ORDER BY score DESC, mal_anime_id",
        (mean,),
    ).fetchall()
    return [r[0] for r in rows]


def candidate_support(conn: sqlite3.Connection) -> dict[int, float]:
    """Shows not on my list, scored by how strongly they connect to shows I liked.

    Each liked show adds (my score - my average) * log(1 + users recommending), and
    a related show (a sequel, say) adds (my score - my average).
    """
    mean = my_mean_score(conn)
    if mean is None:
        return {}
    on_list = {
        r[0]
        for r in conn.execute(
            "SELECT mal_anime_id FROM stg_mal_list_entries WHERE removed_at IS NULL"
        )
    }
    support: dict[int, float] = {}
    for row in conn.execute(
        "SELECT r.recommended_id, r.num_recommendations, l.score "
        "FROM stg_mal_anime_recommendations r JOIN stg_mal_list_entries l "
        "ON l.mal_anime_id = r.mal_anime_id WHERE l.removed_at IS NULL AND l.score > ?",
        (mean,),
    ):
        if row[0] not in on_list:
            support[row[0]] = support.get(row[0], 0.0) + (row[2] - mean) * math.log1p(row[1])
    for row in conn.execute(
        "SELECT r.related_id, r.relation_type, l.score "
        "FROM stg_mal_related_anime r JOIN stg_mal_list_entries l "
        "ON l.mal_anime_id = r.mal_anime_id WHERE l.removed_at IS NULL AND l.score > ?",
        (mean,),
    ):
        if row[0] not in on_list and row[1] in RELATED_KINDS:
            support[row[0]] = support.get(row[0], 0.0) + (row[2] - mean)
    return support


def _needs_details(conn: sqlite3.Connection, ids: list[int], now: datetime) -> list[int]:
    """Ids never fetched (in the given order), then a slice of the stalest ones."""
    fetched = dict(
        conn.execute("SELECT mal_anime_id, fetched_at FROM stg_mal_anime_details").fetchall()
    )
    missing = [i for i in ids if i not in fetched]
    cutoff = _cutoff(now)
    stale = sorted((fetched[i], i) for i in ids if i in fetched and fetched[i] < cutoff)
    return missing + [i for _, i in stale[: refresh_slice(len(ids))]]


def _check_detail(status: int, data: Any) -> None:
    if status in RETRYABLE_HTTP_STATUSES:
        raise ApiError(f"MAL HTTP {status}", retryable=True, status=status)
    if status >= 400:
        raise ApiError(f"MAL HTTP {status}", retryable=False, status=status)
    if not isinstance(data, dict) or "id" not in data:
        raise ApiError("MAL details response is missing 'id'", retryable=True, status=status)


def _minimal_item(conn: sqlite3.Connection, node: dict[str, Any]) -> int:
    """A core item for a show we only know by name and poster (no details yet)."""
    if conn.execute("SELECT 1 FROM stg_mal_anime WHERE mal_anime_id = ?", (node["id"],)).fetchone():
        return mal.load_anime_core(conn, node["id"])
    item_id = core.upsert_item(
        conn,
        source=mal.SOURCE,
        id_type="mal_anime_id",
        external_id=str(node["id"]),
        media_type="anime",
        title=node.get("title") or f"MAL #{node['id']}",
        refresh=False,
    )
    poster = mal.poster_url(node)
    if poster:
        core.set_item_image(conn, item_id, mal.SOURCE, "poster", poster)
    return item_id


def save_details(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    raw_id: int | None,
    fetched_at: str | None = None,
) -> None:
    """Load one details response into staging and core."""
    anime_id = data["id"]
    fetched_at = fetched_at or utc_now()
    mal.upsert_stg_anime(conn, data, raw_id, fetched_at)
    conn.execute("DELETE FROM stg_mal_anime_recommendations WHERE mal_anime_id = ?", (anime_id,))
    for rec in data.get("recommendations") or []:
        node = rec["node"]
        conn.execute(
            "INSERT INTO stg_mal_anime_recommendations (mal_anime_id, recommended_id, "
            "recommended_title, num_recommendations) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (mal_anime_id, recommended_id) DO NOTHING",
            (anime_id, node["id"], node.get("title", ""), rec.get("num_recommendations") or 0),
        )
    conn.execute("DELETE FROM stg_mal_related_anime WHERE mal_anime_id = ?", (anime_id,))
    for rel in data.get("related_anime") or []:
        node = rel["node"]
        conn.execute(
            "INSERT INTO stg_mal_related_anime (mal_anime_id, related_id, related_title, "
            "relation_type) VALUES (?, ?, ?, ?) ON CONFLICT (mal_anime_id, related_id) DO NOTHING",
            (anime_id, node["id"], node.get("title", ""), rel.get("relation_type") or "other"),
        )
    conn.execute(
        "INSERT INTO stg_mal_anime_details (mal_anime_id, fetched_at, raw_page_id, "
        "fields_version) VALUES (?, ?, ?, ?) ON CONFLICT (mal_anime_id) DO UPDATE SET "
        "fetched_at = excluded.fetched_at, raw_page_id = excluded.raw_page_id, "
        "fields_version = excluded.fields_version, unavailable_at = NULL",
        (anime_id, fetched_at, raw_id, DETAIL_FIELDS_VERSION),
    )

    item_id = mal.load_anime_core(conn, anime_id)
    conn.execute(
        "DELETE FROM core_item_similarity WHERE item_id = ? AND source = ?", (item_id, mal.SOURCE)
    )
    for rec in data.get("recommendations") or []:
        other = _minimal_item(conn, rec["node"])
        core.set_similarity(
            conn,
            item_id,
            other,
            mal.SOURCE,
            "user_recommended",
            rec.get("num_recommendations") or 0,
        )
    for rel in data.get("related_anime") or []:
        other = _minimal_item(conn, rel["node"])
        kind = f"related_{rel.get('relation_type') or 'other'}"
        core.set_similarity(conn, item_id, other, mal.SOURCE, kind, 1.0)


def _fetch_details(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: MalSettings,
    run: SyncRun,
    ids: list[int],
    label: str,
    out: Callable[[str], None],
    now: datetime,
) -> int:
    fields = {"fields": MAL_DETAIL_FIELDS}
    for i, anime_id in enumerate(ids, 1):
        try:
            response = client.get_json(
                f"{mal.API_BASE}/anime/{anime_id}",
                params=fields,
                headers={"X-MAL-CLIENT-ID": cfg.client_id},
                checker=_check_detail,
            )
        except ApiError as exc:
            if exc.status == 404:
                # Removed from MAL. Note it so we don't ask again every run, and so it isn't
                # suggested from the details cached before.
                conn.execute(
                    "INSERT INTO stg_mal_anime_details (mal_anime_id, fetched_at, unavailable_at) "
                    "VALUES (?, ?, ?) ON CONFLICT (mal_anime_id) DO UPDATE SET "
                    "fetched_at = excluded.fetched_at, unavailable_at = excluded.unavailable_at",
                    (anime_id, _stamp(now), _stamp(now)),
                )
                continue
            raise
        with transaction(conn):
            raw_id = store_page(
                conn,
                sync_run_id=run.run_id,
                source=mal.SOURCE,
                endpoint="/anime/{id}",
                params={"id": anime_id, **fields},
                page_number=None,
                http_status=response.status,
                payload=response.data,
            )
            save_details(conn, response.data, raw_id, _stamp(now))
            run.pages_fetched += 1
            run.rows_fetched += 1
            run.save()
        if i % 10 == 0 or i == len(ids):
            out(f"Recommendations: details for {label}, {i} of {len(ids)}")
    return len(ids)


def fetch_synopses(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: MalSettings,
    ids: list[int],
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
) -> int:
    """Details again for suggested shows whose cached details predate synopses. Each is
    fetched once: a show MAL has no synopsis for isn't asked about again."""
    if ids:
        marks = ",".join("?" for _ in ids)
        old = {
            r[0]
            for r in conn.execute(
                # A show MAL answered 404 for has no fields_version; asking again each
                # refresh would only get another 404.
                "SELECT mal_anime_id FROM stg_mal_anime_details WHERE fields_version < ? "
                f"AND unavailable_at IS NULL AND mal_anime_id IN ({marks})",
                (DETAIL_FIELDS_VERSION, *ids),
            )
        }
        ids = [i for i in ids if i in old]
    if not ids:
        return 0
    now = now or datetime.now(timezone.utc)
    client.min_interval = max(client.min_interval, MAL_MIN_INTERVAL)
    run = SyncRun(conn, mal.SOURCE, "enrich")
    try:
        fetched = _fetch_details(conn, client, cfg, run, ids, "suggestions", out, now)
        run.finish("success")
        return fetched
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "MyAnimeList",
                "summaries for suggestions",
                exc,
                "the remaining summaries for now. The next sync tries again",
            )
        )
        return 0
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise


def fetch_details_now(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: MalSettings,
    anime_id: int,
    *,
    now: datetime | None = None,
) -> None:
    """Details for one show, asked for when its details sheet opens: the same request and
    the same cached row as the enrichment above (so enrichment skips it afterwards), with
    the synopsis. A show MAL no longer has is noted, as in enrichment. Any other failure
    raises ApiError and records nothing, so the next open asks again. The client gives up
    after one retry: a sheet doesn't wait through MAL's long back-off."""
    now = now or datetime.now(timezone.utc)
    client.min_interval = max(client.min_interval, MAL_MIN_INTERVAL)
    client.max_retries = min(client.max_retries, 1)
    run = SyncRun(conn, mal.SOURCE, "enrich")
    try:
        _fetch_details(conn, client, cfg, run, [anime_id], "one show", lambda _text: None, now)
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise


def enrich_mal(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: MalSettings,
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
    candidate_limit: int = 200,
) -> int:
    """Fetch what the anime recommender needs. Returns how many details were fetched."""
    now = now or datetime.now(timezone.utc)
    client.min_interval = max(client.min_interval, MAL_MIN_INTERVAL)
    run = SyncRun(conn, mal.SOURCE, "enrich")
    try:
        seeds = seed_ids(conn)
        fetched = _fetch_details(
            conn, client, cfg, run, _needs_details(conn, seeds, now), "shows you liked", out, now
        )
        support = candidate_support(conn)
        top = sorted(support, key=lambda i: (-support[i], i))[:candidate_limit]
        fetched += _fetch_details(
            conn, client, cfg, run, _needs_details(conn, top, now), "candidates", out, now
        )
        run.finish("success")
        return fetched
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "MyAnimeList",
                "details for suggestions",
                exc,
                "the remaining anime details. Suggestions use what is saved, and the next sync "
                "tries again",
            )
        )
        return 0
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise


# ---------------------------------------------------------------------------
# Last.fm
# ---------------------------------------------------------------------------


def artist_key(name: str) -> str:
    return name.lower()


def artist_weights(
    conn: sqlite3.Connection,
    now_unix: int,
    days: int = 365,
    *,
    half_life: float = HALF_LIFE_DAYS,
    before: bool = False,
) -> dict[str, tuple[str, float, int, int]]:
    """{artist_key: (display name, recency-weighted plays, plays, last play unix)}.

    Plays within `days` count, each weighted by 0.5 ** (age / half_life days). With
    `before`, only plays before now_unix count, as if it were then (music's check).
    """
    since = now_unix - days * 86400
    until = now_unix if before else 2**62
    result: dict[str, list] = {}
    for name, played in conn.execute(
        "SELECT c.name, e.occurred_at_unix FROM core_behavior_events e "
        "JOIN core_item_creators ic ON ic.item_id = e.item_id AND ic.role = 'artist' "
        "AND ic.source = 'lastfm' JOIN core_creators c ON c.creator_id = ic.creator_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' AND e.occurred_at_unix >= ? "
        "AND e.occurred_at_unix < ?",
        (since, until),
    ):
        entry = result.setdefault(artist_key(name), [name, 0.0, 0, 0])
        age_days = max(now_unix - played, 0) / 86400
        entry[1] += 0.5 ** (age_days / half_life)
        entry[2] += 1
        entry[3] = max(entry[3], played)
    return {k: tuple(v) for k, v in result.items()}


def _mark_fetched(conn: sqlite3.Connection, key: str, method: str, now: datetime) -> None:
    conn.execute(
        "INSERT INTO stg_lastfm_artist_fetches (artist_key, method, fetched_at) VALUES (?, ?, ?) "
        "ON CONFLICT (artist_key, method) DO UPDATE SET fetched_at = excluded.fetched_at",
        (key, method, _stamp(now)),
    )


def _lastfm_todo(conn: sqlite3.Connection, seeds: list[str], now: datetime) -> list[str]:
    """Seed artists to ask Last.fm about: every one never fetched (in the given order), then
    a slice of the stale ones, stalest first. Artists fetched on the same night (a first
    run does a few hundred) go stale on the same day, so refreshing every stale one at
    once would repeat that burst every 30 days; a slice a run spreads it out, as with MAL."""
    fetched: dict[str, dict[str, str]] = {}
    for key, method, fetched_at in conn.execute(
        "SELECT artist_key, method, fetched_at FROM stg_lastfm_artist_fetches "
        "WHERE method IN ('artist.getsimilar', 'artist.gettoptags')"
    ):
        fetched.setdefault(key, {})[method] = fetched_at
    cutoff = _cutoff(now)
    missing: list[str] = []
    stale: list[tuple[str, str]] = []
    for key in seeds:
        done = fetched.get(key, {})
        if len(done) < 2:  # a method with no record at all
            missing.append(key)
        elif min(done.values()) < cutoff:
            stale.append((min(done.values()), key))
    stale.sort()
    return missing + [key for _, key in stale[: refresh_slice(len(seeds))]]


LastfmAnswer = tuple[dict[str, Any], Response] | None  # (params, response); None: no such artist


def _lastfm_fetch(
    client: HttpClient,
    cfg: LastfmSettings,
    method: str,
    artist: str,
    extra: dict[str, Any],
) -> LastfmAnswer:
    """Call one artist.* method. None if Last.fm doesn't know the artist.

    I make the request before any write transaction opens: a transaction holds the
    write lock, and the other sources' syncs shouldn't wait on this one's network.
    """
    params = {"method": method, "artist": artist, "api_key": cfg.api_key, "format": "json"}
    params.update(extra)
    try:
        response = client.get_json(lastfm.API_URL, params=params, checker=lastfm.check_error)
    except ApiError as exc:
        if str(exc).startswith(f"Last.fm error {ARTIST_NOT_FOUND}:"):
            return None
        raise  # a bad key or an outage stops the run instead of caching "no data" for a month
    return params, response


def _entries(data: dict[str, Any] | None, outer: str, inner: str) -> list[dict[str, Any]]:
    """The list under data[outer][inner] (similar artists, tags, albums). Last.fm sends a
    bare object instead of a one-item list when there's only one, and nothing when there
    are none; entries that aren't objects are left out."""
    found = ((data or {}).get(outer) or {}) if isinstance(data, dict) else {}
    entries = found.get(inner) if isinstance(found, dict) else None
    if isinstance(entries, dict):
        entries = [entries]
    return [e for e in entries or [] if isinstance(e, dict)]


def _lastfm_store(
    conn: sqlite3.Connection, run: SyncRun, method: str, answer: LastfmAnswer
) -> dict[str, Any] | None:
    """Store the raw page of one _lastfm_fetch answer and return its data (None stays None)."""
    if answer is None:
        return None
    params, response = answer
    store_page(
        conn,
        sync_run_id=run.run_id,
        source=lastfm.SOURCE,
        endpoint=method,
        params=params,
        page_number=None,
        http_status=response.status,
        payload=response.data,
    )
    run.pages_fetched += 1
    return response.data


SIMILAR_LIMIT = 30  # similar artists asked for per artist


def _save_similar(
    conn: sqlite3.Connection, run: SyncRun, key: str, answer: LastfmAnswer, now: datetime
) -> None:
    """Replace one artist's similar artists with an artist.getsimilar answer (inside the
    caller's transaction) and note when it was asked."""
    similar = _lastfm_store(conn, run, "artist.getsimilar", answer)
    conn.execute("DELETE FROM stg_lastfm_similar_artists WHERE artist_key = ?", (key,))
    for a in _entries(similar, "similarartists", "artist"):
        if not a.get("name"):
            continue
        conn.execute(
            "INSERT INTO stg_lastfm_similar_artists (artist_key, similar_key, "
            "similar_name, similar_mbid, match) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (artist_key, similar_key) DO NOTHING",
            (
                key,
                artist_key(a["name"]),
                a["name"],
                a.get("mbid") or "",
                float(a.get("match") or 0),
            ),
        )
    _mark_fetched(conn, key, "artist.getsimilar", now)


def fetch_similar_now(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    name: str,
    *,
    now: datetime | None = None,
) -> None:
    """Similar artists for one artist, asked for by More like this: the same request and
    rows as the enrichment below, so it is fetched once. An artist Last.fm doesn't know is
    noted as asked; any other failure raises ApiError and records nothing."""
    now = now or datetime.now(timezone.utc)
    lastfm.limit_retries(client)
    client.max_retries = min(client.max_retries, 1)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    try:
        answer = _lastfm_fetch(client, cfg, "artist.getsimilar", name, {"limit": SIMILAR_LIMIT})
        with transaction(conn):
            _save_similar(conn, run, artist_key(name), answer, now)
            run.rows_fetched += 1
            run.save()
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise


def enrich_lastfm(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
    seed_count: int = 50,
) -> int:
    """Similar artists and top tags for my top artists. Returns how many were fetched."""
    now = now or datetime.now(timezone.utc)
    lastfm.limit_retries(client)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    fetched = 0
    try:
        found = lastfm.stored_images(conn)  # parsed before the write lock is taken
        with transaction(conn):
            lastfm.backfill_images(conn, found)
        weights = artist_weights(conn, int(now.timestamp()))
        seeds = sorted(weights, key=lambda k: -weights[k][1])[:seed_count]
        todo = _lastfm_todo(conn, seeds, now)
        for i, key in enumerate(todo, 1):
            name = weights[key][0]
            # Both answers first: the artist's rows are written together or not at all.
            similar_answer = _lastfm_fetch(
                client, cfg, "artist.getsimilar", name, {"limit": SIMILAR_LIMIT}
            )
            tags_answer = _lastfm_fetch(client, cfg, "artist.gettoptags", name, {})
            with transaction(conn):
                _save_similar(conn, run, key, similar_answer, now)
                tags = _lastfm_store(conn, run, "artist.gettoptags", tags_answer)
                conn.execute("DELETE FROM stg_lastfm_artist_tags WHERE artist_key = ?", (key,))
                for t in [t for t in _entries(tags, "toptags", "tag") if t.get("name")][:10]:
                    conn.execute(
                        "INSERT INTO stg_lastfm_artist_tags (artist_key, tag, tag_count) "
                        "VALUES (?, ?, ?) ON CONFLICT (artist_key, tag) DO NOTHING",
                        (key, t["name"].lower(), int(t.get("count") or 0)),
                    )
                _mark_fetched(conn, key, "artist.gettoptags", now)
                run.rows_fetched += 1
                run.save()
            fetched += 1
            if i % 10 == 0 or i == len(todo):
                out(f"Recommendations: similar artists, {i} of {len(todo)}")
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "Last.fm",
                "similar artists for suggestions",
                exc,
                "the remaining similar artists. Suggestions use what is saved, and the next sync "
                "tries again",
            )
        )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return fetched


def _to_fetch(names: Iterable[str], fresh: set[str]) -> dict[str, str]:
    """{artist key: name} for names not fetched lately, each artist once (case aside)."""
    todo: dict[str, str] = {}
    for name in names:
        key = artist_key(name)
        if key not in fresh:
            todo.setdefault(key, name)
    return todo


def fetch_artist_covers(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    names: Iterable[str],
    now: datetime | None = None,
    out: Callable[[str], None] | None = None,
) -> int:
    """Top album cover for artists I've never played (recommended ones). Cached 30 days."""
    now = now or datetime.now(timezone.utc)
    cutoff = _cutoff(now)
    fresh = {
        r[0]
        for r in conn.execute(
            "SELECT artist_key FROM stg_lastfm_artist_top_album WHERE fetched_at >= ?", (cutoff,)
        )
    }
    todo = _to_fetch(names, fresh)
    if not todo:
        return 0
    lastfm.limit_retries(client)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    count = 0
    try:
        for key, name in todo.items():
            answer = _lastfm_fetch(client, cfg, "artist.gettopalbums", name, {"limit": 1})
            with transaction(conn):
                data = _lastfm_store(conn, run, "artist.gettopalbums", answer)
                albums = _entries(data, "topalbums", "album")
                album = albums[0] if albums else {}
                conn.execute(
                    "INSERT INTO stg_lastfm_artist_top_album (artist_key, album_name, image_url, "
                    "fetched_at) VALUES (?, ?, ?, ?) ON CONFLICT (artist_key) DO UPDATE SET "
                    "album_name = excluded.album_name, image_url = excluded.image_url, "
                    "fetched_at = excluded.fetched_at",
                    (
                        key,
                        album.get("name") or "",
                        lastfm.image_url(album.get("image")),
                        _stamp(now),
                    ),
                )
            count += 1
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        if out is not None:  # a sync says so; the About sheet stays quiet
            out(
                sync_report.failed(
                    "Last.fm",
                    "artist pictures for suggestions",
                    exc,
                    "the remaining artist pictures for now. The next sync tries again",
                )
            )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return count


_READ_MORE = re.compile(r"<a\b[^>]*>\s*Read more on Last\.fm\s*</a>\.?", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def plain_bio(text: str | None) -> str | None:
    """Last.fm's bio summary as plain text: its trailing "Read more" link and any other
    markup removed, entities decoded. None when nothing is left."""
    if not text:
        return None
    text = _TAG.sub("", _READ_MORE.sub("", text))
    text = " ".join(html.unescape(text).split())
    return text or None


def _count(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def fetch_artist_info(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    names: Iterable[str],
    now: datetime | None = None,
    out: Callable[[str], None] | None = None,
) -> int:
    """Bio and listener count for suggested artists (artist.getinfo). Cached 30 days."""
    now = now or datetime.now(timezone.utc)
    cutoff = _cutoff(now)
    fresh = {
        r[0]
        for r in conn.execute(
            "SELECT artist_key FROM stg_lastfm_artist_info WHERE fetched_at >= ?", (cutoff,)
        )
    }
    todo = _to_fetch(names, fresh)  # each artist once, whatever the capitals
    if not todo:
        return 0
    lastfm.limit_retries(client)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    count = 0
    try:
        for name in todo.values():
            answer = _lastfm_fetch(client, cfg, "artist.getinfo", name, {})
            with transaction(conn):
                data = _lastfm_store(conn, run, "artist.getinfo", answer)
                artist = (data or {}).get("artist") or {}
                stats = artist.get("stats") or {}
                conn.execute(
                    "INSERT INTO stg_lastfm_artist_info (artist_key, bio, listeners, playcount, "
                    "fetched_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (artist_key) DO UPDATE SET "
                    "bio = excluded.bio, listeners = excluded.listeners, "
                    "playcount = excluded.playcount, fetched_at = excluded.fetched_at",
                    (
                        artist_key(name),
                        plain_bio((artist.get("bio") or {}).get("summary")),
                        _count(stats.get("listeners")),
                        _count(stats.get("playcount")),
                        _stamp(now),
                    ),
                )
            count += 1
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        if out is not None:  # a sync says so; the About sheet stays quiet
            out(
                sync_report.failed(
                    "Last.fm",
                    "artist bios for suggestions",
                    exc,
                    "the remaining artist bios for now. The next sync tries again",
                )
            )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return count


def fetch_artist_tags(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    names: Iterable[str],
    now: datetime | None = None,
    out: Callable[[str], None] | None = None,
) -> int:
    """Top tags for suggested artists (artist.gettoptags), so Discover music can tell how
    well they fit my tags. Cached 30 days, like the tags of the artists I play."""
    now = now or datetime.now(timezone.utc)
    cutoff = _cutoff(now)
    fresh = {
        r[0]
        for r in conn.execute(
            "SELECT artist_key FROM stg_lastfm_artist_fetches "
            "WHERE method = 'artist.gettoptags' AND fetched_at >= ?",
            (cutoff,),
        )
    }
    todo = _to_fetch(names, fresh)
    if not todo:
        return 0
    lastfm.limit_retries(client)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    count = 0
    try:
        for key, name in todo.items():
            answer = _lastfm_fetch(client, cfg, "artist.gettoptags", name, {})
            with transaction(conn):
                tags = _lastfm_store(conn, run, "artist.gettoptags", answer)
                conn.execute("DELETE FROM stg_lastfm_artist_tags WHERE artist_key = ?", (key,))
                for t in [t for t in _entries(tags, "toptags", "tag") if t.get("name")][:10]:
                    conn.execute(
                        "INSERT INTO stg_lastfm_artist_tags (artist_key, tag, tag_count) "
                        "VALUES (?, ?, ?) ON CONFLICT (artist_key, tag) DO NOTHING",
                        (key, t["name"].lower(), int(t.get("count") or 0)),
                    )
                _mark_fetched(conn, key, "artist.gettoptags", now)
            count += 1
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        if out is not None:  # a sync says so; the About sheet stays quiet
            out(
                sync_report.failed(
                    "Last.fm",
                    "artist tags for suggestions",
                    exc,
                    "the remaining artist tags for now. The next sync tries again",
                )
            )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return count


TRACK_LENGTHS_PER_RUN = 300  # lookups per sync, so a sync never waits on thousands of them
TRACK_NOT_FOUND = 6  # Last.fm error code, same as for artists


def tracks_needing_length(
    conn: sqlite3.Connection, start: str, end: str, limit: int
) -> list[tuple[str, str, str]]:
    """(track key, artist, track) for tracks played between two local days that have
    no length looked up yet, most played first (so hours cover the most plays soonest).
    """
    rows = conn.execute(
        "SELECT x.external_id, c.name, i.title, COUNT(*) AS plays "
        "FROM core_behavior_events e "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "JOIN core_items i ON i.item_id = e.item_id "
        "JOIN core_item_external_ids x ON x.item_id = e.item_id AND x.source = 'lastfm' "
        "  AND x.id_type = 'lastfm_track_key' "
        "JOIN core_item_creators ic ON ic.item_id = e.item_id AND ic.role = 'artist' "
        "  AND ic.source = 'lastfm' "
        "JOIN core_creators c ON c.creator_id = ic.creator_id "
        "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
        "  AND l.local_date >= ? AND l.local_date < ? "
        "  AND NOT EXISTS (SELECT 1 FROM stg_lastfm_track_info t "
        "    WHERE t.track_key = x.external_id) "
        "GROUP BY x.external_id, c.name, i.title ORDER BY plays DESC, x.external_id LIMIT ?",
        (start, end, limit),
    ).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def duration_ms(data: dict[str, Any] | None) -> int | None:
    """track.getinfo's duration in milliseconds. Last.fm sends "0" when it has none."""
    try:
        value = int(((data or {}).get("track") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def fetch_track_lengths(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    spans: Iterable[tuple[str, str]],
    out: Callable[[str], None] = print,
    *,
    now: datetime | None = None,
    limit: int = TRACK_LENGTHS_PER_RUN,
) -> int:
    """Look up lengths for tracks played in each (start, end) span of local days.

    Scrobbles have no length, and "about how many hours" needs one. A length never
    changes, so every answer is kept for good, misses too. Returns how many were
    looked up. An error stops the run; what was stored stays.
    """
    now = now or datetime.now(timezone.utc)
    todo: list[tuple[str, str, str]] = []
    for start, end in spans:
        for track in tracks_needing_length(conn, start, end, limit):
            if track not in todo:
                todo.append(track)
    todo = todo[:limit]
    if not todo:
        return 0
    lastfm.limit_retries(client)
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    count = 0
    try:
        for i, (key, artist, track) in enumerate(todo, 1):
            params = {
                "method": "track.getinfo",
                "artist": artist,
                "track": track,
                "autocorrect": 0,
                "api_key": cfg.api_key,
                "format": "json",
            }
            # The request comes before the transaction, so no write lock waits on it.
            try:
                response = client.get_json(
                    lastfm.API_URL, params=params, checker=lastfm.check_error
                )
            except ApiError as exc:
                if not str(exc).startswith(f"Last.fm error {TRACK_NOT_FOUND}:"):
                    raise
                response = None
            with transaction(conn):
                data = None
                if response is not None:
                    data = response.data
                    store_page(
                        conn,
                        sync_run_id=run.run_id,
                        source=lastfm.SOURCE,
                        endpoint="track.getinfo",
                        params=params,
                        page_number=None,
                        http_status=response.status,
                        payload=data,
                    )
                    run.pages_fetched += 1
                conn.execute(
                    "INSERT INTO stg_lastfm_track_info (track_key, artist_name, track_name, "
                    "duration_ms, fetched_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (track_key) "
                    "DO UPDATE SET duration_ms = excluded.duration_ms, "
                    "fetched_at = excluded.fetched_at",
                    (key, artist, track, duration_ms(data), _stamp(now)),
                )
                run.rows_fetched += 1
                run.save()
            count += 1
            if i % 25 == 0 or i == len(todo):
                out(f"Last.fm: track lengths, {i} of {len(todo)}")
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        out(
            sync_report.failed(
                "Last.fm",
                "track lengths",
                exc,
                "the remaining track lengths. Hour estimates use what is saved, and the next "
                "sync tries again",
            )
        )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return count


def fetch_track_wiki(
    conn: sqlite3.Connection,
    client: HttpClient,
    cfg: LastfmSettings,
    track_key: str,
    artist: str,
    track: str,
    *,
    now: datetime | None = None,
) -> None:
    """Last.fm's short description of one track (track.getinfo's wiki summary), asked for
    when the track's details sheet opens. The answer is saved even when there is none (a
    track Last.fm doesn't know, or one with no wiki), with when it was asked, so it isn't
    asked again for 30 days. An error other than "no such track" raises ApiError and
    records nothing. The track's length comes with the answer and is kept if it had none."""
    now = now or datetime.now(timezone.utc)
    lastfm.limit_retries(client)
    params = {
        "method": "track.getinfo",
        "artist": artist,
        "track": track,
        "autocorrect": 0,
        "api_key": cfg.api_key,
        "format": "json",
    }
    run = SyncRun(conn, lastfm.SOURCE, "enrich")
    try:
        # The request comes before the transaction, so no write lock waits on it.
        try:
            response = client.get_json(lastfm.API_URL, params=params, checker=lastfm.check_error)
        except ApiError as exc:
            if not str(exc).startswith(f"Last.fm error {TRACK_NOT_FOUND}:"):
                raise
            response = None
        with transaction(conn):
            data = None
            if response is not None:
                data = response.data
                store_page(
                    conn,
                    sync_run_id=run.run_id,
                    source=lastfm.SOURCE,
                    endpoint="track.getinfo",
                    params=params,
                    page_number=None,
                    http_status=response.status,
                    payload=data,
                )
                run.pages_fetched += 1
            wiki = plain_bio((((data or {}).get("track") or {}).get("wiki") or {}).get("summary"))
            conn.execute(
                "INSERT INTO stg_lastfm_track_info (track_key, artist_name, track_name, "
                "duration_ms, fetched_at, wiki, wiki_checked_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (track_key) DO UPDATE SET "
                "duration_ms = COALESCE(stg_lastfm_track_info.duration_ms, excluded.duration_ms), "
                "wiki = excluded.wiki, wiki_checked_at = excluded.wiki_checked_at",
                (track_key, artist, track, duration_ms(data), _stamp(now), wiki, _stamp(now)),
            )
            run.rows_fetched += 1
            run.save()
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise


def fetch_deezer_pictures(
    conn: sqlite3.Connection,
    client: HttpClient,
    names: Iterable[str],
    now: datetime | None = None,
    out: Callable[[str], None] | None = None,
) -> int:
    """Deezer photos for suggested artists. Cached 30 days, misses too.

    Returns how many artists were looked up. An error (a quota, an outage) stops the
    run: whatever was stored stays, the rest is tried next time, and a sync says so.
    """
    now = now or datetime.now(timezone.utc)
    fresh = {
        r[0]
        for r in conn.execute(
            "SELECT artist_key FROM stg_deezer_artists WHERE fetched_at >= ?", (_cutoff(now),)
        )
    }
    todo = _to_fetch(names, fresh)
    if not todo:
        return 0
    run = SyncRun(conn, deezer.SOURCE, "enrich")
    count = 0
    try:
        for key, name in todo.items():
            params = {"q": name, "limit": 5}
            # The request comes before the transaction, so no write lock waits on it.
            response = client.get_json(deezer.SEARCH_URL, params=params, checker=deezer.check_error)
            with transaction(conn):
                store_page(
                    conn,
                    sync_run_id=run.run_id,
                    source=deezer.SOURCE,
                    endpoint="search/artist",
                    params=params,
                    page_number=None,
                    http_status=response.status,
                    payload=response.data,
                )
                run.pages_fetched += 1
                match = deezer.best_match(name, response.data)
                conn.execute(
                    "INSERT INTO stg_deezer_artists (artist_key, deezer_id, name, picture_url, "
                    "fetched_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (artist_key) DO UPDATE SET "
                    "deezer_id = excluded.deezer_id, name = excluded.name, "
                    "picture_url = excluded.picture_url, fetched_at = excluded.fetched_at",
                    (
                        key,
                        match.get("id") if match else None,
                        (match.get("name") or "") if match else "",
                        deezer.picture_url(match),
                        _stamp(now),
                    ),
                )
                run.rows_fetched += 1
                run.save()
            count += 1
        run.finish("success")
    except ApiError as exc:
        run.finish("failed", str(exc))
        if out is not None:  # a sync says so; the About sheet stays quiet
            out(
                sync_report.failed(
                    "Deezer",
                    "artist photos for suggestions",
                    exc,
                    "the remaining artist photos for now. The next sync tries again",
                )
            )
    except Exception as exc:
        run.finish("failed", client.redact(f"{type(exc).__name__}: {exc}"))
        raise
    except BaseException:
        _stopped(run)
        raise
    return count
