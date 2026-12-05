"""The Discover music model, and its check on artists I really did start playing.

An artist's match is how similar it is to the artists I play (Last.fm's similar-artist
lists), with three changes from a plain sum:

- Overplay damping: each artist I play counts by the square root of its share of my
  recent plays, so one artist on heavy repeat doesn't decide the whole list.
- Tag fit: how well the artist's Last.fm tags match the tags of what I play, weighted
  by how much I play it. An artist with no tags yet gets the typical fit.
- Recency: plays count less with age (a 90-day half-life by default), so the list
  follows what I play now.

There are no music ratings to check against, so the check hides the last 90 days of
plays, builds the list from what came before, and counts how many of the artists I
first played (three or more times) in those 90 days it would have suggested, in the
list shown and in the whole saved pool of 400. The plain sum is checked the same way
beside it. The similar-artist lists are today's, a little
newer than the hidden plays, so both numbers lean slightly optimistic.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from statistics import median

from taste import enrich
from taste.recommend.tuning import POOL_MAX as CHECK_POOL  # the whole saved pool

OVERPLAY_DAMPING = 0.5  # an artist I play counts by (its share of my plays) ** this
TAG_BASE = 0.6  # a match keeps this much with no tag fit at all ...
TAG_WEIGHT = 0.4  # ... and gains up to this much for a perfect one
# Tags that say nothing about how an artist sounds.
TAG_STOPLIST = frozenset(
    {"seen live", "favorites", "favourite", "favorite", "my favorite", "awesome", "love",
     "beautiful", "albums i own", "under 2000 listeners", "spotify"}
)  # fmt: skip
CHECK_DAYS = 90
CHECK_MIN_PLAYS = 3  # an artist I "started playing" in the hidden days


@dataclass(frozen=True)
class Candidate:
    key: str
    name: str
    score: float  # the model's match: damped similarity times tag fit
    plain: float  # the plain sum, as before 5.1, for the check and the details line
    tag_fit: float | None  # None: no tags known for this artist
    seeds: list[tuple[float, str, float]]  # (weighted match, seed name, match), best first


def tags_for(conn: sqlite3.Connection, keys: set[str] | None = None) -> dict[str, dict[str, float]]:
    """{artist_key: {tag: weight 0 to 1}}, junk tags left out."""
    tags: dict[str, dict[str, float]] = {}
    for key, tag, count in conn.execute(
        "SELECT artist_key, tag, tag_count FROM stg_lastfm_artist_tags"
    ):
        name = " ".join(str(tag).casefold().split())
        if not name or name in TAG_STOPLIST or (keys is not None and key not in keys):
            continue
        tags.setdefault(key, {})[name] = max(float(count or 0), 0.0) / 100
    return tags


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    shared = sum(value * b[tag] for tag, value in a.items() if tag in b)
    if not shared:
        return 0.0
    norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return shared / norm if norm else 0.0


def taste_tags(
    weights: dict[str, tuple[str, float, int, int]], tags: dict[str, dict[str, float]]
) -> dict[str, float]:
    """My tag profile: each played artist's tags, weighted by its damped play weight."""
    top = max((w[1] for w in weights.values()), default=0.0) or 1.0
    profile: dict[str, float] = {}
    for key, (_, weight, _, _) in weights.items():
        share = (weight / top) ** OVERPLAY_DAMPING
        for tag, value in tags.get(key, {}).items():
            profile[tag] = profile.get(tag, 0.0) + share * value
    return profile


def score_candidates(
    conn: sqlite3.Connection,
    weights: dict[str, tuple[str, float, int, int]],
    seeds: list[str],
    skip: set[str],
    tags: dict[str, dict[str, float]] | None = None,
) -> dict[str, Candidate]:
    """Every artist similar to a seed and not in `skip`, scored by the model."""
    tags = tags_for(conn) if tags is None else tags
    top = weights[seeds[0]][1] if seeds else 1.0
    sims: dict[str, float] = {}
    plain: dict[str, float] = {}
    names: dict[str, str] = {}
    because: dict[str, list[tuple[float, str, float]]] = {}
    for seed in seeds:
        share = weights[seed][1] / top
        damped = share**OVERPLAY_DAMPING
        for similar_key, similar_name, match in conn.execute(
            "SELECT similar_key, similar_name, match FROM stg_lastfm_similar_artists "
            "WHERE artist_key = ?",
            (seed,),
        ):
            if similar_key in skip:
                continue
            sims[similar_key] = sims.get(similar_key, 0.0) + damped * match
            plain[similar_key] = plain.get(similar_key, 0.0) + share * match
            names[similar_key] = similar_name
            because.setdefault(similar_key, []).append((share * match, weights[seed][0], match))
    profile = taste_tags({k: weights[k] for k in seeds}, tags)
    fits = {key: _cosine(tags[key], profile) for key in sims if tags.get(key)}
    typical = median(fits.values()) if fits else 1.0
    best = max(sims.values(), default=0.0) or 1.0
    result = {}
    for key, sim in sims.items():
        fit = fits.get(key)
        value = (sim / best) * (TAG_BASE + TAG_WEIGHT * (typical if fit is None else fit))
        result[key] = Candidate(
            key, names[key], value, plain[key], fit, sorted(because[key], reverse=True)
        )
    return result


def check(
    conn: sqlite3.Connection, now_unix: int, seed_count: int, count: int
) -> dict[str, float | int | None]:
    """How many artists I started playing in the last CHECK_DAYS each ordering would have
    suggested in its first `count`, from the plays before then (see the module doc)."""
    cutoff = now_unix - CHECK_DAYS * 86400
    before = enrich.artist_weights(conn, cutoff, before=True)
    known_before = set(enrich.artist_weights(conn, cutoff, days=36500, before=True))
    after = enrich.artist_weights(conn, now_unix)
    started = {
        key
        for key, (_, _, plays, last) in after.items()
        if key not in known_before and plays >= CHECK_MIN_PLAYS and last >= cutoff
    }
    seeds = sorted(before, key=lambda k: -before[k][1])[:seed_count]
    if not seeds or not started:
        return {"started": len(started), "model_found": None, "plain_found": None}
    candidates = score_candidates(conn, before, seeds, known_before)
    reachable = started & set(candidates)

    def found(field: str, top: int) -> int:
        ranked = sorted(candidates.values(), key=lambda c: (-getattr(c, field), c.key))[:top]
        return sum(c.key in started for c in ranked)

    return {
        "started": len(started),
        "reachable": len(reachable),
        "count": count,
        "model_found": found("score", count),
        "plain_found": found("plain", count),
        # The whole saved pool too: the shown list alone may catch too few to compare.
        "pool": CHECK_POOL,
        "model_in_pool": found("score", CHECK_POOL),
        "plain_in_pool": found("plain", CHECK_POOL),
    }
