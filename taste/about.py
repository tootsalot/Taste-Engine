"""The "About" text of a details sheet: what is cached, and fetching what isn't. No Qt.

A show's synopsis, a book's description, an artist's bio and a track's description are
only stored once something asked for them: enrichment looks at the shows, books and artists
that suggestions are built from, not the whole library. So a sheet opened on anything else
would have no About text. `cached` reads what is stored (and says whether asking the service
is worth it), and `fetch` asks, with the same requests, the same cache rows and the same 30
day rule as enrichment, so what the sheet fetches is fetched once. A title the service has
no text for is recorded as a miss (when it was asked), and is asked again after 30 days.

An artist's bio comes from artist.getinfo. A track uses Last.fm's description of the track
when it has one and otherwise its artist's bio, titled "About the artist".

Nothing here raises for a missing key, no account connected, or an unreachable service:
`fetch` then returns what is cached (still `pending`), and the sheet shows a quiet line.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from taste import credentials, enrich
from taste.config import ConfigError
from taste.db import TIMESTAMP_FORMAT
from taste.http_client import ApiError, HttpClient
from taste.recommend.model import about_text
from taste.secrets_store import SecretStore, SecretStoreError
from taste.sources import hardcover

ASK_AGAIN_DAYS = enrich.REFRESH_DAYS
# Mediums whose text can be fetched on demand (films and TV always have their overview).
FETCHABLE = ("anime", "book", "artist", "track")
SERVICE = {"anime": "MyAnimeList", "book": "Hardcover", "artist": "Last.fm", "track": "Last.fm"}
# The sheet's one-line fallbacks: the service has nothing, or couldn't be asked.
NOTHING = {
    "anime": "MyAnimeList has no synopsis for this one.",
    "film": "TMDB has no overview for this one.",
    "tv": "TMDB has no overview for this one.",
    "book": "No description on Hardcover yet.",
    "artist": "Last.fm has no bio for this artist.",
    "track": "Last.fm has no description for this track or its artist.",
}
UNREACHABLE = {
    "anime": "Couldn't get the synopsis from MyAnimeList just now.",
    "book": "Couldn't get the description from Hardcover just now.",
    "artist": "Couldn't get the bio from Last.fm just now.",
    "track": "Couldn't get the description from Last.fm just now.",
}


@dataclass(frozen=True)
class Found:
    """What is stored for one thing. `pending`: there is no text, and the service has not
    been asked lately (or at all), so asking is worth a request."""

    text: str = ""
    title: str = "About"
    pending: bool = False


def _stamp(now: datetime) -> str:
    return now.strftime(TIMESTAMP_FORMAT)


def _cutoff(now: datetime) -> str:
    return _stamp(now - timedelta(days=ASK_AGAIN_DAYS))


def _old(asked_at: str | None, cutoff: str) -> bool:
    """Never asked, or asked before the cutoff."""
    return asked_at is None or asked_at < cutoff


# -- what is stored --------------------------------------------------------------------


def _anime(conn: sqlite3.Connection, mal_id: int, cutoff: str) -> Found:
    row = conn.execute(
        "SELECT synopsis FROM stg_mal_anime WHERE mal_anime_id = ?", (mal_id,)
    ).fetchone()
    text = about_text(row["synopsis"]) if row else ""
    if text:
        return Found(text)
    asked = conn.execute(
        "SELECT fetched_at, fields_version, unavailable_at FROM stg_mal_anime_details "
        "WHERE mal_anime_id = ?",
        (mal_id,),
    ).fetchone()
    if asked is None:
        return Found(pending=True)
    # A 404 is a note that MAL no longer has it (kept for 30 days). Otherwise details
    # fetched before synopses were asked for (an older fields version) are asked once more.
    if asked["unavailable_at"]:
        return Found(pending=_old(asked["fetched_at"], cutoff))
    stale = asked["fields_version"] < enrich.DETAIL_FIELDS_VERSION
    return Found(pending=stale or _old(asked["fetched_at"], cutoff))


def _book(conn: sqlite3.Connection, book_id: int, cutoff: str) -> Found:
    row = conn.execute(
        "SELECT description, details_at FROM stg_hardcover_books WHERE book_id = ?", (book_id,)
    ).fetchone()
    text = about_text(row["description"]) if row else ""
    if text:
        return Found(text)
    return Found(pending=row is None or _old(row["details_at"], cutoff))


def _artist_bio(conn: sqlite3.Connection, name: str, cutoff: str) -> Found:
    row = conn.execute(
        "SELECT bio, fetched_at FROM stg_lastfm_artist_info WHERE artist_key = ?",
        (enrich.artist_key(name),),
    ).fetchone()
    text = about_text(row["bio"]) if row else ""
    if text:
        return Found(text)
    return Found(pending=row is None or _old(row["fetched_at"], cutoff))


def track_names(conn: sqlite3.Connection, item_id: int) -> tuple[str, str, str] | None:
    """(Last.fm's key for the track, its artist, its title), or None when it has none."""
    row = conn.execute(
        "SELECT x.external_id, c.name, i.title FROM core_items i "
        "JOIN core_item_external_ids x ON x.item_id = i.item_id AND x.source = 'lastfm' "
        "AND x.id_type = 'lastfm_track_key' "
        "JOIN core_item_creators ic ON ic.item_id = i.item_id AND ic.role = 'artist' "
        "AND ic.source = 'lastfm' JOIN core_creators c ON c.creator_id = ic.creator_id "
        "WHERE i.item_id = ? ORDER BY c.name LIMIT 1",
        (item_id,),
    ).fetchone()
    return (row[0], row[1], row[2]) if row else None


def _track(conn: sqlite3.Connection, item_id: int, cutoff: str) -> Found:
    names = track_names(conn, item_id)
    if names is None:
        return Found()
    key, artist, _title = names
    row = conn.execute(
        "SELECT wiki, wiki_checked_at FROM stg_lastfm_track_info WHERE track_key = ?", (key,)
    ).fetchone()
    text = about_text(row["wiki"]) if row else ""
    if text:
        return Found(text)
    if row is None or _old(row["wiki_checked_at"], cutoff):
        return Found(pending=True)  # the track's own description comes first
    bio = _artist_bio(conn, artist, cutoff)
    return Found(bio.text, "About the artist", bio.pending) if bio.text or bio.pending else Found()


def cached(
    conn: sqlite3.Connection, medium: str, key: int | str, now: datetime | None = None
) -> Found:
    """The About text stored for one thing, and whether asking the service is worth it."""
    cutoff = _cutoff(now or datetime.now(timezone.utc))
    if medium == "anime":
        return _anime(conn, int(key), cutoff)
    if medium == "book":
        return _book(conn, int(key), cutoff)
    if medium == "artist":
        return _artist_bio(conn, str(key), cutoff)
    if medium == "track":
        return _track(conn, int(key), cutoff)
    return Found()


# -- asking ----------------------------------------------------------------------------

ClientFactory = Callable[[list[str]], HttpClient]


def _anime_fetch(conn, profile_id, key, store, factory, now) -> None:
    cfg = credentials.mal(conn, profile_id, store)
    enrich.fetch_details_now(conn, factory([cfg.client_id]), cfg, int(key), now=now)


def _book_fetch(conn, profile_id, key, store, factory, now) -> None:
    from taste import runner  # local import: runner imports a lot, and a sheet may never fetch

    if not credentials.hardcover_connected(profile_id, store):
        raise ConfigError("connect your Hardcover account on the Settings page first.")
    clock = (lambda: now.timestamp()) if now else None
    tokens = runner.hardcover_tokens(profile_id, store, factory, clock)
    client = factory([tokens.access, tokens.refresh])
    hardcover.fetch_book_now(conn, client, tokens.access, int(key), now=now)


def _artist_fetch(conn, profile_id, name, store, factory, now) -> None:
    cfg = credentials.lastfm(conn, profile_id, store)
    client = factory([cfg.api_key])
    enrich.fetch_artist_info(conn, client, cfg, [name], now)


def _track_fetch(conn, profile_id, item_id, store, factory, now) -> None:
    names = track_names(conn, int(item_id))
    if names is None:
        return
    cfg = credentials.lastfm(conn, profile_id, store)
    client = factory([cfg.api_key])
    cutoff = _cutoff(now)
    key, artist, title = names
    row = conn.execute(
        "SELECT wiki, wiki_checked_at FROM stg_lastfm_track_info WHERE track_key = ?", (key,)
    ).fetchone()
    if row is None or _old(row["wiki_checked_at"], cutoff):
        enrich.fetch_track_wiki(conn, client, cfg, key, artist, title, now=now)
        row = conn.execute(
            "SELECT wiki FROM stg_lastfm_track_info WHERE track_key = ?", (key,)
        ).fetchone()
    if not (row and row["wiki"]):  # no description of its own: its artist's bio stands in
        enrich.fetch_artist_info(conn, client, cfg, [artist], now)


_FETCH = {
    "anime": _anime_fetch,
    "book": _book_fetch,
    "artist": _artist_fetch,
    "track": _track_fetch,
}


def fetch(
    conn: sqlite3.Connection,
    profile_id: str,
    medium: str,
    key: int | str,
    *,
    store: SecretStore | None = None,
    client_factory: ClientFactory | None = None,
    now: datetime | None = None,
) -> Found:
    """Ask the service for the text of one thing, save it, and return what is stored now.
    A missing key, an account that isn't connected, an unreachable service or an error
    answer are not raised: the result is then still `pending`. Anything else is a bug and
    propagates."""
    now = now or datetime.now(timezone.utc)
    if medium not in _FETCH:
        return cached(conn, medium, key, now)
    from taste import runner  # local import, as above

    store = store or SecretStore()
    factory = client_factory or runner._default_client
    # The sheet says so quietly; nothing was recorded, so a later open asks again.
    with (
        runner.closing_clients(factory) as make,
        contextlib.suppress(ConfigError, ApiError, SecretStoreError),
    ):
        _FETCH[medium](conn, profile_id, key, store, make, now)
    return cached(conn, medium, key, now)
