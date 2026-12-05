"""Rating-model signals and comparable holdouts: learning from Not interested (on by
default since 5.1), weighting recent ratings, and borrowing themes for TV and books.

Since 5.1 the last two default to Auto: each list checks the signal on its own held-out
ratings (the five folds) and uses it only when it lowers the error by HELP_MARGIN."""

from __future__ import annotations

import calendar
import sqlite3
from collections import Counter
from datetime import date, datetime, timezone

from taste import settings, themes
from taste.recommend.hidden import own_dismissals
from taste.recommend.model import (
    DEFAULT_SHRINKAGE,
    MIN_RESIDUALS,
    SLOPE_MIN_SHOWS,
    Shrinkage,
    TasteModel,
    build_model,
    usual_model,
)

RECENT_WEIGHT = 1.25
DISMISSAL_STRENGTH = 0.3
HELP_MARGIN = 0.01  # Auto turns a signal on when it cuts the held-out error by 1%
TRANSFER_MEDIA = ("tv", "book")


def _dates(conn: sqlite3.Connection, kind: str) -> dict[int, str]:
    # The source's own id says the medium. The item's media type doesn't: a TMDB film
    # recorded as the same item as a MAL show has the show's.
    source, id_type = {
        "anime": ("mal", "mal_anime_id"),
        "film": ("tmdb", "tmdb_movie_id"),
        "tv": ("tmdb", "tmdb_tv_id"),
        "book": ("hardcover", "hardcover_book_id"),
    }[kind]
    return {
        int(key): stamp
        for key, stamp in conn.execute(
            "SELECT x.external_id, r.source_updated_at FROM core_ratings r "
            "JOIN core_item_external_ids x ON x.item_id = r.item_id AND x.source = r.source "
            "WHERE r.source = ? AND x.id_type = ?",
            (source, id_type),
        )
        if key.isdigit() and stamp
    }


def dropped(conn: sqlite3.Connection, kind: str) -> set[str]:
    """Anime I dropped and books I didn't finish or set aside, without a rating: a
    rating already says what I thought, so only unrated ones add a signal."""
    if kind == "anime":
        query = (
            "SELECT mal_anime_id FROM stg_mal_list_entries WHERE removed_at IS NULL "
            "AND status = 'dropped' AND score IS NULL"
        )
    elif kind == "book":
        query = (
            "SELECT book_id FROM stg_hardcover_user_books WHERE removed_at IS NULL "
            "AND status_id IN (5, 6) AND rating IS NULL"
        )
    else:
        return set()
    return {str(r[0]) for r in conn.execute(query)}


def weighted_model(
    scored: list[tuple], facts: dict, weights: dict[int, float],
    shrinkage: Shrinkage = DEFAULT_SHRINKAGE,
) -> TasteModel:  # fmt: skip
    """The same fit, with explicit sample weights and the same shrinkage."""
    if not scored:
        return build_model(scored, facts, shrinkage)
    total = sum(weights.get(k, 1) for k, _, _ in scored)

    def average(values):
        return sum(value * weights.get(key, 1) for key, value in values) / total

    overall = average([(key, mine - crowd) for key, mine, crowd in scored])
    model = TasteModel(overall, {}, {}, {}, people_weight=shrinkage.people_weight,
                       shrinkage=shrinkage)  # fmt: skip
    if len(scored) >= SLOPE_MIN_SHOWS:
        mx = average([(key, crowd) for key, _, crowd in scored])
        my = average([(key, mine) for key, mine, _ in scored])
        spread = sum(weights.get(k, 1) * (crowd - mx) ** 2 for k, _, crowd in scored)
        if spread:
            model.slope = (
                sum(weights.get(k, 1) * (crowd - mx) * (mine - my) for k, mine, crowd in scored)
                / spread
            )
            model.intercept = my - model.slope * mx
    for slot, shrink in (("genres", shrinkage.genre), ("studios", shrinkage.people)):
        sums, counts = Counter(), Counter()
        for key, mine, crowd in scored:
            for name in facts.get(key, {}).get(slot, []):
                sums[name] += weights.get(key, 1) * (mine - model.base(crowd))
                counts[name] += weights.get(key, 1)
        leans = {name: value / (counts[name] + shrink) for name, value in sums.items()}
        if slot == "genres":
            model.genre = leans
            model.genre_counts = dict(
                Counter(g for key, _, _ in scored for g in facts.get(key, {}).get(slot, []))
            )
        else:
            model.studio = leans
    return model


def apply(
    conn: sqlite3.Connection,
    kind: str,
    model: TasteModel,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
    *,
    dismissal: bool | None = None,
    recency: bool | None = None,
) -> TasteModel:
    """Return the original model when off. Never write these signals into ratings."""
    dismissal = settings.get(conn, "rec_dismissal_signal") if dismissal is None else dismissal
    recency = settings.get(conn, "rec_recent_ratings") == "on" if recency is None else recency
    if recency:
        reference = now or datetime.now(timezone.utc)
        today = reference.date() if isinstance(reference, datetime) else reference
        cutoff = date(
            today.year - 2,
            today.month,
            min(today.day, calendar.monthrange(today.year - 2, today.month)[1]),
        ).isoformat()
        weights = {
            key: RECENT_WEIGHT
            for key, stamp in _dates(conn, kind).items()
            if cutoff <= stamp[:10] <= today.isoformat()
        }
        model = weighted_model(scored, facts, weights, model.shrinkage)
    if dismissal:
        genre, people = Counter(), Counter()
        # Only what I dismissed myself, not the seasons and aliases that hides, and
        # what I dropped without rating it.
        for key in own_dismissals(conn, kind) | dropped(conn, kind):
            f = facts.get(int(key), {}) if key.isdigit() else {}
            genre.update(set(f.get("genres", [])))
            people.update(set(f.get("studios", [])))
        model = TasteModel(
            model.overall,
            dict(model.genre),
            dict(model.genre_counts),
            dict(model.studio),
            model.intercept,
            model.slope,
            model.people_weight,
            model.shrinkage,
        )
        for counts, leans, shrink in (
            (genre, model.genre, model.shrinkage.genre),
            (people, model.studio, model.shrinkage.people),
        ):
            for name, count in counts.items():
                leans[name] = leans.get(name, 0) - DISMISSAL_STRENGTH * count / (count + shrink)
    return model


def residuals(
    conn: sqlite3.Connection,
    kind: str,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
    transfer: bool | None = None,
    **switches,
) -> list[float]:
    return [
        mine - guess
        for _, mine, guess in holdout(conn, kind, scored, facts, now, transfer, **switches)
    ]


def holdout(
    conn: sqlite3.Connection,
    kind: str,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
    transfer: bool | None = None,
    **switches,
) -> list[tuple[int, float, float]]:
    """(key, my score, prediction) for each rated title, predicted by Usual with these
    signals fitted on the other four folds."""
    if len(scored) < MIN_RESIDUALS:
        return []
    use_transfer = (
        settings.get(conn, "rec_theme_transfer") == "on" if transfer is None else transfer
    )
    use_transfer = use_transfer and kind in TRANSFER_MEDIA
    evidence = themes.load(conn) if use_transfer else None  # read once, not once per fold
    result = []
    for fold in range(5):
        train = [row for row in scored if row[0] % 5 != fold]
        model = apply(conn, kind, usual_model(train, facts, kind), train, facts, now, **switches)
        held_out = {k for k, _, _ in scored if k % 5 == fold}
        taste = (
            themes.profile(conn, themes.excluded_items(conn, kind, held_out), evidence)
            if use_transfer
            else None
        )
        for key, mine, crowd in scored:
            if key % 5 == fold:
                f = facts.get(key, {})
                prediction = model.predict(crowd, f.get("genres", []), f.get("studios", []))
                if taste is not None:
                    tags = themes.candidate_themes(conn, kind, str(key), f)
                    prediction = min(
                        10, max(1, prediction + themes.transfer(taste, kind, tags, len(train)))
                    )
                result.append((key, mine, prediction))
    return result


def _helps(check: dict) -> bool:
    on, off = check["on"]["mae"], check["off"]["mae"]
    return on is not None and off is not None and on < off * (1 - HELP_MARGIN)


def _switch(conn: sqlite3.Connection, key: str, check: dict) -> dict:
    """The check, with the setting and whether this list uses the signal."""
    setting = settings.get(conn, key)
    return {
        "setting": setting,
        "enabled": setting == "on" or (setting == "auto" and _helps(check)),
        **check,
    }


def metrics(
    conn: sqlite3.Connection,
    kind: str,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
) -> dict:
    def check(dismissal, recency):
        errors = residuals(
            conn, kind, scored, facts, now, dismissal=dismissal, recency=recency, transfer=False
        )
        return {
            "count": len(errors),
            "mae": round(sum(map(abs, errors)) / len(errors), 3) if errors else None,
        }

    off = check(False, False)
    return {
        "experiments": {
            "dismissal": {
                "enabled": settings.get(conn, "rec_dismissal_signal"),
                "off": off,
                "on": check(True, False),
            },
            "recency": _switch(conn, "rec_recent_ratings", {"off": off, "on": check(False, True)}),
        }
    }


def transfer_metrics(
    conn: sqlite3.Connection,
    kind: str,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
) -> dict:
    checks = {}
    for on in (False, True):
        errors = residuals(
            conn, kind, scored, facts, now, dismissal=False, recency=False, transfer=on
        )
        checks["on" if on else "off"] = {
            "count": len(errors),
            "mae": round(sum(map(abs, errors)) / len(errors), 3) if errors else None,
        }
    return _switch(conn, "rec_theme_transfer", checks)


def plan(
    conn: sqlite3.Connection,
    kind: str,
    scored: list[tuple],
    facts: dict,
    now: datetime | date | None = None,
) -> tuple[dict[str, bool], dict]:
    """For a list on Usual: which signals it uses, and the checks that decided, saved
    with the list as its metrics. Each check is run once, here."""
    found = metrics(conn, kind, scored, facts, now)
    switches = {
        "dismissal": bool(settings.get(conn, "rec_dismissal_signal")),
        "recency": found["experiments"]["recency"]["enabled"],
        "transfer": False,
    }
    if kind in TRANSFER_MEDIA:
        found["theme_transfer"] = transfer_metrics(conn, kind, scored, facts, now)
        switches["transfer"] = found["theme_transfer"]["enabled"]
    return switches, found
