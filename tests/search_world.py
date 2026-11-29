"""A small made-up library for the search tests: a few anime, films, a show, books, and
artists with plays, written straight into a profile database (no sync, no network).

Titles are invented. Every name is chosen to test something: "Neon" matches a title
exactly, by prefix, and inside another title; "Cafe" has an accent in the data; one show
is adult; one was removed from the list; one book matches by its author.
"""

from __future__ import annotations

import json
import sqlite3

from taste import core, local_time, settings

NOW = "2026-10-01 12:00:00"
DAY = 86400
BASE_UNIX = 1_759_320_000  # 2025-10-01 12:00 UTC


def anime(
    conn: sqlite3.Connection,
    mal_id: int,
    title: str,
    *,
    en: str | None = None,
    ja: str | None = None,
    score: int = 0,
    mean: float | None = 7.5,
    status: str = "completed",
    nsfw: str = "white",
    year: int = 2019,
    removed: bool = False,
    synopsis: str | None = "A made-up story.",
) -> None:
    conn.execute(
        "INSERT INTO stg_mal_anime (mal_anime_id, title, title_en, title_ja, media_type, "
        "num_episodes, start_season_year, community_mean, num_scoring_users, main_picture_url, "
        "nsfw_rating, loaded_at, synopsis, start_date) "
        "VALUES (?, ?, ?, ?, 'tv', 12, ?, ?, 1000, ?, ?, ?, ?, '2019-04-05')",
        (
            mal_id,
            title,
            en,
            ja,
            year,
            mean,
            f"https://cdn.myanimelist.net/images/anime/{mal_id}.jpg",
            nsfw,
            NOW,
            synopsis,
        ),
    )
    conn.execute(
        "INSERT INTO stg_mal_list_entries (mal_anime_id, status, score, num_episodes_watched, "
        "is_rewatching, mal_updated_at, first_seen_at, last_seen_run_id, removed_at, "
        "start_date, finish_date) VALUES (?, ?, ?, 12, 0, ?, ?, 1, ?, '2024-01-02', '2024-02-03')",
        (mal_id, status, score or None, NOW, NOW, NOW if removed else None),
    )
    conn.execute(
        "INSERT INTO stg_mal_anime_genres (mal_anime_id, genre_id, genre_name) "
        "VALUES (?, 1, 'Drama')",
        (mal_id,),
    )


def tmdb(
    conn: sqlite3.Connection,
    kind: str,
    tmdb_id: int,
    title: str,
    rating: float,
    *,
    original: str | None = None,
    average: float = 7.4,
    overview: str | None = "A made-up plot.",
) -> None:
    conn.execute(
        "INSERT INTO stg_tmdb_account_ratings (media_type, tmdb_id, title, rating, rated_at, "
        "first_seen_at, last_seen_run_id) VALUES (?, ?, ?, ?, '2025-06-01 10:00:00', ?, 1)",
        (kind, tmdb_id, title, rating, NOW),
    )
    if kind == "movie":
        conn.execute(
            "INSERT INTO stg_tmdb_movies (tmdb_id, title, original_title, release_date, runtime, "
            "vote_average, vote_count, poster_path, genres_json, directors_json, fetched_at, "
            "overview) VALUES (?, ?, ?, '2020-05-05', 110, ?, 500, ?, '[\"Drama\"]', "
            '\'[{"name": "Ida Director"}]\', ?, ?)',
            (tmdb_id, title, original, average, f"/p{tmdb_id}.jpg", NOW, overview),
        )
    else:
        conn.execute(
            "INSERT INTO stg_tmdb_tv (tmdb_id, name, original_name, first_air_date, seasons, "
            "episodes, vote_average, vote_count, poster_path, genres_json, creators_json, "
            "fetched_at, overview) VALUES (?, ?, ?, '2018-03-03', 3, 30, ?, 300, ?, "
            '\'["Drama"]\', \'[{"name": "Ola Writer"}]\', ?, ?)',
            (tmdb_id, title, original, average, f"/p{tmdb_id}.jpg", NOW, overview),
        )


def book(
    conn: sqlite3.Connection,
    book_id: int,
    title: str,
    author: str,
    rating: float | None,
    *,
    status: int = 3,
    pages: int = 320,
) -> None:
    conn.execute(
        "INSERT INTO stg_hardcover_books (book_id, title, slug, pages, release_year, rating, "
        "ratings_count, image_url, authors_json, genres_json, updated_at, description) "
        "VALUES (?, ?, ?, ?, 2015, 4.1, 900, ?, ?, '[\"Fantasy\"]', ?, 'A made-up book.')",
        (
            book_id,
            title,
            f"book-{book_id}",
            pages,
            f"https://assets.hardcover.app/{book_id}.jpg",
            json.dumps([{"name": author}]),
            NOW,
        ),
    )
    conn.execute(
        "INSERT INTO stg_hardcover_user_books (user_book_id, book_id, status_id, rating, "
        "read_count, first_seen_at, last_seen_run_id) VALUES (?, ?, ?, ?, 1, ?, 1)",
        (book_id + 1000, book_id, status, rating, NOW),
    )
    conn.execute(
        "INSERT INTO stg_hardcover_reads (read_id, user_book_id, started_at, finished_at, "
        "first_seen_at, last_seen_run_id) VALUES (?, ?, '2025-01-01', '2025-01-20', ?, 1)",
        (book_id + 2000, book_id + 1000, NOW),
    )


def music(
    conn: sqlite3.Connection,
    artist: str,
    track: str,
    plays: int,
    *,
    album: str | None = None,
    cover: str | None = None,
    start: int = BASE_UNIX,
) -> int:
    """`plays` plays of one track, a day apart from `start`. Returns the track's item id."""
    key = f"{artist}|{track}".lower()
    item = core.upsert_item(
        conn,
        source="lastfm",
        id_type="lastfm_track_key",
        external_id=key,
        media_type="track",
        title=track,
    )
    creator = core.upsert_creator(
        conn, source="lastfm", id_type="lastfm_artist_key", external_id=artist.lower(), name=artist
    )
    core.set_item_creators(conn, item, "lastfm", "artist", [creator])
    if album:
        album_item = core.upsert_item(
            conn,
            source="lastfm",
            id_type="lastfm_album_key",
            external_id=f"{artist}|{album}".lower(),
            media_type="album",
            title=album,
        )
        core.set_item_creators(conn, album_item, "lastfm", "artist", [creator])
        core.link_items(conn, album_item, item, "appears_on", "lastfm")
        if cover:
            core.set_item_image(conn, album_item, "lastfm", "cover", cover)
    for n in range(plays):
        stamp = start + n * DAY
        core.upsert_event(
            conn,
            item_id=item,
            source="lastfm",
            event_type="play",
            occurred_at_utc="2025-10-01 12:00:00",
            occurred_at_unix=stamp,
            time_precision="exact",
            time_basis="source_timestamp",
            capture_scope="unknown",
            source_event_key=f"{key}|{stamp}",
        )
    return item


def seed(conn: sqlite3.Connection, *, include_nsfw: bool = False) -> None:
    settings.set_value(conn, "include_nsfw", include_nsfw)
    conn.execute(
        "INSERT INTO sync_runs (sync_run_id, source, mode, started_at, ended_at, status) "
        "VALUES (1, 'mal', 'full', ?, ?, 'success')",
        (NOW, NOW),
    )
    anime(conn, 100, "Neon Garden", en="Neon Garden", ja="ネオン庭園", score=9, mean=8.12)
    anime(conn, 101, "Kafe Orbit", en="Café Orbit", score=7)
    anime(conn, 102, "Neon Genesis Example", score=6)
    anime(conn, 103, "Garden of Neon", score=8)
    anime(conn, 104, "Velvet Hidden", score=8, nsfw="black")
    anime(conn, 105, "Plan Show", status="plan_to_watch", mean=None)
    anime(conn, 106, "Neon", score=5)
    anime(conn, 107, "Removed Neon Show", score=10, removed=True)
    tmdb(conn, "movie", 200, "Neon Frontier Film", 8.5, original="Résumé Frontière")
    tmdb(conn, "tv", 300, "Paper Series", 7.0, original="Papier")
    book(conn, 500, "The Garden Atlas", "Ada Example", 4.5)
    book(conn, 501, "Quiet Letters", "Zoë Example", None, status=1)
    music(
        conn,
        "Neon Ferry",
        "Signal 1",
        3,
        album="Harbor Lights",
        cover="https://lastfm.freetls.fastly.net/i/u/300x300/harbor.jpg",
    )
    music(conn, "Neon Ferry", "Static 2", 2, album="Harbor Lights")
    music(conn, "Beyoncé", "Hollow Parade", 2)
    music(conn, "Velvet Static", "Neon Lights", 1)
    local_time.refresh(conn)
