"""Book candidates from Hardcover."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime
from typing import Any
from urllib.parse import quote

from taste import settings, themes
from taste.recommend import experiments, selection
from taste.recommend.model import (
    MAX_REASON_SEEDS,
    Rec,
    _because,
    _dismissed,
    _genre_leans,
    about_text,
    chance_at_least,
    short_count,
    usual_model,
)
from taste.sources import hardcover

BOOK_MIN_RATINGS = 20  # Hardcover averages from fewer ratings than this are too unsettled


BOOK_URL = "https://hardcover.app/books/{}"


def _book_facts(
    conn: sqlite3.Connection, only: set[int] | None = None
) -> dict[int, dict[str, Any]]:
    """Every book in staging, with genres and authors in the model's slots (`only`: just
    these ids)."""
    facts = {}
    for row in conn.execute("SELECT * FROM stg_hardcover_books"):
        if only is not None and row["book_id"] not in only:
            continue
        authors = [a.get("name") for a in json.loads(row["authors_json"] or "[]")]
        facts[row["book_id"]] = {
            **dict(row),
            "genres": json.loads(row["genres_json"] or "[]"),
            "studios": [a for a in authors if a],  # authors stand where studios do
        }
    return facts


def _book_scored(conn: sqlite3.Connection) -> list[tuple[int, float, float]]:
    """(book id, my stars x2, Hardcover average x2): stars doubled onto the anime model's
    1 to 10 scale, so the same fit and limits apply."""
    return [
        (r[0], r[1] * 2, r[2] * 2)
        for r in conn.execute(
            "SELECT ub.book_id, ub.rating, b.rating FROM stg_hardcover_user_books ub "
            "JOIN stg_hardcover_books b ON b.book_id = ub.book_id "
            "WHERE ub.removed_at IS NULL AND ub.rating IS NOT NULL AND b.rating IS NOT NULL"
        )
    ]


def book_recommendations(
    conn: sqlite3.Connection, now: datetime | None = None, *, full_pool: bool = False
) -> tuple[list[Rec], dict[str, Any]]:
    """Books I don't have, predicted the anime way on doubled stars: the Hardcover average
    shifted (or scaled) by how I usually differ from it, plus genre and author leans.
    Candidates are Hardcover's similar books for the ones I rated highest, plus my Want
    to Read."""
    cfg = settings.get_all(conn)
    facts = _book_facts(conn)
    scored = _book_scored(conn)
    choice = cfg["rec_model_book"]
    auto = choice == "auto"
    if auto:
        choice = selection.auto_choice(conn, "book", scored, facts)
    switches, checks = (
        experiments.plan(conn, "book", scored, facts, now) if choice == "usual" else ({}, {})
    )
    theme_taste = themes.profile(conn) if switches.get("transfer") else None
    model = usual_model(scored, facts, "book")
    if choice == "usual":
        model = experiments.apply(
            conn, "book", model, scored, facts, now,
            dismissal=switches["dismissal"], recency=switches["recency"],
        )  # fmt: skip
    mine = hardcover.my_mean_rating(conn)
    support = hardcover.candidate_support(conn)
    dismissed = _dismissed(conn, "book")
    shelf = dict(
        conn.execute(
            "SELECT book_id, status_id FROM stg_hardcover_user_books WHERE removed_at IS NULL"
        ).fetchall()
    )
    rated = {
        r[0]
        for r in conn.execute(
            "SELECT book_id FROM stg_hardcover_user_books WHERE removed_at IS NULL "
            "AND rating IS NOT NULL"
        )
    }
    wanted = {b for b, status in shelf.items() if status == 1 and b not in rated}
    this_year = (now or datetime.now()).year
    sources: dict[int, list[tuple[float, str, float]]] = {}
    if mine is not None:
        for title, rating, similar in conn.execute(
            "SELECT b.title, ub.rating, b.similar_json FROM stg_hardcover_user_books ub "
            "JOIN stg_hardcover_books b ON b.book_id = ub.book_id "
            "WHERE ub.removed_at IS NULL AND ub.rating > ?",
            (mine,),
        ):
            for position, book_id in enumerate(json.loads(similar or "[]")):
                weight = (rating - mine) / (1 + position / 10)
                sources.setdefault(book_id, []).append((weight, title, rating))
    eligible = {}
    for book_id in set(support) | wanted:
        f = facts.get(book_id)
        if not f or not f.get("details_at") or str(book_id) in dismissed:
            continue  # no details yet (fetched on a later refresh), or dismissed
        if book_id in shelf and book_id not in wanted:
            continue  # read, reading, paused, given up, or already rated
        if f["unavailable_at"] or (f["release_year"] or 0) > this_year:
            continue  # gone from Hardcover, or not out yet
        if f["rating"] is None or (f["ratings_count"] or 0) < BOOK_MIN_RATINGS:
            continue
        eligible[book_id] = f
    chosen = None
    if choice == "usual":
        calibration = selection.calibration(conn, "book", "usual", scored, facts)
        held_out = calibration["selected"]
        if any(switches.values()):
            held_out = experiments.holdout(conn, "book", scored, facts, now, **switches)
        residuals = sorted(mine - guess for _, mine, guess in held_out)
    else:
        crowd = {key: f["rating"] * 2 for key, f in facts.items() if f["rating"] is not None}
        chosen = selection.fit_selected(
            conn, "book", choice, scored, facts, crowd, prediction_ids=tuple(eligible)
        )
        residuals = chosen.residuals
        held_out = selection.calibration(conn, "book", choice, scored, facts)["selected"]
    recs: list[Rec] = []
    for book_id, f in eligible.items():
        predicted = (
            chosen.predict(book_id)
            if chosen
            else model.predict(f["rating"] * 2, f["genres"], f["studios"])
        )
        if theme_taste is not None:
            shared = themes.candidate_themes(conn, "book", str(book_id), f)
            theme_shift = themes.transfer(theme_taste, "book", shared, len(scored))
            predicted = min(10, max(1, predicted + theme_shift))
        stars = round(predicted / 2, 2)
        rec = Rec(
            kind="book",
            item_key=str(book_id),
            title=f["title"],
            score=stars,
            support=round(support.get(book_id, 0.0), 3),
            image_url=f["image_url"],
            url=BOOK_URL.format(quote(f["slug"], safe="")) if f.get("slug") else None,
        )
        parts = [f["studios"][0] if f["studios"] else "", str(f["release_year"] or ""),
                 f"{f['pages']:,} pages" if f["pages"] else ""]  # fmt: skip
        rec.subtitle = " · ".join(p for p in parts if p)
        rec.facts["hardcover_mean"] = f["rating"]
        chance = chance_at_least(predicted, residuals, 8)
        if chance is not None:
            rec.facts["chance_4_plus"] = round(chance, 3)
        rec.facts["about"] = about_text(f.get("description"))
        rec.facts["popularity"] = [
            text
            for text in (
                f"{short_count(f['users_count'])} readers on Hardcover"
                if f.get("users_count")
                else "",
                f"{short_count(f['ratings_count'])} ratings" if f.get("ratings_count") else "",
                f"{short_count(f['users_read_count'])} have read it"
                if f.get("users_read_count")
                else "",
            )
            if text
        ]
        if book_id in wanted:
            rec.badge = "On your Want to Read"
        best = sorted(sources.get(book_id, []), reverse=True)[:MAX_REASON_SEEDS]
        seeds = [(title, rating * 2) for _, title, rating in best]  # wording on the 10 scale
        liked, harsh = _genre_leans(model, f["genres"])
        rec.reasons.extend(_because(seeds, liked, harsh, noun="books"))
        details = [
            f"Hardcover lists it as similar to {t}, which you gave {r:g}★." for _, t, r in best
        ]
        for genre in filter(None, (liked, harsh)):
            details.append(f"You rate {genre} books {model.genre[genre] / 2:+.2f}★ vs your usual.")
        if theme_taste is not None:
            details.append(
                f"Theme adjustment: {theme_shift / 2:+.2f} stars, "
                f"shrunk over {len(scored)} own ratings."
            )
        if chosen:
            details.append(chosen.detail)
        rec.facts["details"] = details
        rec.facts["tune"] = {
            "crowd": f["rating"] * 2,
            "year": f["release_year"] or None,
            "length": f["pages"],
            "popularity": f.get("ratings_count"),
            "genres": list(f["genres"]),
            "saved": book_id in wanted,
            "outside": liked is None,
        }
        recs.append(rec)
    recs.sort(key=lambda r: (-(r.score + 0.08 * math.log1p(r.support)), r.title))
    metrics = {"model_overall_bias": round(model.overall / 2, 3), "rated": len(scored)}
    if auto:
        metrics["auto"] = True  # Auto chose this list's model
    metrics["check"] = selection.crowd_check(held_out, scored)  # shown in Reports
    if chosen:
        metrics["selected_model"] = chosen.metrics
    else:
        metrics.update(checks)
    return (recs if full_pool else recs[: cfg["rec_count"]]), metrics
