"""More like this: titles or artists similar to one, by the service's own links. No Qt.

For You's panel and a title's details sheet both offer it. It reads the similar links the
app already saves for suggestions (MAL's user recommendations, TMDB's recommendations,
Hardcover's similar books, Last.fm's similar artists), most similar first, and never runs
them through my rating model: the order is the service's, and each card shows the crowd's
score (or Last.fm's match) instead of a prediction. Only when one has no saved links, and
the service hasn't been asked about it in 30 days, does `find` ask once, with the same
request and rows as enrichment.

What I've already rated, finished, played, or put on a shelf stays out, as does anything
hidden with Not interested; Plan to Watch, watchlist, and Want to Read stay in, marked.
Adult anime are left out unless Include NSFW anime is on. A linked title with nothing
fetched to show (no details yet) is left out too.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from taste import credentials, enrich, settings
from taste.config import ConfigError
from taste.db import TIMESTAMP_FORMAT
from taste.http_client import ApiError, HttpClient
from taste.recommend import music
from taste.recommend.anime import MEDIA_LABELS
from taste.recommend.books import BOOK_URL
from taste.recommend.hidden import hidden_keys
from taste.recommend.model import Rec, about_text, short_count
from taste.recommend.screen import _runtime, is_anime
from taste.secrets_store import SecretStore, SecretStoreError
from taste.sources import hardcover, tmdb

# Each medium a seed can be, and the For You list its results show in.
LIST_KIND = {
    "anime": "anime",
    "film": "film",
    "tv": "tv",
    "book": "book",
    "artist": "music_discover",
}
MEDIA = tuple(LIST_KIND)
MOST = 50  # results shown at most
ASK_AGAIN_DAYS = enrich.REFRESH_DAYS
SERVICE = {
    "anime": "MyAnimeList",
    "film": "TMDB",
    "tv": "TMDB",
    "book": "Hardcover",
    "artist": "Last.fm",
}
NOUNS = {"anime": "shows", "film": "films", "tv": "shows", "book": "books", "artist": "artists"}
TMDB_KIND = {"film": "movie", "tv": "tv"}

ClientFactory = Callable[[list[str]], HttpClient]


@dataclass
class Result:
    """What More like this found for one seed."""

    medium: str
    key: str
    title: str
    recs: list[Rec] = field(default_factory=list)
    linked: int = 0  # similar links saved for the seed, before anything was left out
    asked: bool = False  # the service was asked this time
    unreachable: bool = False  # it was worth asking, but the service couldn't be asked

    @property
    def list_kind(self) -> str:
        return LIST_KIND[self.medium]


def medium_of(list_kind: str, rec: Rec) -> tuple[str, str] | None:
    """(medium, key) to look up for a pick in a For You list, or None when it has none."""
    if list_kind in ("music_discover", "music_rediscover"):
        return "artist", rec.title
    kind = rec.facts.get("list_kind", rec.kind) if list_kind == "everything" else list_kind
    if kind not in ("anime", "film", "tv", "book"):
        return None
    key = str(rec.facts.get("source_item_key", rec.item_key))
    return (kind, key) if key.isdigit() else None


# -- the saved links ---------------------------------------------------------------------


def _links(conn: sqlite3.Connection, medium: str, key: str) -> list[tuple[str, float, str]]:
    """(item key, strength, name as linked) for the seed, most similar first."""
    if medium == "anime":
        rows = conn.execute(
            "SELECT recommended_id, num_recommendations, recommended_title "
            "FROM stg_mal_anime_recommendations WHERE mal_anime_id = ? "
            "ORDER BY num_recommendations DESC, recommended_id",
            (int(key),),
        )
        return [(str(r[0]), float(r[1]), r[2]) for r in rows]
    if medium in TMDB_KIND:
        table = tmdb.RECOMMENDATION_TABLES[TMDB_KIND[medium]]
        rows = conn.execute(
            f"SELECT recommended_id, position, recommended_title FROM {table} "
            "WHERE tmdb_id = ? ORDER BY position, recommended_id",
            (int(key),),
        )
        return [(str(r[0]), float(r[1]), r[2]) for r in rows]
    if medium == "book":
        row = conn.execute(
            "SELECT similar_json FROM stg_hardcover_books WHERE book_id = ?", (int(key),)
        ).fetchone()
        try:
            ids = json.loads(row[0] or "[]") if row else []
        except ValueError:
            ids = []
        return [(str(i), float(n), "") for n, i in enumerate(ids) if isinstance(i, int)]
    rows = conn.execute(
        "SELECT similar_key, match, similar_name FROM stg_lastfm_similar_artists "
        "WHERE artist_key = ? ORDER BY match DESC, similar_key",
        (enrich.artist_key(key),),
    )
    return [(r[0], float(r[1]), r[2]) for r in rows]


def _asked_at(conn: sqlite3.Connection, medium: str, key: str) -> str | None:
    """When the service was last asked for the seed's links, or None for never."""
    if medium == "anime":
        sql, args = (
            "SELECT fetched_at FROM stg_mal_anime_details WHERE mal_anime_id = ?",
            (int(key),),
        )
    elif medium in TMDB_KIND:
        sql, args = (
            "SELECT fetched_at FROM stg_tmdb_fetches WHERE tmdb_id = ? AND method = ?",
            (int(key), tmdb.RECOMMENDATION_METHODS[TMDB_KIND[medium]]),
        )
    elif medium == "book":
        sql, args = "SELECT details_at FROM stg_hardcover_books WHERE book_id = ?", (int(key),)
    else:
        sql, args = (
            "SELECT fetched_at FROM stg_lastfm_artist_fetches WHERE artist_key = ? "
            "AND method = 'artist.getsimilar'",
            (enrich.artist_key(key),),
        )
    row = conn.execute(sql, args).fetchone()
    return row[0] if row and row[0] else None


def worth_asking(conn: sqlite3.Connection, medium: str, key: str, now: datetime) -> bool:
    """No saved links, and the service not asked about this one in ASK_AGAIN_DAYS."""
    if _links(conn, medium, key):
        return False
    asked = _asked_at(conn, medium, key)
    cutoff = (now - timedelta(days=ASK_AGAIN_DAYS)).strftime(TIMESTAMP_FORMAT)
    return asked is None or asked < cutoff


# -- the cards ---------------------------------------------------------------------------


def _anime(conn: sqlite3.Connection, links, seed: str) -> list[Rec]:
    include_nsfw = settings.get(conn, "include_nsfw")
    hidden = hidden_keys(conn, "anime")
    listed = dict(
        conn.execute(
            "SELECT mal_anime_id, status = 'plan_to_watch' AND score IS NULL "
            "FROM stg_mal_list_entries WHERE removed_at IS NULL"
        ).fetchall()
    )
    gone = {
        r[0]
        for r in conn.execute(
            "SELECT mal_anime_id FROM stg_mal_anime_details WHERE unavailable_at IS NOT NULL"
        )
    }
    recs = []
    for key, votes, _name in links:
        anime_id = int(key)
        if key in hidden or anime_id in gone or listed.get(anime_id) == 0:
            continue
        f = conn.execute(
            "SELECT * FROM stg_mal_anime WHERE mal_anime_id = ?", (anime_id,)
        ).fetchone()
        if f is None or (not include_nsfw and f["nsfw_rating"] == "black"):
            continue  # nothing fetched to show yet, or adult while those are hidden
        rec = Rec(
            kind="anime",
            item_key=key,
            title=f["title_en"] or f["title"],
            score=f["community_mean"],
            image_url=f["main_picture_url"],
            url=f"https://myanimelist.net/anime/{anime_id}",
        )
        parts = [MEDIA_LABELS.get(f["media_type"], f["media_type"] or "")]
        if f["start_season_year"]:
            parts.append(str(f["start_season_year"]))
        if f["num_episodes"]:
            episodes = f["num_episodes"]
            parts.append(f"{episodes} ep" if episodes == 1 else f"{episodes} eps")
        rec.subtitle = " · ".join(p for p in parts if p)
        rec.facts["mal_mean"] = f["community_mean"]
        rec.facts["about"] = about_text(f["synopsis"])
        rec.facts["popularity"] = [
            text
            for text in (
                f"{short_count(f['num_list_users'])} members on MAL" if f["num_list_users"] else "",
                f"#{f['popularity_rank']:,} most popular" if f["popularity_rank"] else "",
                f"#{f['score_rank']:,} by score" if f["score_rank"] else "",
            )
            if text
        ]
        who = int(votes)
        rec.reasons.append(
            f"1 person on MAL who liked {seed} says to watch it."
            if who == 1
            else f"{who} people on MAL who liked {seed} say to watch it."
        )
        if anime_id in listed:
            rec.badge = "On your Plan to Watch"
        recs.append(rec)
    return recs


def _screen(conn: sqlite3.Connection, medium: str, links, seed: str) -> list[Rec]:
    kind = TMDB_KIND[medium]
    table = "stg_tmdb_movies" if kind == "movie" else "stg_tmdb_tv"
    hidden = hidden_keys(conn, medium)
    rated = {
        r[0]
        for r in conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_ratings WHERE media_type = ? "
            "AND removed_at IS NULL",
            (kind,),
        )
    }
    watchlist = {
        r[0]
        for r in conn.execute(
            "SELECT tmdb_id FROM stg_tmdb_account_lists WHERE media_type = ? "
            "AND list_name = 'watchlist' AND removed_at IS NULL",
            (kind,),
        )
    }
    people = "directors_json" if kind == "movie" else "creators_json"
    recs = []
    for key, _position, name in links:
        tmdb_id = int(key)
        if key in hidden or tmdb_id in rated:
            continue
        row = conn.execute(f"SELECT * FROM {table} WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
        f = dict(row) if row else {}
        f["genres"] = [g for g in json.loads(f.get("genres_json") or "[]") if isinstance(g, str)]
        if is_anime(f):
            continue  # Japanese animation is the Anime list's, as in Films and TV
        title = (f.get("title") if kind == "movie" else f.get("name")) or name
        rec = Rec(
            kind=medium,
            item_key=key,
            title=title,
            score=f.get("vote_average"),
            image_url=tmdb.poster_url(f.get("poster_path")),
            url=tmdb.TITLE_URL[kind].format(tmdb_id),
        )
        released = f.get("release_date") if kind == "movie" else f.get("first_air_date")
        length = _runtime(f.get("runtime") if kind == "movie" else f.get("episode_run_time"))
        if kind == "tv" and length:
            length += " episodes"
        makers = [p.get("name") for p in json.loads(f.get(people) or "[]") if isinstance(p, dict)]
        parts = [(released or "")[:4], length, next((m for m in makers if m), "")]
        rec.subtitle = " · ".join(p for p in parts if p)
        rec.facts["tmdb_mean"] = f.get("vote_average")
        rec.facts["about"] = about_text(f.get("overview"))
        rec.facts["popularity"] = (
            [f"{short_count(f['vote_count'])} votes on TMDB"] if f.get("vote_count") else []
        )
        rec.reasons.append(f"TMDB says people who liked {seed} might like it too.")
        if tmdb_id in watchlist:
            rec.badge = "On your watchlist"
        recs.append(rec)
    return recs


def _books(conn: sqlite3.Connection, links, seed: str) -> list[Rec]:
    hidden = hidden_keys(conn, "book")
    shelf = dict(
        conn.execute(
            # A book I rated is read, whatever shelf it is still on (0 is no shelf to suggest).
            "SELECT book_id, CASE WHEN rating IS NULL THEN status_id ELSE 0 END "
            "FROM stg_hardcover_user_books WHERE removed_at IS NULL"
        ).fetchall()
    )
    recs = []
    for key, _position, _name in links:
        book_id = int(key)
        if key in hidden or shelf.get(book_id, 1) != 1:
            continue
        f = conn.execute(
            "SELECT * FROM stg_hardcover_books WHERE book_id = ?", (book_id,)
        ).fetchone()
        if f is None or f["unavailable_at"]:
            continue  # no title to show yet, or gone from Hardcover
        authors = [
            a.get("name") for a in json.loads(f["authors_json"] or "[]") if isinstance(a, dict)
        ]
        rec = Rec(
            kind="book",
            item_key=key,
            title=f["title"],
            score=f["rating"],
            image_url=f["image_url"],
            url=BOOK_URL.format(quote(f["slug"], safe="")) if f["slug"] else None,
        )
        parts = [next((a for a in authors if a), ""), str(f["release_year"] or ""),
                 f"{f['pages']:,} pages" if f["pages"] else ""]  # fmt: skip
        rec.subtitle = " · ".join(p for p in parts if p)
        rec.facts["hardcover_mean"] = f["rating"]
        rec.facts["about"] = about_text(f["description"])
        rec.facts["popularity"] = [
            text
            for text in (
                f"{short_count(f['users_count'])} readers on Hardcover" if f["users_count"] else "",
                f"{short_count(f['ratings_count'])} ratings" if f["ratings_count"] else "",
            )
            if text
        ]
        rec.reasons.append(f"Hardcover says it's a lot like {seed}.")
        if book_id in shelf:
            rec.badge = "On your Want to Read"
        recs.append(rec)
    return recs


def _artists(conn: sqlite3.Connection, links, seed: str, now: datetime) -> list[Rec]:
    hidden = hidden_keys(conn, "artist")
    played = set(enrich.artist_weights(conn, int(now.timestamp()), days=36500))
    recs = []
    for key, match, name in links:
        if key in hidden or key in played:
            continue
        rec = Rec(
            kind="artist",
            item_key=key,
            title=name,
            score=round(match, 3),
            image_url=music.artist_picture(conn, name),
            url=music.lastfm_artist_url(name),
        )
        rec.facts["best_match"] = round(min(match, 1.0), 3)
        rec.reasons.append(f"Last.fm says it sounds {min(match, 1.0):.0%} like {seed}.")
        music._add_artist_info(conn, rec)
        recs.append(music._with_fallback(conn, rec))
    return recs


def build(
    conn: sqlite3.Connection, medium: str, key: str, title: str, now: datetime | None = None
) -> Result:
    """The saved links for one seed, as cards, most similar first. No network."""
    now = now or datetime.now(timezone.utc)
    links = [link for link in _links(conn, medium, key) if link[0] != key]
    if medium == "anime":
        recs = _anime(conn, links, title)
    elif medium in TMDB_KIND:
        recs = _screen(conn, medium, links, title)
    elif medium == "book":
        recs = _books(conn, links, title)
    else:
        seed_key = enrich.artist_key(key)
        recs = _artists(conn, [link for link in links if link[0] != seed_key], title, now)
    for rec in recs[:MOST]:
        rec.facts["like"] = {"seed": title, "medium": medium}
    return Result(medium, key, title, recs[:MOST], linked=len(links))


# -- asking ------------------------------------------------------------------------------


def _ask(conn, profile_id, medium, key, store, factory, now) -> None:
    if medium == "anime":
        cfg = credentials.mal(conn, profile_id, store)
        enrich.fetch_details_now(conn, factory([cfg.client_id]), cfg, int(key), now=now)
    elif medium in TMDB_KIND:
        if not credentials.tmdb_connected(profile_id, store):
            raise ConfigError("connect your TMDB account on the Settings page first.")
        cfg = credentials.tmdb(conn, profile_id, store)
        tmdb.fetch_recommendations_now(
            conn, factory([cfg.read_token]), cfg, TMDB_KIND[medium], int(key), now=now
        )
    elif medium == "book":
        from taste import runner  # local import: runner imports a lot

        if not credentials.hardcover_connected(profile_id, store):
            raise ConfigError("connect your Hardcover account on the Settings page first.")
        clock = (lambda: now.timestamp()) if now else None
        tokens = runner.hardcover_tokens(profile_id, store, factory, clock)
        client = factory([tokens.access, tokens.refresh])
        hardcover.fetch_similar_now(conn, client, tokens.access, int(key), now=now)
    else:
        cfg = credentials.lastfm(conn, profile_id, store)
        enrich.fetch_similar_now(conn, factory([cfg.api_key]), cfg, key, now=now)


def find(
    conn: sqlite3.Connection,
    profile_id: str,
    medium: str,
    key: str,
    title: str,
    *,
    store: SecretStore | None = None,
    client_factory: ClientFactory | None = None,
    now: datetime | None = None,
    fetch: bool = True,
) -> Result:
    """More like one title or artist. Asks the service once when nothing is saved for it
    (see worth_asking). A missing key, an account not connected, or a service that can't be
    reached is not raised: the result says `unreachable` and uses what is saved."""
    if medium not in LIST_KIND:
        raise ValueError(f"no More like this for {medium!r}")
    now = now or datetime.now(timezone.utc)
    asked = unreachable = False
    if fetch and worth_asking(conn, medium, key, now):
        from taste import runner  # local import, as above

        store = store or SecretStore()
        factory = client_factory or runner._default_client
        unreachable = True
        with (
            runner.closing_clients(factory) as make,
            contextlib.suppress(ConfigError, ApiError, SecretStoreError),
        ):
            _ask(conn, profile_id, medium, key, store, make, now)
            asked, unreachable = True, False
    result = build(conn, medium, key, title, now)
    result.asked, result.unreachable = asked, unreachable
    return result


def note(result: Result) -> str:
    """The line above the results: what they are, and why there are none when so."""
    service = SERVICE[result.medium]
    noun = NOUNS[result.medium]
    if result.recs:
        count = len(result.recs)
        what = noun if count != 1 else noun[:-1]
        text = f"{count} {what} {service} links to {result.title}, most similar first."
    elif result.linked:
        text = (
            f"Everything {service} links to {result.title} is already in your library, "
            "hidden, or not looked up yet."
        )
    elif result.unreachable:
        text = f"Couldn't ask {service} about {result.title} just now. Try again in a moment."
    else:
        text = f"{service} has nothing linked to {result.title} yet."
    if result.recs and result.unreachable:
        text += f" Couldn't reach {service} just now, so this is what's saved."
    return text
