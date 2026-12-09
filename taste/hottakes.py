"""Hot takes: the titles where my score is furthest from the crowd's, both ways. No Qt.

One list per Reports page (Anime against MAL, Books against Hardcover, Films and TV
against TMDB). A title counts only once enough people have rated it there (the
`hot_takes_min_*` settings), so an average from a handful of early ratings never tops
the list. Gaps are on the source's own scale: points out of 10 for MAL and TMDB, stars
for Hardcover. Adult anime are left out while "Include NSFW anime" is off, since a
list names its titles. How many show (`hot_takes_count`, 1 to 10) and whether titles I
dropped count (`hot_takes_skip_dropped`) are settings too.

Each take is a `details.Row`, so the card draws it the way a chart's list does, and a
click opens the same details sheet a search result opens.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from taste import activity, settings
from taste.details import Row

SHOWN = 5  # takes in each direction, unless the hot_takes_count setting says otherwise
MOST = 10  # the most that setting allows: the card makes this many rows
# What each source calls a title I stopped (core_curation list_status values).
DROPPED = ("dropped", "did_not_finish")


@dataclass(frozen=True)
class Crowd:
    source: str
    name: str  # what the page calls the crowd
    setting: str  # the minimum number of raters
    image: str  # core_item_images.kind
    places: int  # decimals in the crowd's average
    star: str = ""  # after my score: "★" for books


CROWDS = {
    "anime": Crowd("mal", "MAL", "hot_takes_min_mal", "poster", 2),
    "books": Crowd("hardcover", "Hardcover", "hot_takes_min_hardcover", "cover", 2, "★"),
    "screen": Crowd("tmdb", "TMDB", "hot_takes_min_tmdb", "poster", 1),
}
# The external id each sheet is read by, and the medium a search result calls it.
SHEETS = {
    "mal_anime_id": "anime",
    "hardcover_book_id": "book",
    "tmdb_movie_id": "film",
    "tmdb_tv_id": "tv",
}
KIND_WORDS = {"film": "Film", "tv": "TV"}


@dataclass(frozen=True)
class HotTakes:
    higher: tuple[Row, ...] = ()  # I rate it above the crowd, biggest gap first
    lower: tuple[Row, ...] = ()  # below the crowd
    crowd: str = ""  # "MAL"
    minimum: int = 0  # raters a title needs to count
    considered: int = 0  # titles with an average from that many raters


def load(
    conn: sqlite3.Connection, kind: str, keys: Iterable[tuple[str, int]] | None = None
) -> HotTakes:
    """The takes for one page. `keys` are the titles in the page's span as (id type,
    external id) pairs, such as ("mal_anime_id", 21); None means every rated title."""
    crowd = CROWDS[kind]
    minimum = settings.get(conn, crowd.setting)
    shown = min(max(int(settings.get(conn, "hot_takes_count")), 1), MOST)
    dropped = (
        _dropped(conn, crowd.source) if settings.get(conn, "hot_takes_skip_dropped") else set()
    )
    wanted = None if keys is None else {(t, str(k)) for t, k in keys}
    types = [t for t in SHEETS if wanted is None or any(w[0] == t for w in wanted)]
    if not types:
        return HotTakes(crowd=crowd.name, minimum=minimum)
    hidden = activity.hidden_items(conn) if crowd.source == "mal" else set()
    adult = _adult_posters(conn) if crowd.source == "mal" else set()
    marks = ",".join("?" for _ in types)
    rows = conn.execute(
        "SELECT i.item_id, i.title, i.title_alt, r.raw_score, cr.mean_score, cr.num_raters, "
        "  img.url, x.id_type, x.external_id "
        "FROM core_ratings r "
        "JOIN core_community_ratings cr ON cr.item_id = r.item_id AND cr.source = r.source "
        "JOIN core_items i ON i.item_id = r.item_id "
        "JOIN core_item_external_ids x ON x.item_id = r.item_id AND x.source = r.source "
        f"  AND x.id_type IN ({marks}) "
        "LEFT JOIN core_item_images img ON img.item_id = r.item_id AND img.source = r.source "
        "  AND img.kind = ? "
        "WHERE r.source = ? AND r.raw_score IS NOT NULL AND cr.num_raters >= ?",
        [*types, crowd.image, crowd.source, minimum],
    ).fetchall()
    takes = []
    seen = set()
    for item, title, alt, mine, mean, raters, art, id_type, external in rows:
        if item in seen or item in hidden or item in dropped or not str(external).isdigit():
            continue
        if wanted is not None and (id_type, str(external)) not in wanted:
            continue
        seen.add(item)
        takes.append((mine - mean, raters, alt or title, item, mine, mean, art, id_type, external))
    gaps = [t for t in takes if round(t[0], 2) != 0]  # level with the crowd is no take

    def row(take) -> Row:
        gap, _, title, item, mine, mean, art, id_type, external = take
        medium = SHEETS[id_type]
        line = f"You {mine:g}{crowd.star} · {crowd.name} {mean:.{crowd.places}f}"
        if kind == "screen":
            line = f"{KIND_WORDS[medium]} · {line}"
        return Row(
            title=title,
            subtitle=line,
            value=f"{gap + 0.0:+.1f}",
            art=None if item in adult else art,
            medium=medium,
            key=int(external),
        )

    higher = sorted((t for t in gaps if t[0] > 0), key=lambda t: (-t[0], -t[1], t[2]))
    lower = sorted((t for t in gaps if t[0] < 0), key=lambda t: (t[0], -t[1], t[2]))
    return HotTakes(
        higher=tuple(row(t) for t in higher[:shown]),
        lower=tuple(row(t) for t in lower[:shown]),
        crowd=crowd.name,
        minimum=minimum,
        considered=len(takes),
    )


def _dropped(conn: sqlite3.Connection, source: str) -> set[int]:
    """Titles I stopped: dropped on MAL, Did not finish on Hardcover (TMDB has neither)."""
    marks = ",".join("?" for _ in DROPPED)
    return {
        r[0]
        for r in conn.execute(
            "SELECT item_id FROM core_curation WHERE source = ? "
            f"AND curation_type = 'list_status' AND value IN ({marks})",
            (source, *DROPPED),
        )
    }


def _adult_posters(conn: sqlite3.Connection) -> set[int]:
    """Shows MAL rates NSFW: named when they're shown, but never pictured."""
    return {
        r[0]
        for r in conn.execute(
            "SELECT x.item_id FROM core_item_external_ids x JOIN stg_mal_anime s "
            "ON s.mal_anime_id = CAST(x.external_id AS INTEGER) "
            "WHERE x.source = 'mal' AND x.id_type = 'mal_anime_id' AND s.nsfw_rating = 'black'"
        )
    }
