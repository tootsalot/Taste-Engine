"""The Anime report page's numbers, for all time or one year. No Qt.

A show counts in the year I finished it (activity.finished_shows: a typed finish
date, or a recent list edit the app saw happen). All time also counts the completed
shows with only an old list edit to go on, since every one of them was finished at
some point. Genre leans and where I drop shows are all-time numbers either way:
they need more shows than a year has.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from statistics import mean

from taste import activity, charts, details, hottakes
from taste.activity import Finished
from taste.hottakes import HotTakes

PEOPLE_SHOWN = 6
PERSON_MIN = 2  # a studio counts as a favorite from this many finished shows
PERSON_POSTERS = 6


@dataclass
class Studio:
    name: str
    shows: int
    average: float | None  # my scores for their shows
    posters: list[Finished]  # my highest scored first
    scores: list[float]  # in the order I finished them


@dataclass
class AnimeStats:
    span: str
    years: list[str]
    finished: list[Finished]  # newest first, every show (the tiles count them all)
    hours: float  # episodes x their length, for the shows finished
    average: float | None  # my scores: every scored show for all time, else those finished
    vs_mal: float | None  # against the MAL mean, the same shows
    top_genre: str | None
    top_genre_shows: int  # finished shows in that genre
    episodes: int  # episodes of the shows finished, for when their lengths aren't known
    top_decade: str | None
    bands: list[charts.Band]
    scores: list[int]  # 1 to 10
    trend: list[tuple[str, float]] = field(default_factory=list)  # vs MAL by year, all time
    studios: list[Studio] = field(default_factory=list)
    shown: list[Finished] = field(default_factory=list)  # the wall: hidden adult shows left out
    # Furthest from MAL: every scored show for all time (as vs MAL), else those finished.
    hot: HotTakes = field(default_factory=HotTakes)


def _years_and_studios(
    conn: sqlite3.Connection, item_ids: list[int]
) -> tuple[dict[int, int], dict[int, list[str]]]:
    """Each show's first-season year and its studios, by core item id."""
    if not item_ids:
        return {}, {}
    marks = ",".join("?" for _ in item_ids)
    years, studios = {}, {}
    for item_id, year, studio in conn.execute(
        "SELECT x.item_id, s.start_season_year, st.studio_name FROM core_item_external_ids x "
        "JOIN stg_mal_anime s ON s.mal_anime_id = CAST(x.external_id AS INTEGER) "
        "LEFT JOIN stg_mal_anime_studios st ON st.mal_anime_id = s.mal_anime_id "
        f"WHERE x.source = 'mal' AND x.id_type = 'mal_anime_id' AND x.item_id IN ({marks})",
        item_ids,
    ):
        if year:
            years[item_id] = year
        if studio:
            studios.setdefault(item_id, []).append(studio)
    return years, studios


def years(conn: sqlite3.Connection) -> list[str]:
    """Years I finished a show in (typed dates and recent guesses), newest first."""
    shows = activity.finished_shows(conn, *activity.ALL_TIME)
    return sorted({f.day[:4] for f in shows}, reverse=True)


def load(conn: sqlite3.Connection, span: str = "all") -> AnimeStats:
    if span == "all":
        shows = activity.finished_shows(conn, *activity.ALL_TIME, every_guess=True)
    else:
        shows = activity.finished_shows(conn, f"{span}-01-01", f"{int(span) + 1}-01-01")
    # One entry per show: a rewatch finished again counts once, at its latest finish.
    latest = {f.item_id: f for f in sorted(shows, key=lambda f: f.day)}
    shows = sorted(latest.values(), key=lambda f: (f.day, f.title), reverse=True)
    if span == "all":
        # Every show I scored (watching and dropped ones too), from the same report views
        # as the Dashboard's "You vs the crowd", so the two never disagree.
        pairs = [
            (r[0], r[1])
            for r in conn.execute("SELECT my_score, community_mean FROM rpt_mal_score_vs_community")
        ]
        unpaired = [
            (r[0], None)
            for r in conn.execute(
                "SELECT raw_score FROM core_ratings WHERE source = 'mal' AND item_id NOT IN "
                "(SELECT item_id FROM rpt_mal_score_vs_community)"
            )
        ]
        pairs += unpaired
    else:
        pairs = [(f.my_score, f.community_mean) for f in shows if f.my_score is not None]
    my_scores = [mine for mine, _ in pairs]
    against = [(mine, crowd) for mine, crowd in pairs if crowd is not None]
    released, studios = _years_and_studios(conn, [f.item_id for f in shows])
    genres = Counter(g for f in shows for g in f.genres)
    # A genre only hidden adult shows carry is never named; its count has every show.
    named = {g for f in activity.shown(shows) for g in f.genres}
    top_genre = next(((g, n) for g, n in genres.most_common() if g in named), None)
    decades = Counter(f"{released[f.item_id] // 10 * 10}s" for f in shows if f.item_id in released)
    score_counts = [0] * 10
    for mine in my_scores:
        score_counts[min(max(int(mine), 1), 10) - 1] += 1

    by_studio: dict[str, list[Finished]] = {}
    for f in shows:
        for name in studios.get(f.item_id, []):
            by_studio.setdefault(name, []).append(f)
    people = []
    for name, items in by_studio.items():
        if len(items) < PERSON_MIN:
            continue
        mine = [f.my_score for f in items if f.my_score is not None]
        people.append(
            Studio(
                name=name,
                shows=len(items),
                average=round(mean(mine), 2) if mine else None,
                posters=sorted(activity.shown(items), key=lambda f: (-(f.my_score or 0), f.title))[
                    :PERSON_POSTERS
                ],
                scores=[f.my_score for f in sorted(items, key=lambda f: f.day) if f.my_score],
            )
        )
    people.sort(key=lambda p: (-p.shows, -(p.average or 0), p.name))
    return AnimeStats(
        span=span,
        years=years(conn),
        finished=shows,
        hours=round(sum((f.episodes or 0) * (f.episode_seconds or 0) for f in shows) / 3600, 1),
        average=round(mean(my_scores), 2) if my_scores else None,
        vs_mal=round(mean(mine - crowd for mine, crowd in against), 2) if against else None,
        top_genre=top_genre[0] if top_genre else None,
        top_genre_shows=top_genre[1] if top_genre else 0,
        episodes=sum(f.episodes or 0 for f in shows),
        top_decade=decades.most_common(1)[0][0] if decades else None,
        bands=charts.score_bands([(crowd, mine) for mine, crowd in against]),
        scores=score_counts,
        trend=charts.diff_by_year(conn) if span == "all" else [],
        studios=people[:PEOPLE_SHOWN],
        shown=activity.shown(shows),
        hot=hottakes.load(
            conn,
            "anime",
            None if span == "all" else [("mal_anime_id", f.mal_id) for f in shows if f.mal_id],
        ),
    )


# ---------------------------------------------------------------------------
# What is behind a bar (taste.details): the shows a chart's click lists
# ---------------------------------------------------------------------------


def _bucket(score: float) -> int:
    """The 1 to 10 bar a score falls in, as load() counts it."""
    return min(max(int(score), 1), 10)


def _finished_text(f: activity.Finished | None) -> str:
    if f is None:
        return ""
    return f"Finished {f.day}" + (" (estimated)" if f.guessed else "")


def _anime_rows(
    conn: sqlite3.Connection, found: list[tuple[int, str, str | None, tuple]]
) -> tuple[list[details.Row], int]:
    """Rows for (item id, subtitle, value or None, sort key) found, sorted by key then
    title, and how many adult shows were left out (counted, never named). A row with no
    value of its own shows the MAL score."""
    info = details.anime_info(conn, [item for item, *_ in found])
    shown, hidden = [], 0
    for item, subtitle, value, key in found:
        about = info.get(item)
        if about is None:
            continue
        if about.hidden:
            hidden += 1
            continue
        shown.append((key, about, subtitle, value))
    shown.sort(key=lambda r: (r[0], r[1].title))
    rows = [
        details.Row(
            about.title,
            subtitle,
            value if value is not None else f"MAL {about.mean:.2f}" if about.mean else "",
            about.poster,
            medium="anime" if about.mal_id else "",
            key=about.mal_id,
        )
        for _, about, subtitle, value in shown
    ]
    return rows, hidden


def _newest_first(day: str | None) -> tuple:
    """Sort key: the latest finish first, shows with no finish date last."""
    if not day:
        return (1, ())
    return (0, tuple(-ord(c) for c in day))


def shows_with_score(conn: sqlite3.Connection, score: int, span: str = "all") -> details.Details:
    """The shows behind one bar of "Your scores, 1 to 10": for all time every show I
    scored (watching and dropped ones too), for a year those I finished in it, one entry
    per show, bucketed as load() buckets them."""
    if span == "all":
        shows = activity.finished_shows(conn, *activity.ALL_TIME, every_guess=True)
        days = {f.item_id: f for f in sorted(shows, key=lambda f: f.day)}
        scored = [
            (item, days.get(item))
            for item, raw in conn.execute(
                "SELECT item_id, raw_score FROM core_ratings WHERE source = 'mal'"
            )
            if _bucket(raw) == score
        ]
    else:
        year = activity.finished_shows(conn, f"{span}-01-01", f"{int(span) + 1}-01-01")
        latest = {f.item_id: f for f in sorted(year, key=lambda f: f.day)}
        scored = [
            (f.item_id, f)
            for f in latest.values()
            if f.my_score is not None and _bucket(f.my_score) == score
        ]
    found = [
        (item, _finished_text(f), None, _newest_first(f.day if f else None)) for item, f in scored
    ]
    rows, hidden = _anime_rows(conn, found)
    when = "" if span == "all" else f" in {span}"
    return details.build(
        f"Shows you scored {score}{when}", "anime", rows, noun="show", hidden=hidden
    )


def dropped_in_bin(conn: sqlite3.Connection, bin_: int) -> details.Details:
    """The shows I dropped between bin_*10 and bin_*10+9 percent in (the last bar is 90
    and over), from the same list as "Where you drop shows". Furthest in first."""
    found = [
        (item, f"{watched} of {total} episodes", f"{pct:g}% watched", (-pct,))
        for item, pct, watched, total in conn.execute(
            "SELECT item_id, pct_complete, episodes_watched, total_episodes "
            "FROM rpt_mal_dropped_on_hold "
            "WHERE list_status = 'dropped' AND pct_complete IS NOT NULL"
        )
        if min(int(pct // 10), 9) == bin_
    ]
    rows, hidden = _anime_rows(conn, found)
    low = bin_ * 10
    where = f"{low}% and over" if bin_ == 9 else f"{low} to {low + 9}%"
    return details.build(f"Shows you dropped at {where}", "anime", rows, noun="show", hidden=hidden)


def shows_in_genre(conn: sqlite3.Connection, genre: str) -> details.Details:
    """The scored shows behind one genre row of "Genres vs the MAL crowd": the same
    join the genre view averages over, so the count is its `shows_scored`. Your score
    is on each row (the MAL score too), the ones you scored highest first."""
    found = [
        (item, f"You gave it {mine:g}", f"MAL {mean:.2f}", (-mine, -(mine - mean)))
        for item, mine, mean in conn.execute(
            "SELECT sc.item_id, sc.my_score, sc.community_mean FROM rpt_mal_score_vs_community sc "
            "JOIN core_item_tags it ON it.item_id = sc.item_id AND it.source = 'mal' "
            "JOIN core_tags t ON t.tag_id = it.tag_id AND t.tag_kind = 'genre' "
            "WHERE t.name = ?",
            (genre,),
        )
    ]
    rows, hidden = _anime_rows(conn, found)
    return details.build(f"Shows you scored in {genre}", "anime", rows, noun="show", hidden=hidden)
