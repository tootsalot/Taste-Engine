"""Fit a selected model and reuse unchanged training-only calibration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from statistics import mean
from typing import Any

from taste import recommend, settings
from taste.db import utc_now
from taste.recommend import candidates
from taste.recommend.candidates import Facts, Rows
from taste.recommend.model import MIN_RESIDUALS, whole_score

# Changes when Usual's predictions change (5.1: films, TV, and books fit their own
# shrinkage), so saved checks made by the older Usual are made again.
USUAL_VERSION = 2


@dataclass(frozen=True)
class SelectedModel:
    predict: Callable[[int], float]
    residuals: list[float]
    metrics: dict[str, Any]
    detail: str


def _fingerprint(conn: sqlite3.Connection, medium: str, name: str, rows: Rows, facts: Facts) -> str:
    rated = {key for key, _, _ in rows}
    metadata = {}
    for key in sorted(rated):
        fact = facts.get(key, {})
        values = {field: fact.get(field, []) for field in ("genres", "studios")}
        if name in ("details", "blend"):
            categories, numeric = candidates.detail_features(fact, medium)
            values["details"] = [sorted(categories), numeric]
        if medium == "book" and name in ("similar", "blend"):
            values["links"] = sorted(
                target
                for target in json.loads(fact.get("similar_json") or "[]")
                if isinstance(target, int) and target in rated
            )
        metadata[key] = values
    links = []
    if medium == "anime" and name in ("similar", "blend"):
        links = sorted(
            tuple(row)
            for row in conn.execute(
                "SELECT mal_anime_id, recommended_id, num_recommendations "
                "FROM stg_mal_anime_recommendations WHERE num_recommendations > 0"
            )
            if row[0] in rated and row[1] in rated
        )
    payload = [recommend.MODEL_SET_VERSION, USUAL_VERSION, medium, name, rows, metadata, links]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _read_predictions(payload: str, rows: Rows) -> dict[str, list] | None:
    """A damaged cache is disposable; it must never supply invalid accuracy data."""
    try:
        result = json.loads(payload)
    except (TypeError, ValueError, RecursionError):
        return None
    expected = [row for fold in range(5) for row in rows if row[0] % 5 == fold]
    if len(rows) < MIN_RESIDUALS:
        expected = []
    if not isinstance(result, dict):
        return None
    for name in ("selected", "usual"):
        predictions = result.get(name)
        if not isinstance(predictions, list) or len(predictions) != len(expected):
            return None
        for value, (key, mine, _) in zip(predictions, expected, strict=True):
            if not isinstance(value, list) or len(value) != 3 or value[:2] != [key, mine]:
                return None
            if type(value[0]) is not int or isinstance(value[1], bool):
                return None
            guess = value[2]
            if isinstance(guess, bool) or not isinstance(guess, (float, int)):
                return None
            if not 1 <= guess <= 10:
                return None
    return result


def summary(rows: Rows, selected: list, usual: list) -> dict[str, Any]:
    """Describe the lab's predictions without changing the model's score scale."""
    from taste.recommend import lab

    result = dict.fromkeys(("within_one", "top_hits", "verdict", "interval"))
    result["count"] = len(rows)
    if not selected:
        return result
    errors = [abs(mine - guess) for _, mine, guess in selected]
    usual_errors = [abs(mine - guess) for _, mine, guess in usual]
    _, interval = lab.paired_bootstrap(errors, usual_errors)
    result.update(
        within_one=sum(error <= 1 for error in errors) / len(errors),
        top_hits=lab.top_hits(selected),
        verdict="better" if interval[1] < 0 else "worse" if interval[0] > 0 else "same",
        interval=list(interval),
    )
    return result


def _summary_fingerprint(value: dict, predictions: dict) -> str:
    encoded = json.dumps(
        [predictions["selected"], predictions["usual"], value],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _valid_summary(value: Any, rows: Rows, predictions: dict) -> bool:
    from taste.recommend import lab

    if not isinstance(value, dict) or type(value.get("count")) is not int:
        return False
    if set(value) != {"count", "within_one", "top_hits", "verdict", "interval"}:
        return False
    if value["count"] != len(rows):
        return False
    if len(rows) < MIN_RESIDUALS:
        empty = all(
            value.get(key) is None for key in ("within_one", "top_hits", "verdict", "interval")
        )
        return empty and predictions.get("summary_fingerprint") == _summary_fingerprint(
            value, predictions
        )
    for key in ("within_one", "top_hits"):
        fraction = value.get(key)
        if isinstance(fraction, bool) or not isinstance(fraction, (float, int)):
            return False
        if not 0 <= fraction <= 1:
            return False
    selected = predictions["selected"]
    within = sum(abs(mine - guess) <= 1 for _, mine, guess in selected) / len(selected)
    if value["within_one"] != within or value["top_hits"] != lab.top_hits(selected):
        return False
    interval = value.get("interval")
    if not isinstance(interval, (tuple, list)) or len(interval) != 2:
        return False
    for endpoint in interval:
        if isinstance(endpoint, bool) or not isinstance(endpoint, (float, int)):
            return False
        if not -9 <= endpoint <= 9:
            return False
    low, high = interval
    if low > high:
        return False
    expected = "better" if high < 0 else "worse" if low > 0 else "same"
    return value.get("verdict") == expected and predictions.get(
        "summary_fingerprint"
    ) == _summary_fingerprint(value, predictions)


def saved_calibration(
    conn: sqlite3.Connection, medium: str, name: str, rows: Rows, facts: Facts
) -> dict | None:
    """Read matching predictions only. Invalid or old summaries need a worker to rebuild."""
    fingerprint = _fingerprint(conn, medium, name, rows, facts)
    pending = _deferred.get()
    waiting = pending.get((medium, name)) if pending is not None else None
    if waiting is not None and waiting[0] == fingerprint:
        cached = (waiting[1],)  # found earlier in this build, not saved yet
    else:
        cached = conn.execute(
            "SELECT predictions_json FROM rec_model_calibrations "
            "WHERE medium = ? AND model_name = ? AND fingerprint = ?",
            (medium, name, fingerprint),
        ).fetchone()
    predictions = _read_predictions(cached[0], rows) if cached is not None else None
    if predictions is not None and not _valid_summary(
        predictions.get("summary"), rows, predictions
    ):
        predictions["summary"] = None
    return predictions


def calibration(conn: sqlite3.Connection, medium: str, name: str, rows: Rows, facts: Facts) -> dict:
    """Reuse held-out predictions and their summary, without fitting candidate titles.

    Usual has its own cache entry. Other models reuse that baseline when available;
    older caches can gain plain accuracy words without refitting their predictions.
    """
    fit = {
        "usual": candidates.fit_usual,
        "details": candidates.fit_details,
        "similar": candidates.fit_similar,
        "blend": candidates.fit_blend,
    }[name]
    predictions = saved_calibration(conn, medium, name, rows, facts)
    if predictions is not None and predictions.get("summary") is not None:
        return predictions
    if predictions is None:
        context = candidates.Context(
            conn, medium, {key: crowd for key, _, crowd in rows}, date(1970, 1, 1)
        )
        if name == "usual":
            usual = candidates.holdout_predictions(rows, facts, context, fit)
            selected = usual
        else:
            selected = candidates.holdout_predictions(rows, facts, context, fit)
            baseline = saved_calibration(conn, medium, "usual", rows, facts)
            usual = (
                baseline["selected"]
                if baseline is not None
                else candidates.holdout_predictions(rows, facts, context, candidates.fit_usual)
            )
        predictions = {
            "selected": [list(row) for row in selected],
            "usual": [list(row) for row in usual],
        }
    predictions["summary"] = summary(rows, predictions["selected"], predictions["usual"])
    predictions["summary_fingerprint"] = _summary_fingerprint(predictions["summary"], predictions)
    row = (_fingerprint(conn, medium, name, rows, facts), json.dumps(predictions), utc_now())
    pending = _deferred.get()
    if pending is not None:
        pending[(medium, name)] = row
    else:
        _write_calibration(conn, medium, name, row)
    return predictions


# Calibrations found while a refresh builds its lists, keyed (medium, model name), each
# (fingerprint, predictions JSON, time). The build runs with no write lock held, and
# these are saved with the lists afterwards (write_calibrations), in one short write.
_deferred: ContextVar[dict[tuple[str, str], tuple[str, str, str]] | None] = ContextVar(
    "deferred_calibrations", default=None
)


@contextmanager
def deferred_calibrations() -> Iterator[dict[tuple[str, str], tuple[str, str, str]]]:
    """Hold calibrations in memory instead of writing them, and read them back from
    there, until write_calibrations saves them. Per thread (a context variable)."""
    pending: dict[tuple[str, str], tuple[str, str, str]] = {}
    token = _deferred.set(pending)
    try:
        yield pending
    finally:
        _deferred.reset(token)


def write_calibrations(
    conn: sqlite3.Connection, pending: dict[tuple[str, str], tuple[str, str, str]]
) -> None:
    for (medium, name), row in pending.items():
        _write_calibration(conn, medium, name, row)


def _write_calibration(
    conn: sqlite3.Connection, medium: str, name: str, row: tuple[str, str, str]
) -> None:
    conn.execute(
        "INSERT INTO rec_model_calibrations "
        "(medium, model_name, fingerprint, predictions_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (medium, model_name) DO UPDATE SET fingerprint = excluded.fingerprint, "
        "predictions_json = excluded.predictions_json, updated_at = excluded.updated_at",
        (medium, name, *row),
    )


def fit_selected(
    conn: sqlite3.Connection,
    medium: str,
    name: str,
    rows: Rows,
    facts: Facts,
    crowd: dict[int, float],
    *,
    prediction_ids: Sequence[int] | None = None,
) -> SelectedModel:
    """Fit candidate predictions and reuse the separate five-fold calibration."""
    fit = {
        "details": candidates.fit_details,
        "similar": candidates.fit_similar,
        "blend": candidates.fit_blend,
    }[name]
    context = candidates.Context(
        conn,
        medium,
        crowd,
        date(1970, 1, 1),
        prediction_ids=None if prediction_ids is None else tuple(prediction_ids),
    )
    predict = fit(rows, facts, context)
    predictions = calibration(conn, medium, name, rows, facts)
    held_out, usual = predictions["selected"], predictions["usual"]
    residuals = sorted(mine - guess for _, mine, guess in held_out)
    metrics = {
        "name": name,
        "count": len(rows),
        "mae": round(mean(abs(value) for value in residuals), 3) if residuals else None,
        "usual_mae": round(mean(abs(mine - guess) for _, mine, guess in usual), 3)
        if usual
        else None,
    }
    if medium == "anime":
        for key, values in (("whole_mae", held_out), ("usual_whole_mae", usual)):
            metrics[key] = (
                round(mean(abs(mine - whole_score(guess)) for _, mine, guess in values), 3)
                if values
                else None
            )
    return SelectedModel(predict, residuals, metrics, f"Predicted by {settings.REC_MODELS[name]}.")


def crowd_check(predictions: list, scored: Rows) -> dict[str, Any]:
    """A list's model on ratings it never saw (each predicted from the other four folds),
    beside the crowd score alone, on the same titles. Reports shows it. Every number is
    on the 10-point scale (books in doubled stars)."""
    from taste.recommend import lab

    crowd = {key: value for key, _, value in scored}
    mine = [(key, score, guess) for key, score, guess in predictions if key in crowd]
    if len(mine) < MIN_RESIDUALS:
        return {"count": len(mine)}
    alone = [(key, score, crowd[key]) for key, score, _ in mine]

    def block(values: list) -> dict[str, float]:
        errors = [abs(score - guess) for _, score, guess in values]
        return {
            "within_one": round(sum(error <= 1 for error in errors) / len(errors), 3),
            "top_hits": round(lab.top_hits(values), 3),
            "mae": round(mean(errors), 3),
        }

    return {"count": len(mine), "model": block(mine), "crowd": block(alone)}


AUTO_CANDIDATES = ("details", "similar", "blend")


def auto_choice(conn: sqlite3.Connection, medium: str, rows: Rows, facts: Facts) -> str:
    """The model Auto uses for one list: the alternative with the lowest held-out error
    whose paired check says it beats Usual (its whole interval below zero), else Usual.

    Uses the same cached five-fold calibrations as the lab, so a list whose ratings and
    details haven't changed fits nothing new. Under MIN_RESIDUALS ratings it's Usual."""
    if len(rows) < MIN_RESIDUALS:
        return "usual"
    calibration(conn, medium, "usual", rows, facts)  # the baseline the others reuse
    best, best_error = "usual", None
    for name in AUTO_CANDIDATES:
        saved = calibration(conn, medium, name, rows, facts)
        summary_ = saved.get("summary") or {}
        if summary_.get("verdict") != "better" or not saved["selected"]:
            continue
        error = mean(abs(mine - guess) for _, mine, guess in saved["selected"])
        if best_error is None or error < best_error:
            best, best_error = name, error
    return best
