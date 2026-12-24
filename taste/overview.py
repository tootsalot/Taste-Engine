"""What the Dashboard shows: recent shows, albums on repeat, scores, and genre lean.

Qt-free so it can be tested without a window. Everything reads from the core
layer and the report views, except the NSFW rating, which only staging keeps.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from taste import activity, bookstats, details, screenstats

ON_REPEAT_DAYS = 30

# The Dashboard runs these on the UI thread, so they must stay index lookups
# (tests/test_overview.py checks the plans).
RECENTLY_FINISHED_SQL = (
    "SELECT i.title, e.occurred_at_utc, r.raw_score, cr.mean_score, img.url, "
    "  s.nsfw_rating, i.title_alt "
    "FROM core_behavior_events e "
    "JOIN core_items i ON i.item_id = e.item_id "
    "LEFT JOIN core_ratings r ON r.item_id = e.item_id AND r.source = e.source "
    "LEFT JOIN core_community_ratings cr ON cr.item_id = e.item_id AND cr.source = e.source "
    "LEFT JOIN core_item_images img "
    "  ON img.item_id = e.item_id AND img.source = e.source AND img.kind = 'poster' "
    "LEFT JOIN core_item_external_ids x "
    "  ON x.item_id = e.item_id AND x.source = e.source AND x.id_type = 'mal_anime_id' "
    "LEFT JOIN stg_mal_anime s ON s.mal_anime_id = CAST(x.external_id AS INTEGER) "
    "WHERE e.source = 'mal' AND e.event_type = 'watch_finished' "
    "  AND (? = 0 OR s.nsfw_rating IS NULL OR s.nsfw_rating <> 'black') "
    "ORDER BY e.occurred_at_utc DESC, i.title LIMIT ?"
)
ON_REPEAT_SQL = (
    "SELECT al.title, c.name, COUNT(*) AS plays, img.url "
    "FROM core_behavior_events e "
    "JOIN core_item_links ln ON ln.child_item_id = e.item_id AND ln.link_type = 'appears_on' "
    "JOIN core_items al ON al.item_id = ln.parent_item_id AND al.media_type = 'album' "
    "JOIN core_item_creators ic ON ic.item_id = al.item_id AND ic.role = 'artist' "
    "JOIN core_creators c ON c.creator_id = ic.creator_id "
    "LEFT JOIN core_item_images img ON img.item_id = al.item_id AND img.kind = 'cover' "
    "WHERE e.source = 'lastfm' AND e.event_type = 'play' "
    "  AND e.occurred_at_unix > ? AND e.occurred_at_unix <= ? "
    "GROUP BY al.item_id, al.title, c.name, img.url "
    "ORDER BY plays DESC, al.title LIMIT ?"
)


@dataclass(frozen=True)
class FinishedShow:
    title: str  # the English title when MAL has one, as on For You
    main_title: str  # MAL's main title (usually romaji)
    finished_at: str  # UTC text; date-only finish dates read as midnight
    my_score: float | None
    community_mean: float | None
    poster_url: str | None  # None for shows MAL rates NSFW


@dataclass(frozen=True)
class Album:
    title: str
    artist: str
    plays: int
    cover_url: str | None


@dataclass(frozen=True)
class GenreLean:
    genre: str
    shows_scored: int
    my_avg_score: float
    community_avg_score: float
    avg_diff: float  # my score minus the community mean, averaged


def recently_finished(conn: sqlite3.Connection, limit: int = 6) -> list[FinishedShow]:
    """Shows I finished, newest first.

    A completed show without a finish date uses its last list edit instead (the
    fallback the MAL sync already stores on the watch_finished event). Adult shows are
    left out while "Include NSFW anime" is off.
    """
    hide = int(activity.hide_nsfw(conn))
    rows = conn.execute(RECENTLY_FINISHED_SQL, (hide, limit)).fetchall()
    return [
        FinishedShow(
            title=row[6] or row[0],
            main_title=row[0],
            finished_at=row[1],
            my_score=row[2],
            community_mean=row[3],
            poster_url=None if row[5] == "black" else row[4],
        )
        for row in rows
    ]


def score_distribution(conn: sqlite3.Connection) -> list[int]:
    """How many shows I gave each score, 1 to 10 (index 0 is a 1)."""
    counts = [0] * 10
    for score, count in conn.execute(
        "SELECT CAST(raw_score AS INTEGER), COUNT(*) FROM core_ratings "
        "WHERE source = 'mal' GROUP BY CAST(raw_score AS INTEGER)"
    ):
        if 1 <= score <= 10:
            counts[score - 1] = count
    return counts


def shows_scored(conn: sqlite3.Connection, score: int) -> details.Details:
    """The shows behind one bar of the Dashboard's "Your scores": the same rows
    score_distribution counts (a score's whole part), adult ones counted but not named
    while they're hidden."""
    scored = [
        item
        for (item,) in conn.execute(
            "SELECT item_id FROM core_ratings "
            "WHERE source = 'mal' AND CAST(raw_score AS INTEGER) = ?",
            (score,),
        )
    ]
    info = details.anime_info(conn, scored)
    shown = sorted(
        (about for about in (info.get(i) for i in scored) if about and not about.hidden),
        key=lambda a: a.title,
    )
    rows = [
        details.Row(
            a.title, "", f"MAL {a.mean:.2f}" if a.mean else "", a.poster,
            medium="anime" if a.mal_id else "", key=a.mal_id,
        )
        for a in shown
    ]  # fmt: skip
    return details.build(
        f"Shows you scored {score}", "anime", rows, noun="show", total=len(scored),
        hidden=len(scored) - len(rows),
    )  # fmt: skip


def on_repeat(
    conn: sqlite3.Connection, now: datetime, days: int = ON_REPEAT_DAYS, limit: int = 4
) -> list[Album]:
    """Albums with the most Last.fm plays in the last `days` days.

    A play counts for every album its track is linked to, and plays without an
    album aren't counted. `now` must be timezone-aware.
    """
    until = int(now.timestamp())
    since = int((now - timedelta(days=days)).timestamp())
    rows = conn.execute(ON_REPEAT_SQL, (since, until, limit)).fetchall()
    return [Album(title=r[0], artist=r[1], plays=r[2], cover_url=r[3]) for r in rows]


def _named_genres(conn: sqlite3.Connection) -> set[str] | None:
    """The genres that may be named: those a scored show that isn't hidden carries. None
    while adult shows are shown, when every genre may be."""
    hidden = activity.hidden_items(conn)
    if not hidden:
        return None
    return {
        name
        for item, name in conn.execute(
            "SELECT sc.item_id, t.name FROM rpt_mal_score_vs_community sc "
            "JOIN core_item_tags it ON it.item_id = sc.item_id AND it.source = 'mal' "
            "JOIN core_tags t ON t.tag_id = it.tag_id AND t.tag_kind = 'genre'"
        )
        if item not in hidden
    }


def genre_lean(conn: sqlite3.Connection, n: int = 10) -> tuple[list[GenreLean], list[GenreLean]]:
    """(most generous, harshest) genres against the MAL community, n of each.

    Same numbers as the Reports page, so only genres with at least the minimum
    sample are in it. A genre never appears in both lists: with fewer than 2n
    genres, the generous list takes the larger half. A genre only adult shows carry is
    never named while they're hidden (their scores still count in the genres they share).
    """
    named = _named_genres(conn)
    rows = [
        GenreLean(
            genre=r[0],
            shows_scored=r[1],
            my_avg_score=r[2],
            community_avg_score=r[3],
            avg_diff=r[4] + 0.0,  # SQLite's -0.0 becomes 0.0
        )
        for r in conn.execute(
            "SELECT genre, shows_scored, my_avg_score, community_avg_score, avg_diff "
            "FROM rpt_mal_genre_vs_community ORDER BY avg_diff DESC, genre"
        )
        if named is None or r[0] in named
    ]
    split = min(n, (len(rows) + 1) // 2)
    return rows[:split], list(reversed(rows[split:]))[:n]


# ---------------------------------------------------------------------------
# You vs the crowd: one number per source, how far I sit from its crowd
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CrowdNumber:
    kind: str  # anime, screen, books, music: the color it's drawn in
    value: str  # "-0.88", "-1.1★", "40%"
    caption: str  # "vs MAL · 343 shows"
    tip: str  # what it means, on hover


def artist_play_counts(conn: sqlite3.Connection) -> list[int]:
    """Plays per artist, most first. Your taste and You vs the crowd both read it, so the
    Dashboard counts once and hands it to each."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT COUNT(*) AS n FROM stg_lastfm_scrobbles GROUP BY lower(artist_name) "
            "ORDER BY n DESC"
        )
    ]


def signed(value: float, places: int = 1) -> str:
    """A difference with its sign: "+0.3", and "+0.0" (never "-0.0") for one that rounds
    to nothing."""
    return f"{round(value, places) + 0.0:+.{places}f}"


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def vs_crowd(
    conn: sqlite3.Connection,
    *,
    books: bookstats.BookStats | None = None,
    counts: list[int] | None = None,
) -> list[CrowdNumber]:
    """MAL, TMDB, and Hardcover: my average against the crowd's for the same titles.
    Last.fm has no crowd score, so it's how much I play beyond my ten most played
    artists. A source with nothing synced is left out."""
    found: list[CrowdNumber] = []
    summary = conn.execute("SELECT * FROM rpt_mal_critic_summary").fetchone()
    if summary and summary["shows_scored"]:
        lean = "Level with"
        if round(summary["avg_diff"], 2):
            lean = f"Points {'below' if summary['avg_diff'] < 0 else 'above'}"
        found.append(
            CrowdNumber(
                "anime",
                f"{summary['avg_diff'] + 0.0:+.2f}",
                f"vs MAL · {summary['shows_scored']:,} shows",
                f"{lean} the MAL community on average. You go lower than MAL on "
                f"{summary['share_scored_below']:.0%} of "
                f"your scored shows and higher on {summary['share_scored_above']:.0%}. Lower and "
                "higher compare your score with MAL's average rounded to a whole number, the "
                "closest score you could give.",
            )
        )
    screen = screenstats.load(conn)
    if screen.film_diff is not None:
        found.append(
            CrowdNumber(
                "screen",
                signed(screen.film_diff),
                f"vs TMDB · {_count(screen.films_compared, 'film')}",
                "Your film ratings against TMDB's average for the same films, out of 10.",
            )
        )
    books = books or bookstats.load(conn)
    if books.vs_hardcover is not None:
        found.append(
            CrowdNumber(
                "books",
                f"{signed(books.vs_hardcover)}★",
                f"vs Hardcover · {_count(books.compared, 'book')}",
                "Your stars against Hardcover's average for the same books, out of 5.",
            )
        )
    counts = artist_play_counts(conn) if counts is None else counts
    if counts:
        outside = 1 - sum(counts[:10]) / sum(counts)
        found.append(
            CrowdNumber(
                "music",
                f"{outside:.0%}",
                "of plays outside your top 10 artists",
                "Last.fm has no crowd score to compare with, so this is how far your listening "
                "goes beyond your ten most played artists.",
            )
        )
    return found


# ---------------------------------------------------------------------------
# Taste over time: my average score by year, for each medium
# ---------------------------------------------------------------------------

MIN_RATINGS_PER_YEAR = 5  # a year with fewer ratings than this isn't a point on the line

TREND_LABELS = {"anime": "Anime", "screen": "Films and TV", "books": "Books"}
TREND_NOUNS = {"anime": "show", "screen": "title", "books": "book"}


@dataclass(frozen=True)
class TrendPoint:
    year: str
    average: float  # on the 1 to 10 scale, two decimals
    count: int  # ratings in the year, adult shows included


@dataclass(frozen=True)
class TrendLine:
    kind: str  # anime, screen, books: the color it's drawn in
    label: str
    points: list[TrendPoint]  # oldest first, only years with enough ratings


@dataclass(frozen=True)
class _Scored:
    item_id: int
    title: str
    subtitle: str
    year: str
    day: str
    score: float  # 1 to 10: books' stars are doubled
    shown: str  # what the row's number says: "8", "4.5★"
    art: str | None
    hidden: bool  # an adult show while "Include NSFW anime" is off: counted, not named


def _latest_per_year(found: list[_Scored]) -> list[_Scored]:
    """One entry per title and year (its latest): a rating belongs to the title, so a show
    finished twice, or a book read twice, in a year counts once."""
    latest: dict[tuple[str, int], _Scored] = {}
    for item in sorted(found, key=lambda s: (s.day, s.item_id)):
        latest[(item.year, item.item_id)] = item
    return list(latest.values())


def _scored(conn: sqlite3.Connection, kind: str) -> list[_Scored]:
    """Every title I rated with a year to put it in, by the same dates the other pages use:
    when I finished a show or a book, when I rated a film or a show on TMDB."""
    found: list[_Scored] = []
    if kind == "anime":
        for f in activity.finished_shows(conn, *activity.ALL_TIME):
            if f.my_score is None:
                continue
            found.append(
                _Scored(f.item_id, f.title, f"Finished {f.day}", f.day[:4], f.day, f.my_score,
                        f"{f.my_score:g}", f.poster_url, f.hidden)
            )  # fmt: skip
    elif kind == "screen":
        for media, noun in (("movie", "Film"), ("tv", "TV")):
            for r in activity.rated(conn, media, *activity.ALL_TIME):
                found.append(
                    _Scored(r.item_id, r.title, noun, r.day[:4], r.day, r.my_rating,
                            f"{r.my_rating:g}", r.poster_url, False)
                )  # fmt: skip
    else:
        for b in activity.books_read(conn, *activity.ALL_TIME):
            if b.my_rating:
                found.append(
                    _Scored(b.item_id, b.title, b.author, b.day[:4], b.day, b.my_rating * 2,
                            f"{b.my_rating:g}★", b.cover_url, False)
                )  # fmt: skip
    return _latest_per_year(found)


def taste_over_time(conn: sqlite3.Connection) -> list[TrendLine]:
    """My average score per year for anime (MAL's 1 to 10), films and TV together (TMDB's
    1 to 10), and books (Hardcover stars doubled). A year with fewer than
    MIN_RATINGS_PER_YEAR ratings is left out of its medium's line, and a medium with no
    such year has no line."""
    lines = []
    for kind, label in TREND_LABELS.items():
        per_year: dict[str, list[float]] = {}
        for item in _scored(conn, kind):
            per_year.setdefault(item.year, []).append(item.score)
        points = [
            TrendPoint(year, round(sum(scores) / len(scores), 2), len(scores))
            for year, scores in sorted(per_year.items())
            if len(scores) >= MIN_RATINGS_PER_YEAR
        ]
        if points:
            lines.append(TrendLine(kind, label, points))
    return lines


def rated_in_year(conn: sqlite3.Connection, kind: str, year: str) -> details.Details:
    """The titles behind one point of Taste over time: the same entries taste_over_time
    averages, best scores first, adult shows counted but not named while they're hidden."""
    found = [s for s in _scored(conn, kind) if s.year == year]
    shown = sorted((s for s in found if not s.hidden), key=lambda s: (-s.score, s.title, s.item_id))
    keys = details.sheet_keys(conn, [s.item_id for s in shown])
    rows = [
        details.Row(s.title, s.subtitle, s.shown, s.art, medium=medium, key=key)
        for s in shown
        for medium, key in [keys.get(s.item_id, ("", None))]
    ]
    title = {
        "anime": f"Shows you finished and scored in {year}",
        "screen": f"Films and TV you rated in {year}",
        "books": f"Books you finished and rated in {year}",
    }[kind]
    built = details.build(
        title, kind, rows, noun=TREND_NOUNS[kind], total=len(found), hidden=len(found) - len(shown)
    )
    return replace(built, extras={"scores": [s.score for s in found]})
