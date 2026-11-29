"""What is behind a chart bar: the rows a click lists. No Qt.

Every chart that can be clicked has a query function in its stats module (musicstats,
animestats, overview, bookstats, screenstats) that returns a `Details`. Each one is built
from the same read as the number on the bar, so the rows always add up to it: a bar that
says 148 plays lists 148 plays, and a bar that says 12 shows lists 12 shows.

Adult anime (MAL's nsfw "black") count in every total but are never named or pictured
while "Include NSFW anime" is off: `Details.hidden` says how many, and the count line
says "plus N not shown". The pop-up pages through the rows 15 at a time, so every row up to
ROW_CAP is kept (a bar of a long library can list well over a hundred); the few past that
are counted ("and 40 more").
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from taste import activity

ROW_CAP = 5000  # rows a pop-up can page through; the rest are counted ("and 40 more")


@dataclass(frozen=True)
class Row:
    title: str
    subtitle: str = ""  # who made it, or when it happened
    value: str = ""  # the number on the right: "12 plays", "MAL 7.90"
    art: str | None = None  # a poster or cover address; None draws the lettered placeholder
    count: int | None = None  # plays, when the row counts plays (tests add these up)
    # What a click opens: the same details sheet a search result opens (taste.search.Hit's
    # medium and key, as taste.item_details.describe reads them). "" when there is none
    # (an album).
    medium: str = ""
    key: int | str | None = None


@dataclass(frozen=True)
class Details:
    title: str  # "Plays in March 2026"
    summary: str  # the count line: "148 plays across 37 tracks"
    rows: list[Row]  # at most ROW_CAP, in the order they list
    total: int  # the number on the clicked bar: every play, or every title, hidden ones too
    kind: str = "anime"  # which accent color: anime, music, books, screen
    more: int = 0  # rows past ROW_CAP
    hidden: int = 0  # adult shows counted but not named
    note: str = ""  # a line under the list (Last.fm's capture scope)
    extras: dict = field(default_factory=dict)  # for tests: anything else worth checking


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def count_line(shown: int, noun: str, hidden: int = 0) -> str:
    """ "12 shows", or "12 shows, plus 2 not shown" when adult ones are kept off screen."""
    line = plural(shown, noun)
    return f"{line}, plus {hidden:,} not shown" if hidden else line


def build(
    title: str,
    kind: str,
    rows: list[Row],
    *,
    noun: str,
    total: int | None = None,
    hidden: int = 0,
    summary: str | None = None,
    note: str = "",
) -> Details:
    """`rows` is every row, in order; the first ROW_CAP are kept and the rest counted."""
    shown = rows[:ROW_CAP]
    return Details(
        title=title,
        summary=summary if summary is not None else count_line(len(rows), noun, hidden),
        rows=shown,
        total=total if total is not None else len(rows) + hidden,
        kind=kind,
        more=len(rows) - len(shown),
        hidden=hidden,
        note=note,
    )


# ---------------------------------------------------------------------------
# Shared reads
# ---------------------------------------------------------------------------


def _marks(ids: list[int]) -> str:
    return ",".join("?" for _ in ids)


def track_covers(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, str]:
    """A cover for each track that sits on an album with one (the lowest album id wins)."""
    found: dict[int, str] = {}
    for at in range(0, len(item_ids), 500):
        chunk = item_ids[at : at + 500]
        for child, url in conn.execute(
            "SELECT ln.child_item_id, img.url FROM core_item_links ln "
            "JOIN core_items al ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
            "JOIN core_item_images img ON img.item_id = al.item_id AND img.kind = 'cover' "
            f"WHERE ln.link_type = 'appears_on' AND ln.child_item_id IN ({_marks(chunk)}) "
            "ORDER BY ln.parent_item_id",
            chunk,
        ):
            found.setdefault(child, url)
    return found


def track_artists(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, str]:
    """Each track's artists, joined: "Example Band" or "Example Band, Example Guest"."""
    names: dict[int, list[str]] = {}
    for at in range(0, len(item_ids), 500):
        chunk = item_ids[at : at + 500]
        for item, name in conn.execute(
            "SELECT ic.item_id, c.name FROM core_item_creators ic "
            "JOIN core_creators c ON c.creator_id = ic.creator_id "
            f"WHERE ic.role = 'artist' AND ic.source = 'lastfm' AND ic.item_id IN "
            f"({_marks(chunk)}) ORDER BY c.name",
            chunk,
        ):
            names.setdefault(item, []).append(name)
    return {item: ", ".join(found) for item, found in names.items()}


# Core media types, and the external id each one's details sheet is read by.
_SHEET_IDS = {
    "anime": ("anime", "mal_anime_id"),
    "film": ("film", "tmdb_movie_id"),
    "tv_show": ("tv", "tmdb_tv_id"),
    "book": ("book", "hardcover_book_id"),
}


def sheet_keys(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, tuple[str, int]]:
    """For each item (core_items.item_id) a details sheet can show: (medium, key), the
    pair a search result carries. Tracks are their own key; albums have no sheet."""
    found: dict[int, tuple[str, int]] = {}
    for at in range(0, len(item_ids), 500):
        chunk = item_ids[at : at + 500]
        for item, media, id_type, external in conn.execute(
            "SELECT i.item_id, i.media_type, x.id_type, x.external_id FROM core_items i "
            "LEFT JOIN core_item_external_ids x ON x.item_id = i.item_id "
            f"WHERE i.item_id IN ({_marks(chunk)})",
            chunk,
        ):
            if media == "track":
                found[item] = ("track", item)
                continue
            medium, wanted = _SHEET_IDS.get(media, ("", ""))
            if medium and id_type == wanted and str(external or "").isdigit():
                found[item] = (medium, int(external))
    return found


@dataclass(frozen=True)
class AnimeInfo:
    title: str  # English when MAL has one
    mean: float | None  # MAL's community score
    poster: str | None  # None for shows MAL rates NSFW
    hidden: bool  # an adult show while "Include NSFW anime" is off
    mal_id: int | None = None  # what the show's details sheet is read by


def anime_info(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, AnimeInfo]:
    """Title, MAL score, and poster for these shows, with the hidden ones flagged."""
    hidden_ids = activity.hidden_items(conn)
    found: dict[int, AnimeInfo] = {}
    for at in range(0, len(item_ids), 500):
        chunk = item_ids[at : at + 500]
        for item, title, alt, mean, poster, nsfw, mal_id in conn.execute(
            "SELECT i.item_id, i.title, i.title_alt, cr.mean_score, img.url, s.nsfw_rating, "
            "s.mal_anime_id "
            "FROM core_items i "
            "LEFT JOIN core_community_ratings cr ON cr.item_id = i.item_id AND cr.source = 'mal' "
            "LEFT JOIN core_item_images img "
            "  ON img.item_id = i.item_id AND img.source = 'mal' AND img.kind = 'poster' "
            "LEFT JOIN core_item_external_ids x "
            "  ON x.item_id = i.item_id AND x.source = 'mal' AND x.id_type = 'mal_anime_id' "
            "LEFT JOIN stg_mal_anime s ON s.mal_anime_id = CAST(x.external_id AS INTEGER) "
            f"WHERE i.item_id IN ({_marks(chunk)})",
            chunk,
        ):
            found[item] = AnimeInfo(
                title=alt or title,
                mean=mean,
                poster=None if nsfw == "black" else poster,
                hidden=item in hidden_ids,
                mal_id=mal_id,
            )
    return found
