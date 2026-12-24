"""For You's tuning: reorder and filter a saved pool of picks, without the network.

Every list's builder saves its whole eligible pool (not only the cards shown), and
each pick carries the few numbers tuning needs in `facts["tune"]`:

- crowd: the crowd's score on the 1 to 10 scale (books' stars doubled)
- year, length (episodes, minutes, or pages), popularity (members, votes, ratings,
  or listeners), genres, and for anime its media type and whether it is a sequel
- saved: on my Plan to Watch, watchlist, or Want to Read
- outside: none of its genres is one I lean toward (a wild card candidate)

Defaults reproduce the builders' own order (predicted score plus a little for how
strongly my favorites point at a pick), so the sliders start where the lists were.
Qt-free and quick: For You calls `apply` on the UI thread while a slider moves.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field, fields, replace
from statistics import mean, pstdev
from typing import Any

from taste.db import utc_now
from taste.recommend.model import Rec

RATED = ("anime", "film", "tv", "book")
# The newest run of a list keeps its whole pool (up to this many picks, best first, plus
# everything on my Plan to Watch, watchlist, or Want to Read), so tuning can reorder and
# filter it without recomputing. Older runs keep only the cards they showed.
POOL_MAX = 400
TUNED_LISTS = (*RATED, "music_discover", "music_rediscover", "everything")
STATE_KEY = "rec_tuning:{}"

# How much each slider can move a pick, in points on the 1 to 10 scale, at its end.
SUPPORT_WEIGHT = {"anime": 0.15, "film": 0.15, "tv": 0.15, "book": 0.16}  # as the builders
DISCOVERY_WEIGHT = 0.6  # per standard deviation of (log) popularity
ERA_WEIGHT = 0.5  # per standard deviation of release year
BOOST = 0.6  # a boosted genre
BOOST_MOST = 1.0  # however many boosted genres a pick has
WILD_CHOICES = {"off": 0, "10": 10, "5": 5}
ORDERS = ("balanced", "best", "rotation")  # Across media's order, as settings.MIX_BALANCE
CROSS_SHIFT = 0.5  # Across media orders by cross support; a point of shift counts half
WILD_MIN_CHANCE = 0.3  # a wild card still has this chance of an 8 or more, when known
SHIFT_WORTH_A_WORD = 0.25  # a control that moved a pick this much is named on its card

SAVED_WORDS = {
    "anime": "Plan to Watch",
    "film": "watchlist",
    "tv": "watchlist",
    "book": "Want to Read",
}


@dataclass
class Tuning:
    """One list's controls. Every field has a safe default and a checked range."""

    taste: float = 1.0  # 0 is the crowd's score alone, 2 doubles how I usually differ
    discovery: float = 0.0  # -1 favors well-known picks, 1 lesser-known ones
    era: float = 0.0  # -1 favors older titles, 1 newer ones
    wild: str = "5"  # wild card slots: off, 1 in 10, or 1 in 5
    boost: list[str] = field(default_factory=list)  # genres or tags to lift
    block: list[str] = field(default_factory=list)  # genres or tags never to show
    min_crowd: float = 0.0  # on the medium's own scale (books in stars); 0 is no limit
    max_length: int = 0  # episodes, minutes, or pages; 0 is no limit
    sequels: bool = True  # anime only: sequels and other seasons
    saved: bool = True  # Plan to Watch, watchlist, Want to Read
    order: str = "balanced"  # Across media: balanced, best (first), or rotation
    # Show each card's score and how well it fits, and its "Behind the score" numbers.
    # Display choices, not controls: Reset keeps them, and they don't make a list count as
    # tuned.
    show_match: bool = True
    show_details: bool = True


RANGES = {"taste": (0.0, 2.0), "discovery": (-1.0, 1.0), "era": (-1.0, 1.0)}


def defaults(kind: str) -> Tuning:
    tuning = Tuning()
    if kind == "music_rediscover":
        tuning.wild = "off"  # artists I already know: nothing to be wild about
    return tuning


def _clean(kind: str, raw: Any) -> Tuning:
    """A stored value read back safely: anything damaged or out of range is the default."""
    base = defaults(kind)
    if not isinstance(raw, dict):
        return base
    values = asdict(base)
    for f in fields(Tuning):
        if f.name not in raw:
            continue
        value, default = raw[f.name], values[f.name]
        if isinstance(default, bool):
            if isinstance(value, bool):
                values[f.name] = value
        elif isinstance(default, float):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                low, high = RANGES.get(f.name, (0.0, 10.0))
                if math.isfinite(value):
                    values[f.name] = min(max(float(value), low), high)
        elif isinstance(default, int):
            if isinstance(value, int) and not isinstance(value, bool):
                values[f.name] = min(max(value, 0), 100_000)
        elif isinstance(default, str):
            allowed = ORDERS if f.name == "order" else WILD_CHOICES
            if isinstance(value, str) and value in allowed:  # a damaged list isn't hashable
                values[f.name] = value
        elif isinstance(default, list) and isinstance(value, list):
            values[f.name] = sorted({v.strip() for v in value if isinstance(v, str) and v.strip()})[
                :50
            ]
    return Tuning(**values)


def load(conn: sqlite3.Connection, kind: str) -> Tuning:
    row = conn.execute(
        "SELECT state_value FROM app_state WHERE state_key = ?", (STATE_KEY.format(kind),)
    ).fetchone()
    if row is None:
        # The choices made in Settings before the panel existed.
        tuning = defaults(kind)
        if kind == "everything":
            tuning.order = _old_order(conn)
        if kind == "anime":
            tuning.saved = _old_plan_to_watch(conn)
        return tuning
    try:
        raw = json.loads(row[0])
    except (TypeError, ValueError, RecursionError):
        return defaults(kind)
    return _clean(kind, raw)


def save(conn: sqlite3.Connection, kind: str, tuning: Tuning) -> None:
    """Store one list's controls (a reset stores the defaults)."""
    if kind not in TUNED_LISTS:
        raise ValueError(f"No tuning for the list {kind!r}.")
    value = json.dumps(asdict(_clean(kind, asdict(tuning))), sort_keys=True)
    conn.execute(
        "INSERT INTO app_state (state_key, state_value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT (state_key) DO UPDATE SET state_value = excluded.state_value, "
        "updated_at = excluded.updated_at",
        (STATE_KEY.format(kind), value, utc_now()),
    )


def is_default(kind: str, tuning: Tuning) -> bool:
    """The sliders and filters are where they start (what the cards show doesn't count)."""
    cleaned = replace(_clean(kind, asdict(tuning)), show_match=True, show_details=True)
    return asdict(cleaned) == asdict(defaults(kind))


# -- reordering --------------------------------------------------------------


def _ten(kind: str, value: float | None) -> float | None:
    """A score on the 1 to 10 scale: books are stars."""
    if value is None:
        return None
    return value * 2 if kind == "book" else value


def _z(values: dict[str, float]) -> dict[str, float]:
    if len(values) < 2:
        return dict.fromkeys(values, 0.0)
    center, spread = mean(values.values()), pstdev(values.values())
    if spread <= 1e-9:
        return dict.fromkeys(values, 0.0)
    return {key: (value - center) / spread for key, value in values.items()}


def _matches(rec: Rec, names: list[str]) -> list[str]:
    """The listed genres or tags this pick has, compared without case."""
    wanted = {n.casefold(): n for n in names}
    have = {g.casefold() for g in (rec.facts.get("tune") or {}).get("genres") or []}
    return [wanted[n] for n in wanted if n in have]


def keep(kind: str, rec: Rec, tuning: Tuning) -> bool:
    """Whether the filters let a pick through."""
    tune = rec.facts.get("tune", {})
    if tuning.block and _matches(rec, tuning.block):
        return False
    if tuning.min_crowd and kind in RATED:
        crowd = tune.get("crowd")
        limit = _ten(kind, tuning.min_crowd)
        if crowd is None or crowd < limit:
            return False
    if tuning.max_length and kind in RATED:
        length = tune.get("length")
        if length and length > tuning.max_length:
            return False
    if not tuning.sequels and tune.get("sequel"):
        return False
    return not (not tuning.saved and tune.get("saved"))


@dataclass
class Ranked:
    rec: Rec
    value: float  # the order: higher first
    shifts: dict[str, float]  # how far each control moved it, in points


def _rank(kind: str, recs: list[Rec], tuning: Tuning) -> list[Ranked]:
    """Order a rated list's pool. Defaults give the builder's own order."""
    popularity = {
        r.item_key: math.log1p(r.facts["tune"]["popularity"])
        for r in recs
        if r.facts.get("tune", {}).get("popularity")
    }
    years = {
        r.item_key: float(r.facts["tune"]["year"])
        for r in recs
        if r.facts.get("tune", {}).get("year")
    }
    # Across media, each medium's popularity is compared with its own: MAL counts its users
    # in hundreds of thousands and Hardcover its readers in hundreds, so in one pile the
    # slider moved whole media instead of picks.
    pop_z, year_z = {}, _z(years)
    for medium in {r.kind for r in recs} if kind == "everything" else {None}:
        theirs = {r.item_key for r in recs if medium is None or r.kind == medium}
        pop_z.update(_z({key: value for key, value in popularity.items() if key in theirs}))
    ranked = []
    for rec in recs:
        medium = rec.kind if kind == "everything" else kind
        tune = rec.facts.get("tune") or {}
        # Discover music has no ratings: its model's match, scaled up, stands in.
        predicted = tune.get("value")
        if predicted is None:
            predicted = _ten(medium, rec.score) or 0.0
        crowd = tune.get("crowd")
        support = SUPPORT_WEIGHT.get(medium, 0.15) * math.log1p(max(rec.support or 0.0, 0.0))
        shifts = {}
        if crowd is not None and tuning.taste != 1.0:
            shifts["taste"] = (tuning.taste - 1.0) * (predicted - crowd)
        if tuning.discovery:
            shifts["discovery"] = -tuning.discovery * (
                DISCOVERY_WEIGHT * pop_z.get(rec.item_key, 0.0) + support
            )
        if tuning.era:
            shifts["era"] = tuning.era * ERA_WEIGHT * year_z.get(rec.item_key, 0.0)
        boosted = _matches(rec, tuning.boost) if tuning.boost else []
        if boosted:
            shifts["boost"] = min(BOOST * len(boosted), BOOST_MOST)
        ranked.append(Ranked(rec, predicted + support + sum(shifts.values()), shifts))
    ranked.sort(key=lambda r: (-r.value, r.rec.title, r.rec.item_key))
    return ranked


def _why(kind: str, ranked: Ranked, tuning: Tuning) -> list[str]:
    """Plain words for the controls that moved this pick, so its card says why."""
    words = []
    shifts = ranked.shifts
    if abs(shifts.get("taste", 0)) >= SHIFT_WORTH_A_WORD:
        if tuning.taste > 1:
            words.append("your own taste counts extra")
        else:
            words.append("what other people think counts extra")
    if abs(shifts.get("discovery", 0)) >= SHIFT_WORTH_A_WORD:
        # The slider and the move together say how known the pick is: moved up while asking
        # for well-known picks means many people know it, moved down means few do.
        if tuning.discovery > 0:
            lesser = shifts["discovery"] > 0
            words.append("you asked for lesser-known picks" if lesser else "lots of people know it")
        else:
            known = shifts["discovery"] > 0
            words.append("lots of people know it" if known else "you asked for well-known picks")
    if abs(shifts.get("era", 0)) >= SHIFT_WORTH_A_WORD:
        words.append(f"you asked for {'newer' if tuning.era > 0 else 'older'} titles")
    if shifts.get("boost"):
        boosted = _matches(ranked.rec, tuning.boost)
        words.append(f"you boosted {' and '.join(boosted).lower()}")
    if not words:
        return []
    direction = "Moved up" if sum(shifts.values()) > 0 else "Moved down"
    return [f"{direction} because {' and '.join(words)}."]


def _wild_ok(rec: Rec) -> bool:
    tune = rec.facts.get("tune", {})
    chance = rec.facts.get("chance_8_plus", rec.facts.get("chance_4_plus"))
    return bool(tune.get("outside")) and (chance is None or chance >= WILD_MIN_CHANCE)


def _with_wild_cards(ranked: list[Ranked], count: int, every: int) -> list[Ranked]:
    """Every `every`th card is the best wild card left: a pick outside my usual genres
    or less known, still with a fair chance of an 8+. It comes from further down the
    pool, never from the cards already shown."""
    if not every or count < every:
        return ranked[:count]
    regular = list(ranked)
    shown: list[Ranked] = []
    used: set[str] = set()
    wild_pool = [r for r in ranked[count:] if _wild_ok(r.rec)]
    for position in range(1, count + 1):
        if position % every == 0 and wild_pool:
            pick = wild_pool.pop(0)
            shown.append(replace(pick, rec=_as_wild(pick.rec)))
            used.add(pick.rec.item_key)
            continue
        while regular and regular[0].rec.item_key in used:
            regular.pop(0)
        if not regular:
            break
        pick = regular.pop(0)
        used.add(pick.rec.item_key)
        shown.append(pick)
    return shown


def _as_wild(rec: Rec) -> Rec:
    reason = "Wild card: not your usual kind of thing, but you might still like it."
    return replace(
        rec,
        badge=rec.badge or "Wild card",
        reasons=[reason, *rec.reasons],
        facts={**rec.facts, "wild_card": True},
    )


def apply(kind: str, pool: list[Rec], tuning: Tuning | None, count: int) -> list[Rec]:
    """The cards a list shows: its pool filtered, reordered, with wild cards, cut to
    `count`. Each card's reasons gain a line when a control moved it."""
    tuning = defaults(kind) if tuning is None else tuning
    kept = [r for r in pool if keep(kind, r, tuning)]
    if kind == "music_rediscover":
        return _boosted_first(kept, tuning)[:count]  # most played first, as built
    if kind == "everything":
        return _hide_match(_arrange_everything(kept, tuning, count), tuning)
    ranked = _rank(kind, kept, tuning)
    shown = _with_wild_cards(ranked, count, WILD_CHOICES[tuning.wild])
    result = []
    for rank, item in enumerate(shown, 1):
        why = _why(kind, item, tuning)
        rec = item.rec
        if why:
            rec = replace(rec, reasons=[*rec.reasons, *why])
        if kind == "music_discover" and "match_label" in rec.facts:
            rec = replace(rec, facts={**rec.facts, "match_label": _third(rank, len(shown))})
        result.append(rec)
    return _hide_match(result, tuning)


def _hide_match(recs: list[Rec], tuning: Tuning) -> list[Rec]:
    """Marks for what a list's cards leave out: with scores off, the score, how likely I'd
    love it, and the match words; with details off, "Behind the score"."""
    marks = {}
    if not tuning.show_match:
        marks["hide_match"] = True
    if not tuning.show_details:
        marks["hide_details"] = True
    if not marks:
        return recs
    return [replace(rec, facts={**rec.facts, **marks}) for rec in recs]


def _third(rank: int, total: int) -> str:
    """Discover music's label by place in the list, as music.py gives it."""
    if rank <= math.ceil(total / 3):
        return "Strong match"
    if rank <= math.ceil(2 * total / 3):
        return "Good match"
    return "Worth a try"


def _boosted_first(recs: list[Rec], tuning: Tuning) -> list[Rec]:
    if not tuning.boost:
        return recs
    return sorted(recs, key=lambda r: not _matches(r, tuning.boost))  # stable


def genre_choices(pool: list[Rec]) -> list[tuple[str, int]]:
    """The genres or tags in a pool with how many picks have each, most common first,
    for the panel's boost and block lists."""
    counts: dict[str, int] = {}
    for rec in pool:
        for g in (rec.facts.get("tune") or {}).get("genres") or []:
            counts[g] = counts.get(g, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))


def _old_order(conn: sqlite3.Connection) -> str:
    from taste import settings

    value = settings.get(conn, "mix_balance")
    return value if value in ORDERS else "balanced"


def _old_plan_to_watch(conn: sqlite3.Connection) -> bool:
    from taste import settings

    return bool(settings.get(conn, "rec_include_plan_to_watch"))


def _arrange_everything(pool: list[Rec], tuning: Tuning, count: int) -> list[Rec]:
    """Across media's shared controls: the same sliders, applied as a nudge to cross
    support (each pick's prediction is its own medium's), then its own balancing."""
    from taste.recommend import everything

    if not any("medium_ratings" in r.facts for r in pool):
        return pool[:count]  # saved before pools were: shown as it was saved
    moved = any((tuning.taste != 1.0, tuning.discovery, tuning.era, tuning.boost))
    if not moved:
        return everything.arrange(pool, count, tuning.order, tuning.wild != "off")
    ranked = {r.rec.item_key: r for r in _rank("everything", pool, tuning)}
    # Support the builder already counted (rec.support) is not cross support: take it out.
    nudge = {key: CROSS_SHIFT * sum(item.shifts.values()) for key, item in ranked.items()}

    def order(rec: Rec) -> tuple:
        value = rec.facts.get("cross_support", 0.0) + nudge.get(rec.item_key, 0.0)
        return (-value, everything.MEDIUM_ORDER.get(rec.kind, 9), rec.item_key)

    shown = everything.arrange(pool, count, tuning.order, tuning.wild != "off", order)
    result = []
    for rec in shown:
        why = _why("everything", ranked[rec.item_key], tuning) if rec.item_key in ranked else []
        result.append(replace(rec, reasons=[*rec.reasons, *why]) if why else rec)
    return result
