"""Search over my library: anime, films, TV, books, artists, and tracks. No Qt.

An `Index` is read once per profile load (and again after a sync or a change to a setting
that decides what shows) and then searched from memory on every keystroke, so a typed
query never waits on the database. Matching ignores case, accents, and punctuation
("cafe" finds "Café", "re zero" finds "Re:Zero"), and covers the names a title goes by
(English and original), a book's authors, and an artist's name. Results come grouped by
medium and ranked by how well the name matches (exact, then a prefix, then anywhere in
it), then by how much I engaged with it (my score, my plays).

Adult anime (MAL's nsfw "black") are in the index so counts elsewhere never change, but
`search` leaves them out unless it is told "Include NSFW anime" is on: they are never
named or pictured while it's off.
"""

from __future__ import annotations

import heapq
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import NamedTuple

from taste import details
from taste.sources import tmdb

MEDIA = ("anime", "film", "tv", "book", "artist", "track")
LABELS = {
    "anime": "Anime",
    "film": "Films",
    "tv": "TV",
    "book": "Books",
    "artist": "Artists",
    "track": "Tracks",
}
GROUP_LIMIT = 5  # results shown per medium when the drop-down first opens
GROUP_PAGE = 15  # "Show more" reveals this many more of a medium
GROUP_FETCH = 60  # the best matches kept per medium, so "Show more" never searches again

ANIME_STATUS = {
    "completed": "Completed",
    "watching": "Watching",
    "plan_to_watch": "Plan to watch",
    "on_hold": "On hold",
    "dropped": "Dropped",
}
BOOK_STATUS = {
    1: "Want to read",
    2: "Reading",
    3: "Read",
    4: "Paused",
    5: "Did not finish",
    6: "Ignored",
}

_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


def fold(text: str | None) -> str:
    """Lower case, accents removed, anything but letters and digits turned into a single
    space: the form both the names and what I type are compared in."""
    if not text:
        return ""
    if text.isascii():
        return _NOT_ALNUM.sub(" ", text.lower()).strip()
    plain = (
        ch for ch in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(ch)
    )
    return " ".join("".join(ch if ch.isalnum() else " " for ch in plain).split())


@dataclass(frozen=True)
class Hit:
    medium: str
    key: int | str  # what item_details.describe needs: a MAL, TMDB, or Hardcover id, a name
    title: str
    line: str  # "You 8 · MAL 8.1", "310 plays"
    art: str | None


@dataclass(frozen=True)
class Group:
    medium: str
    label: str
    hits: list[Hit]  # the best `limit` matches
    total: int  # every match, so the list can say "and 12 more"


class _Entry(NamedTuple):
    blob: str  # the folded names, one per line: one substring test rules most entries out
    names: tuple[str, ...]
    engagement: float
    adult: bool
    hit: Hit


class Index:
    def __init__(self, entries: dict[str, list[_Entry]]) -> None:
        self.entries = entries

    def size(self) -> int:
        return sum(len(found) for found in self.entries.values())

    def search(
        self, text: str, *, include_nsfw: bool = False, limit: int = GROUP_LIMIT
    ) -> list[Group]:
        query = fold(text)
        if not query:
            return []
        groups: list[tuple[int, int, Group]] = []
        for order, medium in enumerate(MEDIA):
            entries = self.entries.get(medium, ())
            ranked = []
            for at, entry in enumerate(entries):
                if query not in entry.blob or (entry.adult and not include_nsfw):
                    continue
                tier = 2  # somewhere inside a name
                for name in entry.names:
                    if name == query:
                        tier = 0
                        break
                    if tier == 2 and name.startswith(query):
                        tier = 1
                ranked.append((tier, -entry.engagement, entry.names[0], at))
            if not ranked:
                continue
            best = heapq.nsmallest(limit, ranked)
            group = Group(medium, LABELS[medium], [entries[at].hit for *_, at in best], len(ranked))
            groups.append((best[0][0], order, group))
        groups.sort(key=lambda g: g[:2])
        return [group for *_, group in groups]


def search(
    conn: sqlite3.Connection, text: str, *, include_nsfw: bool = False, limit: int = GROUP_LIMIT
) -> list[Group]:
    """One search without keeping the index: it is built, used, and dropped."""
    return build(conn).search(text, include_nsfw=include_nsfw, limit=limit)


# ---------------------------------------------------------------------------
# Reading the library
# ---------------------------------------------------------------------------


def _rows(conn: sqlite3.Connection, sql: str) -> list[tuple]:
    """Plain tuples whatever the connection's row factory: a sqlite3.Row per row of tens
    of thousands of plays is a good part of the time."""
    cursor = conn.cursor()
    cursor.row_factory = None
    return cursor.execute(sql).fetchall()


UNTITLED = "Untitled"


def shown_title(title: str | None, others: list[str | None] | tuple = ()) -> str:
    """The name a result is listed by: its title, else the first other name it goes by
    (the original title, say), else "Untitled". A result is never a blank row."""
    for name in (title, *others):
        if isinstance(name, str) and name.strip():
            return name.strip()
    return UNTITLED


def _entry(
    medium: str,
    key: int | str,
    title: str,
    names: list[str | None],
    line: str,
    art: str | None,
    engagement: float = 0.0,
    adult: bool = False,
) -> _Entry:
    shown = shown_title(title, names)
    folded = tuple(dict.fromkeys(n for n in (fold(name) for name in [title, *names]) if n))
    if not folded:
        folded = (fold(shown) or "?",)
    return _Entry("\n".join(folded), folded, engagement, adult, Hit(medium, key, shown, line, art))


def _joined(*parts: str | None) -> str:
    return " · ".join(p for p in parts if p)


def _anime(conn: sqlite3.Connection) -> list[_Entry]:
    found = []
    for mal_id, title, en, ja, synonyms, mean, picture, nsfw, status, score in _rows(
        conn,
        "SELECT a.mal_anime_id, a.title, a.title_en, a.title_ja, a.synonyms_json, "
        "a.community_mean, a.main_picture_url, a.nsfw_rating, l.status, l.score "
        "FROM stg_mal_list_entries l JOIN stg_mal_anime a ON a.mal_anime_id = l.mal_anime_id "
        "WHERE l.removed_at IS NULL",
    ):
        try:
            others = json.loads(synonyms) if synonyms else []
        except ValueError:
            others = []
        if not isinstance(others, list):
            others = []
        line = _joined(
            f"You {score}" if score else ANIME_STATUS.get(status, str(status).replace("_", " ")),
            f"MAL {mean:.1f}" if mean else None,
        )
        adult = nsfw == "black"
        found.append(
            _entry(
                "anime",
                mal_id,
                en or title,
                [title, ja, *[o for o in others if isinstance(o, str)]],
                line,
                None if adult else picture,
                float(score or 0),
                adult,
            )
        )
    return found


def _screen(conn: sqlite3.Connection) -> tuple[list[_Entry], list[_Entry]]:
    films, shows = [], []
    for kind, tmdb_id, mine, title, *others in _rows(
        conn,
        "SELECT a.media_type, a.tmdb_id, a.rating, a.title, m.title, m.original_title, "
        "m.vote_average, m.poster_path, t.name, t.original_name, t.vote_average, "
        "t.poster_path FROM stg_tmdb_account_ratings a "
        "LEFT JOIN stg_tmdb_movies m ON a.media_type = 'movie' AND m.tmdb_id = a.tmdb_id "
        "LEFT JOIN stg_tmdb_tv t ON a.media_type = 'tv' AND t.tmdb_id = a.tmdb_id "
        "WHERE a.removed_at IS NULL AND a.season = 0 AND a.episode = 0",
    ):
        name, original, average, poster = others[:4] if kind == "movie" else others[4:]
        entry = _entry(
            "film" if kind == "movie" else "tv",
            tmdb_id,
            name or title,
            [title, original],
            _joined(f"You {mine:g}", f"TMDB {average:.1f}" if average else None),
            tmdb.poster_url(poster),
            float(mine),
        )
        (films if kind == "movie" else shows).append(entry)
    return films, shows


def _books(conn: sqlite3.Connection) -> list[_Entry]:
    found = []
    for book_id, title, authors_json, picture, average, status, mine in _rows(
        conn,
        "SELECT b.book_id, b.title, b.authors_json, b.image_url, b.rating, ub.status_id, "
        "ub.rating FROM stg_hardcover_user_books ub "
        "JOIN stg_hardcover_books b ON b.book_id = ub.book_id WHERE ub.removed_at IS NULL",
    ):
        try:
            parsed = json.loads(authors_json or "[]")
        except ValueError:
            parsed = []
        listed = parsed if isinstance(parsed, list) else []
        authors = [a.get("name") for a in listed if isinstance(a, dict) and a.get("name")]
        line = _joined(
            ", ".join(authors[:2]),
            f"You {mine:g}★" if mine else BOOK_STATUS.get(status, ""),
            f"Hardcover {average:.1f}" if average else None,
        )
        found.append(_entry("book", book_id, title, authors, line, picture, (mine or 0) * 2.0))
    return found


def _music(conn: sqlite3.Connection) -> tuple[list[_Entry], list[_Entry]]:
    from taste import musicstats  # local import: musicstats imports charts, which is large

    per_track = {
        item: (title, n)
        for item, title, n in _rows(
            conn,
            "SELECT e.item_id, i.title, COUNT(*) FROM core_behavior_events e "
            "JOIN core_items i ON i.item_id = e.item_id "
            "WHERE e.source = 'lastfm' AND e.event_type = 'play' GROUP BY e.item_id, i.title",
        )
    }
    artists_of: dict[int, list[str]] = {}
    for item, _creator, name in _rows(conn, musicstats.ARTISTS_SQL):
        artists_of.setdefault(item, []).append(name)
    per_artist: dict[str, int] = {}
    for item, (_title, n) in per_track.items():
        for name in set(artists_of.get(item, ())):
            per_artist[name] = per_artist.get(name, 0) + n
    # A track's cover is the lowest album id that has one (details.track_covers); an
    # artist's picture is the cover of their most played album.
    track_cover: dict[int, tuple[int, str]] = {}
    album_plays: dict[tuple[str, int], int] = {}
    album_cover: dict[int, str] = {}
    for child, album, _title, artist, cover in _rows(conn, musicstats.ALBUMS_SQL):
        if child not in per_track:
            continue
        album_plays[artist, album] = album_plays.get((artist, album), 0) + per_track[child][1]
        if cover:
            album_cover[album] = cover
            if child not in track_cover or album < track_cover[child][0]:
                track_cover[child] = (album, cover)
    best_album: dict[str, tuple[int, int]] = {}  # artist: (plays, -album id)
    for (artist, album), n in album_plays.items():
        if album in album_cover and (artist not in best_album or (n, -album) > best_album[artist]):
            best_album[artist] = (n, -album)
    artists = [
        _entry(
            "artist",
            name,
            name,
            [],
            details.plural(n, "play"),
            album_cover.get(-best_album[name][1]) if name in best_album else None,
            float(n),
        )
        for name, n in per_artist.items()
    ]
    tracks = []
    for item, (title, n) in per_track.items():
        by = ", ".join(sorted(set(artists_of.get(item, ()))))
        cover = track_cover.get(item)
        tracks.append(
            _entry(
                "track",
                item,
                title,
                [],
                _joined(by, details.plural(n, "play")),
                cover[1] if cover else None,
                float(n),
            )
        )
    return artists, tracks


def build(conn: sqlite3.Connection) -> Index:
    """Read every title, book, artist, and track once. A profile that has none of a
    source (no TMDB account, say) just has none of that medium."""
    films, shows = _screen(conn)
    artists, tracks = _music(conn)
    return Index(
        {
            "anime": _anime(conn),
            "film": films,
            "tv": shows,
            "book": _books(conn),
            "artist": artists,
            "track": tracks,
        }
    )
