"""What "Not interested" hides, the list of hidden titles, and undo.

A dismissal is stored once, under the title's own list (`rec_dismissed`). What it
hides is worked out here when a list is built or read, from cached tables only:

- the title itself;
- the same item in another medium, but only through ids recorded in
  `core_item_external_ids` (never by matching titles);
- for anime, every season of the same work: anime reachable through MAL's
  'sequel' and 'prequel' links, in both directions and transitively. Side stories,
  spin-offs, films, and other relation types are separate works and stay.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from taste import themes

SEASON_LINKS = ("sequel", "prequel")
MEDIUM_LABELS = {
    "anime": "Anime",
    "film": "Film",
    "tv": "TV show",
    "book": "Book",
    "artist": "Artist",
}
UNNAMED = "Hidden title"
CHUNK = 400  # ids per IN list, well under SQLite's oldest parameter limit

# Where a hidden title's name is when the dismissal didn't save one (rows from
# before titles were stored): the source's own table, as the cards show it.
_STAGED_NAMES = {
    "anime": "SELECT COALESCE(NULLIF(title_en, ''), title) FROM stg_mal_anime "
    "WHERE mal_anime_id = ?",
    "film": "SELECT title FROM stg_tmdb_movies WHERE tmdb_id = ?",
    "tv": "SELECT name FROM stg_tmdb_tv WHERE tmdb_id = ?",
    "book": "SELECT title FROM stg_hardcover_books WHERE book_id = ?",
    "artist": "SELECT similar_name FROM stg_lastfm_similar_artists WHERE similar_key = ?",
}
# The saved lists a medium's picks appear in, besides the mixed one.
_RUN_KINDS = {"artist": ("music_discover", "music_rediscover")}


@dataclass(frozen=True)
class Hidden:
    kind: str  # the list it's stored under: anime, film, tv, book, or artist
    item_key: str
    title: str
    medium: str  # "Anime", "TV show", ... for the Settings list
    dismissed_at: str  # UTC text


def _chunks(values: list) -> list[list]:
    return [values[i : i + CHUNK] for i in range(0, len(values), CHUNK)]


def dismissals(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Every (kind, item_key) I said "Not interested" to."""
    return {(kind, key) for kind, key in conn.execute("SELECT kind, item_key FROM rec_dismissed")}


def own_dismissals(conn: sqlite3.Connection, kind: str) -> set[str]:
    """Only the keys dismissed in this list, nothing they reach. The "learn from Not
    interested" model setting reads these, so hiding seasons doesn't change it."""
    return {
        r[0] for r in conn.execute("SELECT item_key FROM rec_dismissed WHERE kind = ?", (kind,))
    }


def aliases(conn: sqlite3.Connection, dismissed: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """(kind, key) recorded as the same item as a dismissed title, in any medium.

    One indexed lookup per medium that has dismissals, through recorded ids only."""
    kinds = {identity: kind for kind, identity in themes.IDS.items()}
    found = set()
    for kind, (source, id_type) in themes.IDS.items():
        keys = sorted(key for d, key in dismissed if d == kind)
        for chunk in _chunks(keys):
            marks = ", ".join("?" for _ in chunk)
            for alias_source, alias_type, external in conn.execute(
                "SELECT a.source, a.id_type, a.external_id "
                "FROM core_item_external_ids d JOIN core_item_external_ids a "
                "ON a.item_id = d.item_id "
                f"WHERE d.source = ? AND d.id_type = ? AND d.external_id IN ({marks})",
                (source, id_type, *chunk),
            ):
                if (alias_source, alias_type) in kinds:
                    found.add((kinds[alias_source, alias_type], external))
    return found


def seasons(conn: sqlite3.Connection, anime_keys: set[str]) -> set[str]:
    """The keys plus every anime linked to them as a sequel or prequel, transitively.

    MAL records a link on whichever side's details were fetched, so both columns are
    followed. It starts from the hidden keys and reads only their links."""
    seen = {int(k) for k in anime_keys if k.isdigit()}
    frontier = sorted(seen)
    while frontier:
        found = set()
        for chunk in _chunks(frontier):
            marks = ", ".join("?" for _ in chunk)
            for a, b in conn.execute(
                "SELECT mal_anime_id, related_id FROM stg_mal_related_anime "
                "WHERE relation_type IN (?, ?) "
                f"AND (mal_anime_id IN ({marks}) OR related_id IN ({marks}))",
                (*SEASON_LINKS, *chunk, *chunk),
            ):
                found.update((a, b))
        frontier = sorted(found - seen)
        seen |= found
    return set(anime_keys) | {str(i) for i in seen}


def hidden_keys(conn: sqlite3.Connection, kind: str) -> set[str]:
    """The keys a list must leave out: its own dismissals, recorded aliases of any
    dismissed title, and for anime every season of a hidden work."""
    dismissed = dismissals(conn)
    keys = {key for d, key in dismissed if d == kind}
    if kind in themes.IDS and any(d in themes.IDS for d, _ in dismissed):
        keys |= {key for d, key in aliases(conn, dismissed) if d == kind}
    if kind == "anime" and keys:
        keys = seasons(conn, keys)
    return keys


def _fallback_name(conn: sqlite3.Connection, kind: str, key: str) -> str:
    """A name for a dismissal saved without one: the source's own table, then the
    shared item, then the newest saved list that showed it."""
    query = _STAGED_NAMES.get(kind)
    if query and (kind == "artist" or key.isdigit()):
        row = conn.execute(query, (key if kind == "artist" else int(key),)).fetchone()
        if row and row[0]:
            return row[0]
    if kind in themes.IDS:
        row = conn.execute(
            "SELECT i.title FROM core_item_external_ids x "
            "JOIN core_items i ON i.item_id = x.item_id "
            "WHERE x.source = ? AND x.id_type = ? AND x.external_id = ?",
            (*themes.IDS[kind], key),
        ).fetchone()
        if row and row[0]:
            return row[0]
    if kind == "artist":
        row = conn.execute(
            "SELECT c.name FROM core_creator_external_ids x "
            "JOIN core_creators c ON c.creator_id = x.creator_id "
            "WHERE x.id_type = 'lastfm_artist_key' AND x.external_id = ?",
            (key,),
        ).fetchone()
        if row and row[0]:
            return row[0]
    runs = (*_RUN_KINDS.get(kind, (kind,)), "everything")
    marks = ", ".join("?" for _ in runs)
    row = conn.execute(
        "SELECT r.title FROM rec_items r JOIN rec_runs u ON u.rec_run_id = r.rec_run_id "
        f"WHERE u.kind IN ({marks}) AND r.item_key IN (?, ?) "
        "ORDER BY r.rec_run_id DESC LIMIT 1",
        (*runs, key, f"{kind}:{key}"),
    ).fetchone()
    return row[0] if row and row[0] else UNNAMED


def _adult(conn: sqlite3.Connection, rows: list[tuple[str, str]]) -> set[tuple[str, str]]:
    """The hidden (kind, key) rows that are, or are recorded as the same item as, an
    anime MAL rates NSFW ("black"), the rule activity.hidden_items uses.

    The rating is read from stg_mal_anime, the only cached table that holds it (details
    land there too). An anime with no row there, or no rating, counts as shown."""
    anime_of: dict[tuple[str, str], set[int]] = {}
    for kind, key in rows:
        if kind == "anime" and key.isdigit():
            anime_of.setdefault((kind, key), set()).add(int(key))
    for kind, (source, id_type) in themes.IDS.items():
        keys = sorted(key for k, key in rows if k == kind)
        for chunk in _chunks(keys):
            marks = ", ".join("?" for _ in chunk)
            for key, mal_id in conn.execute(
                "SELECT d.external_id, a.external_id "
                "FROM core_item_external_ids d JOIN core_item_external_ids a "
                "ON a.item_id = d.item_id "
                "WHERE a.source = 'mal' AND a.id_type = 'mal_anime_id' "
                f"AND d.source = ? AND d.id_type = ? AND d.external_id IN ({marks})",
                (source, id_type, *chunk),
            ):
                if mal_id.isdigit():
                    anime_of.setdefault((kind, key), set()).add(int(mal_id))
    ids = sorted(set().union(*anime_of.values())) if anime_of else []
    black = set()
    for chunk in _chunks(ids):
        marks = ", ".join("?" for _ in chunk)
        black |= {
            r[0]
            for r in conn.execute(
                f"SELECT mal_anime_id FROM stg_mal_anime WHERE mal_anime_id IN ({marks}) "
                "AND nsfw_rating = 'black'",
                chunk,
            )
        }
    return {row for row, found in anime_of.items() if found & black}


def hidden_titles(conn: sqlite3.Connection, *, include_nsfw: bool) -> tuple[list[Hidden], int]:
    """Every title I hid, newest first, and how many adult anime were left out.

    With NSFW anime not shown, a hidden adult anime counts but is never named, nor is a
    title in another medium recorded as the same item as one."""
    rows = conn.execute(
        "SELECT kind, item_key, title, dismissed_at FROM rec_dismissed "
        "ORDER BY dismissed_at DESC, kind, item_key"
    ).fetchall()
    adult = set() if include_nsfw else _adult(conn, [(r[0], r[1]) for r in rows])
    found = [
        Hidden(
            kind=kind,
            item_key=key,
            title=title or _fallback_name(conn, kind, key),
            medium=MEDIUM_LABELS.get(kind, "Pick"),
            dismissed_at=when,
        )
        for kind, key, title, when in rows
        if (kind, key) not in adult
    ]
    return found, len(rows) - len(found)


def undismiss(conn: sqlite3.Connection, kind: str, item_key: str) -> None:
    """Undo a "Not interested". The lists show it again once they're recomputed."""
    conn.execute("DELETE FROM rec_dismissed WHERE kind = ? AND item_key = ?", (kind, item_key))
