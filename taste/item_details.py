"""What the search pop-up shows about one result: a title, a book, an artist, a track. No Qt.

`describe` reads one thing from the library into a `Card` of plain text: a picture, a
heading, labeled facts (my score against the crowd's, dates, status), the synopsis or bio
where one is cached, lists (an artist's top tracks and albums, as taste.details rows), and
a link to the service it came from. Adult anime come back as None while "Include NSFW
anime" is off, so a window can never be opened on one by a stale result.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from urllib.parse import quote, quote_plus
from zoneinfo import ZoneInfo

from taste import about, activity, details, screenstats, settings
from taste.recommend.model import about_text
from taste.search import ANIME_STATUS, BOOK_STATUS
from taste.sources import tmdb

BOOK_URL = "https://hardcover.app/books/{}"
ANIME_URL = "https://myanimelist.net/anime/{}"
ARTIST_URL = "https://www.last.fm/music/{}"
TOP_TRACKS = 8
TOP_ALBUMS = 6
MEDIA_WORDS = {
    "tv": "TV",
    "movie": "Movie",
    "ova": "OVA",
    "ona": "ONA",
    "special": "Special",
    "tv_special": "TV special",
    "music": "Music",
    "cm": "CM",
    "pv": "PV",
}


@dataclass(frozen=True)
class Section:
    title: str
    rows: list[details.Row]


@dataclass(frozen=True)
class Card:
    medium: str  # anime, film, tv, book, artist, track (picks the accent color)
    title: str
    subtitle: str  # "Anime · TV · 2019"
    art: str | None
    facts: list[tuple[str, str]]  # ("My score", "9 of 10")
    about: str = ""
    about_title: str = "About"  # "About the artist" when a track shows its artist's bio
    about_missing: str = ""  # the quiet line for when there is no text to show
    about_fetch: bool = False  # no text yet, and the service is worth asking (taste.about)
    sections: list[Section] = field(default_factory=list)
    link: str | None = None
    link_label: str = ""
    note: str = ""


def _joined(*parts: str | None, sep: str = " · ") -> str:
    return sep.join(p for p in parts if p)


def _day(text: str | None) -> str:
    return (text or "")[:10]


def _names(json_text: str | None, key: str | None = None) -> list[str]:
    try:
        found = json.loads(json_text or "[]")
    except ValueError:
        return []
    if not isinstance(found, list):
        return []
    names = [(f.get(key) if isinstance(f, dict) else f) for f in found]
    return [n for n in names if isinstance(n, str) and n]


def _facts(*pairs: tuple[str, str | None]) -> list[tuple[str, str]]:
    return [(label, value) for label, value in pairs if value]


def describe(conn: sqlite3.Connection, medium: str, key: int | str) -> Card | None:
    """The card for one search result, or None when it is gone (removed from my list, the
    profile re-synced) or may not be shown."""
    reader = {
        "anime": _anime,
        "film": lambda c, k: _screen(c, "movie", k),
        "tv": lambda c, k: _screen(c, "tv", k),
        "book": _book,
        "artist": _artist,
        "track": _track,
    }.get(medium)
    return reader(conn, key) if reader else None


def _about(conn: sqlite3.Connection, medium: str, key: int | str) -> dict:
    """The Card fields for the About block of an anime, book, artist, or track: the stored
    text, or whether to ask the service for it, and the line to show when it has none."""
    found = about.cached(conn, medium, key)
    return {
        "about": found.text,
        "about_title": found.title,
        "about_missing": about.NOTHING[medium],
        "about_fetch": found.pending,
    }


# ---------------------------------------------------------------------------


def _anime(conn: sqlite3.Connection, mal_id: int) -> Card | None:
    row = conn.execute(
        "SELECT a.title, a.title_en, a.media_type, a.num_episodes, a.start_season_year, "
        "a.community_mean, a.num_scoring_users, a.main_picture_url, a.nsfw_rating, "
        "l.status, l.score, l.num_episodes_watched, l.start_date, l.finish_date "
        "FROM stg_mal_list_entries l JOIN stg_mal_anime a ON a.mal_anime_id = l.mal_anime_id "
        "WHERE l.mal_anime_id = ? AND l.removed_at IS NULL",
        (mal_id,),
    ).fetchone()
    if row is None:
        return None
    adult = row["nsfw_rating"] == "black"
    if adult and activity.hide_nsfw(conn):
        return None
    genres = [
        r[0]
        for r in conn.execute(
            "SELECT genre_name FROM stg_mal_anime_genres WHERE mal_anime_id = ? ORDER BY 1",
            (mal_id,),
        )
    ]
    studios = [
        r[0]
        for r in conn.execute(
            "SELECT studio_name FROM stg_mal_anime_studios WHERE mal_anime_id = ? ORDER BY 1",
            (mal_id,),
        )
    ]
    episodes = row["num_episodes"]
    watched = row["num_episodes_watched"]
    mean = row["community_mean"]
    raters = row["num_scoring_users"]
    return Card(
        medium="anime",
        title=row["title_en"] or row["title"],
        subtitle=_joined(
            "Anime",
            MEDIA_WORDS.get(row["media_type"] or "", (row["media_type"] or "").upper()),
            str(row["start_season_year"] or ""),
        ),
        art=None if adult else row["main_picture_url"],
        facts=_facts(
            ("My score", f"{row['score']} of 10" if row["score"] else "Not scored"),
            (
                "MAL average",
                _joined(f"{mean:.2f}", f"{raters:,} scores" if raters else None, sep=" from ")
                if mean
                else None,
            ),
            ("Status", ANIME_STATUS.get(row["status"], str(row["status"]))),
            ("Episodes", f"{watched} of {episodes}" if episodes else str(watched)),
            ("Started", row["start_date"]),
            ("Finished", row["finish_date"]),
            ("Genres", ", ".join(genres)),
            ("Studio", ", ".join(studios)),
        ),
        **_about(conn, "anime", mal_id),
        link=ANIME_URL.format(mal_id),
        link_label="Open on MyAnimeList",
    )


def _screen(conn: sqlite3.Connection, kind: str, tmdb_id: int) -> Card | None:
    mine = conn.execute(
        "SELECT rating, rated_at, title FROM stg_tmdb_account_ratings WHERE media_type = ? "
        "AND tmdb_id = ? AND season = 0 AND episode = 0 AND removed_at IS NULL",
        (kind, tmdb_id),
    ).fetchone()
    if mine is None:
        return None
    zone = ZoneInfo(settings.get(conn, "timezone"))
    rated = screenstats._local_day(mine["rated_at"], zone)
    if kind == "movie":
        row = conn.execute("SELECT * FROM stg_tmdb_movies WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM stg_tmdb_tv WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
    detail = dict(row) if row else {}
    title = detail.get("title" if kind == "movie" else "name") or mine["title"]
    average, votes = detail.get("vote_average"), detail.get("vote_count")
    year = _day(detail.get("release_date" if kind == "movie" else "first_air_date"))[:4]
    if kind == "movie":
        minutes = detail.get("runtime")
        subtitle = _joined("Film", year, f"{minutes} min" if minutes else None)
        people = ("Directed by", _names(detail.get("directors_json"), "name"))
        extra = []
    else:
        seasons, episodes = detail.get("seasons"), detail.get("episodes")
        subtitle = _joined(
            "TV show",
            year,
            f"{seasons} {'season' if seasons == 1 else 'seasons'}" if seasons else None,
        )
        people = ("Created by", _names(detail.get("creators_json"), "name"))
        extra = [("Episodes", str(episodes) if episodes else None)]
    medium_key = kind if kind == "tv" else "film"
    return Card(
        medium=medium_key,
        title=title,
        subtitle=subtitle,
        art=tmdb.poster_url(detail.get("poster_path")),
        facts=_facts(
            ("My rating", f"{mine['rating']:g} of 10"),
            (
                "TMDB average",
                _joined(f"{average:.1f}", f"{votes:,} votes" if votes else None, sep=" from ")
                if average
                else None,
            ),
            ("Rated on", rated),
            *extra,
            (people[0], ", ".join(people[1])),
            ("Genres", ", ".join(_names(detail.get("genres_json")))),
        ),
        about=about_text(detail.get("overview")),
        about_missing=about.NOTHING[medium_key],
        link=tmdb.TITLE_URL[kind].format(tmdb_id),
        link_label="Open on TMDB",
    )


def _book(conn: sqlite3.Connection, book_id: int) -> Card | None:
    row = conn.execute(
        "SELECT ub.user_book_id, ub.status_id, ub.rating, ub.edition_pages, b.title, b.slug, "
        "b.pages, b.release_year, b.rating AS average, b.ratings_count, b.image_url, "
        "b.authors_json, b.genres_json "
        "FROM stg_hardcover_user_books ub JOIN stg_hardcover_books b ON b.book_id = ub.book_id "
        "WHERE b.book_id = ? AND ub.removed_at IS NULL ORDER BY ub.user_book_id DESC LIMIT 1",
        (book_id,),
    ).fetchone()
    if row is None:
        return None
    reads = conn.execute(
        "SELECT started_at, finished_at FROM stg_hardcover_reads "
        "WHERE user_book_id = ? AND removed_at IS NULL ORDER BY COALESCE(finished_at, started_at)",
        (row["user_book_id"],),
    ).fetchall()
    started = [_day(r["started_at"]) for r in reads if r["started_at"]]
    finished = [_day(r["finished_at"]) for r in reads if r["finished_at"]]
    pages = row["edition_pages"] or row["pages"]
    average, count = row["average"], row["ratings_count"]
    authors = _names(row["authors_json"], "name")
    return Card(
        medium="book",
        title=row["title"],
        subtitle=_joined("Book", str(row["release_year"] or "")),
        art=row["image_url"],
        facts=_facts(
            ("My rating", f"{row['rating']:g}★" if row["rating"] else "Not rated"),
            (
                "Hardcover average",
                _joined(f"{average:.2f}", f"{count:,} ratings" if count else None, sep=" from ")
                if average
                else None,
            ),
            ("Status", BOOK_STATUS.get(row["status_id"], "")),
            ("Started", ", ".join(started)),
            ("Finished", ", ".join(finished)),
            ("Authors", ", ".join(authors)),
            ("Pages", f"{pages:,}" if pages else None),
            ("Genres", ", ".join(_names(row["genres_json"]))),
        ),
        **_about(conn, "book", book_id),
        link=BOOK_URL.format(quote(row["slug"], safe="")) if row["slug"] else None,
        link_label="Open on Hardcover" if row["slug"] else "",
    )


# -- music -------------------------------------------------------------------------------


def _plays_text(n: int) -> str:
    return details.plural(n, "play")


# One artist's tracks with their plays. The CROSS JOINs fix the order: the artist's name (no
# index on it, but a few thousand creators), then their tracks, then those tracks' plays. Left
# to choose, SQLite started from every Last.fm play (it can't narrow them to one artist) and
# a sheet on 150,000 plays took 1 s instead of a few ms (measured 2026-11-28).
ARTIST_TRACKS_SQL = (
    "SELECT e.item_id, i.title, COUNT(*), MIN(l.local_date), MAX(l.local_date) "
    "FROM core_creators c "
    "CROSS JOIN core_item_creators ic ON ic.creator_id = c.creator_id AND ic.role = 'artist' "
    "AND ic.source = 'lastfm' "
    "CROSS JOIN core_behavior_events e ON e.item_id = ic.item_id AND e.source = 'lastfm' "
    "AND e.event_type = 'play' "
    "CROSS JOIN core_event_local_times l ON l.event_id = e.event_id "
    "CROSS JOIN core_items i ON i.item_id = e.item_id "
    "WHERE c.name = ? GROUP BY e.item_id, i.title"
)


def _artist(conn: sqlite3.Connection, name: str) -> Card | None:
    per_track = {
        item: (title, n, first, last)
        for item, title, n, first, last in conn.execute(ARTIST_TRACKS_SQL, (name,))
    }
    if not per_track:
        return None
    plays = sum(t[1] for t in per_track.values())
    ids = sorted(per_track)
    covers = details.track_covers(conn, ids)
    albums: dict[int, list] = {}  # album id: [title, plays, cover]
    for at in range(0, len(ids), 500):
        chunk = ids[at : at + 500]
        for child, album, title, cover in conn.execute(
            "SELECT ln.child_item_id, al.item_id, al.title, img.url FROM core_item_links ln "
            "JOIN core_items al ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
            "LEFT JOIN core_item_images img ON img.item_id = al.item_id AND img.kind = 'cover' "
            f"WHERE ln.link_type = 'appears_on' AND ln.child_item_id IN ({details._marks(chunk)})",
            chunk,
        ):
            found = albums.setdefault(album, [title, 0, cover])
            found[1] += per_track[child][1]
    ranked_tracks = sorted(per_track.items(), key=lambda kv: (-kv[1][1], kv[1][0], kv[0]))
    ranked_albums = sorted(albums.items(), key=lambda kv: (-kv[1][1], kv[1][0], kv[0]))
    picture = next((a[2] for _, a in ranked_albums if a[2]), None)
    sections = [
        Section(
            "Top tracks",
            [
                details.Row(
                    title, "", _plays_text(n), covers.get(item), n, medium="track", key=item
                )
                for item, (title, n, _f, _l) in ranked_tracks[:TOP_TRACKS]
            ],
        )
    ]
    if ranked_albums:
        sections.append(
            Section(
                "Top albums",
                [
                    details.Row(title, "", _plays_text(n), cover, n)
                    for _, (title, n, cover) in ranked_albums[:TOP_ALBUMS]
                ],
            )
        )
    return Card(
        medium="artist",
        title=name,
        subtitle="Artist",
        art=picture,
        facts=_facts(
            ("Plays", f"{plays:,}"),
            ("Tracks played", f"{len(per_track):,}"),
            ("First played", min(t[2] for t in per_track.values())),
            ("Last played", max(t[3] for t in per_track.values())),
        ),
        **_about(conn, "artist", name),
        sections=sections,
        link=ARTIST_URL.format(quote_plus(name)),
        link_label="Open on Last.fm",
        note=f"Last.fm: {settings.lastfm_scope_note(conn)}",
    )


def _track(conn: sqlite3.Connection, item_id: int) -> Card | None:
    row = conn.execute(
        "SELECT i.title, COUNT(*), MIN(l.local_date), MAX(l.local_date) "
        "FROM core_items i JOIN core_behavior_events e ON e.item_id = i.item_id "
        "AND e.source = 'lastfm' AND e.event_type = 'play' "
        "JOIN core_event_local_times l ON l.event_id = e.event_id "
        "WHERE i.item_id = ? GROUP BY i.item_id, i.title",
        (item_id,),
    ).fetchone()
    if row is None:
        return None
    artists = details.track_artists(conn, [item_id]).get(item_id, "")
    albums = [
        r[0]
        for r in conn.execute(
            "SELECT al.title FROM core_item_links ln JOIN core_items al "
            "ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
            "WHERE ln.link_type = 'appears_on' AND ln.child_item_id = ? ORDER BY al.item_id",
            (item_id,),
        )
    ]
    return Card(
        medium="track",
        title=row[0],
        subtitle="Track",
        art=details.track_covers(conn, [item_id]).get(item_id),
        facts=_facts(
            ("Artist", artists),
            ("Album", ", ".join(albums)),
            ("Plays", f"{row[1]:,}"),
            ("First played", row[2]),
            ("Last played", row[3]),
        ),
        **_about(conn, "track", item_id),
        note=f"Last.fm: {settings.lastfm_scope_note(conn)}",
    )
