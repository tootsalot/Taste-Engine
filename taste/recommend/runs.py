"""Stored recommendation runs and dismissals."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from taste import settings, themes
from taste.db import utc_now
from taste.recommend import music_model, tuning
from taste.recommend.anime import anime_recommendations
from taste.recommend.books import book_recommendations
from taste.recommend.everything import dismissed_keys, everything_recommendations
from taste.recommend.hidden import UNNAMED, _fallback_name
from taste.recommend.model import Rec, _dismissed
from taste.recommend.music import music_recommendations
from taste.recommend.screen import film_recommendations, tv_recommendations

KEEP_RUNS = 20  # saved runs kept for each list; older ones are pruned after a save
POOL_MAX = tuning.POOL_MAX
# Lists whose cards can name an anime. A film or show can be the same title as an adult
# anime (an anime film rated on both sites), and a card's reasons may name it.
NAMES_ANIME = ("anime", "everything", "film", "tv")


def save_run(
    conn: sqlite3.Connection, kind: str, recs: list[Rec], metrics: dict[str, Any] | None = None
) -> int:
    params = {
        k: settings.get(conn, k) for k in REC_SETTINGS if k != "mix_balance" or kind == "everything"
    }
    if kind in NAMES_ANIME:
        params["anime_visibility"] = themes.visibility(conn)
    run_id = conn.execute(
        "INSERT INTO rec_runs (kind, created_at, params_json, metrics_json) VALUES (?, ?, ?, ?)",
        (kind, utc_now(), json.dumps(params), json.dumps(metrics or {})),
    ).lastrowid
    for rank, r in enumerate(recs, 1):
        conn.execute(
            "INSERT INTO rec_items (rec_run_id, rank, item_key, title, subtitle, score, support, "
            "badge, image_url, url, reasons_json, facts_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                rank,
                r.item_key,
                r.title,
                r.subtitle,
                r.score,
                r.support,
                r.badge,
                r.image_url,
                r.url,
                json.dumps(r.reasons, ensure_ascii=False),
                json.dumps(r.facts, ensure_ascii=False),
            ),
        )
    _trim_older_pools(conn, kind, run_id, settings.get(conn, "rec_count"))
    prune_runs(conn, kind)
    return run_id


def pool_cut(recs: list[Rec]) -> list[Rec]:
    """A list's pool as saved: the best POOL_MAX picks, and every saved one beyond."""
    return recs[:POOL_MAX] + [r for r in recs[POOL_MAX:] if r.facts.get("tune", {}).get("saved")]


def _trim_older_pools(conn: sqlite3.Connection, kind: str, newest: int, count: int) -> None:
    """Only the newest run keeps its pool; older ones keep the cards they showed."""
    conn.execute(
        "DELETE FROM rec_items WHERE rank > ? AND rec_run_id IN "
        "(SELECT rec_run_id FROM rec_runs WHERE kind = ? AND rec_run_id < ?)",
        (count, kind, newest),
    )


def prune_runs(conn: sqlite3.Connection, kind: str) -> int:
    """Keep the newest KEEP_RUNS runs of a list and delete the rest with their items, so
    the database doesn't grow with every refresh. Only the newest run is ever shown.

    A dismissal saved without a title borrows its name from a saved run (hidden's
    fallback lookup), so those names are copied onto the dismissals before any run goes.
    Returns how many runs were deleted."""
    ids = [
        r[0]
        for r in conn.execute(
            "SELECT rec_run_id FROM rec_runs WHERE kind = ? ORDER BY rec_run_id DESC", (kind,)
        )
    ]
    old = ids[KEEP_RUNS:]
    if not old:
        return 0
    _name_old_dismissals(conn)
    for start in range(0, len(old), 400):
        chunk = old[start : start + 400]
        marks = ", ".join("?" for _ in chunk)
        conn.execute(f"DELETE FROM rec_items WHERE rec_run_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM rec_runs WHERE rec_run_id IN ({marks})", chunk)
    return len(old)


def _name_old_dismissals(conn: sqlite3.Connection) -> None:
    """Give every dismissal without a stored title the name the Hidden picks list would
    show for it, while the runs that may hold that name still exist."""
    for kind, key in conn.execute(
        "SELECT kind, item_key FROM rec_dismissed WHERE title = ''"
    ).fetchall():
        name = _fallback_name(conn, kind, key)
        if name != UNNAMED:
            conn.execute(
                "UPDATE rec_dismissed SET title = ? WHERE kind = ? AND item_key = ?",
                (name, kind, key),
            )


def _newest_run(conn: sqlite3.Connection, kind: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT rec_run_id, created_at, metrics_json, params_json FROM rec_runs WHERE kind = ? "
        "ORDER BY rec_run_id DESC LIMIT 1",
        (kind,),
    ).fetchone()


def _hidden_run(conn: sqlite3.Connection, kind: str, run: sqlite3.Row) -> bool:
    # Old reasons may name a seed that has since become hidden. Runs saved before 3.0
    # carry no stamp, so they count as stale too. Film and TV runs are stamped since 5.1.1;
    # an older one is still shown until the next refresh.
    if kind == "everything" and json.loads(run["metrics_json"]).get("cross_media") != 1:
        return True
    if kind not in NAMES_ANIME:
        return False
    stamp = json.loads(run["params_json"]).get("anime_visibility")
    if stamp is None and kind in ("film", "tv"):
        return False
    return stamp != themes.visibility(conn)


def withheld(conn: sqlite3.Connection, kind: str) -> bool:
    """Whether `latest` holds back the newest saved run of a list. A recompute from the
    cache (no network) brings the list back."""
    run = _newest_run(conn, kind)
    return run is not None and _hidden_run(conn, kind, run)


def latest_metrics(conn: sqlite3.Connection, kind: str) -> dict[str, Any]:
    """The newest saved run's metrics, without reading its picks (Reports' checks)."""
    run = _newest_run(conn, kind)
    if run is None:
        return {}
    try:
        metrics = json.loads(run["metrics_json"])
    except (TypeError, ValueError):
        return {}
    return metrics if isinstance(metrics, dict) else {}


def latest(conn: sqlite3.Connection, kind: str) -> tuple[list[Rec], dict[str, Any], str | None]:
    """The most recent saved run of a kind, minus anything dismissed since, as For You
    shows it: its pool tuned by the list's controls and cut to rec_count."""
    pool, metrics, created = latest_pool(conn, kind)
    if created is None:
        return pool, metrics, created
    shown = tuning.apply(kind, pool, tuning.load(conn, kind), settings.get(conn, "rec_count"))
    return shown, metrics, created


def latest_pool(
    conn: sqlite3.Connection, kind: str
) -> tuple[list[Rec], dict[str, Any], str | None]:
    """The newest run's whole saved pool, minus anything dismissed since, best first."""
    run = _newest_run(conn, kind)
    if run is None or _hidden_run(conn, kind, run):
        return [], {}, None
    item_kind = kind if kind in ("anime", "film", "tv", "book", "everything") else "artist"
    dismissed = _dismissed(conn, item_kind)
    recs = [
        Rec(
            kind=json.loads(r["facts_json"] or "{}").get("medium", "artist")
            if kind == "everything"
            else item_kind,
            item_key=r["item_key"],
            title=r["title"],
            subtitle=r["subtitle"],
            score=r["score"],
            support=r["support"] or 0.0,
            badge=r["badge"],
            image_url=r["image_url"],
            url=r["url"],
            reasons=json.loads(r["reasons_json"]),
            facts=json.loads(r["facts_json"] or "{}"),
        )
        for r in conn.execute(
            "SELECT * FROM rec_items WHERE rec_run_id = ? ORDER BY rank", (run["rec_run_id"],)
        )
        if r["item_key"] not in dismissed
    ]
    if kind == "everything":
        hidden = dismissed_keys(conn)
        recs = [r for r in recs if (r.kind, r.facts.get("source_item_key")) not in hidden]
    metrics = json.loads(run["metrics_json"])
    # 3.1 used model for both a numeric anime error and the selected-model block.
    if isinstance(metrics.get("model"), dict):
        metrics.setdefault("selected_model", metrics.pop("model"))
    return recs, metrics, run["created_at"]


def dismiss(conn: sqlite3.Connection, kind: str, item_key: str, title: str = "") -> None:
    """Not interested. The title is kept so the hidden list can name it later."""
    if kind == "everything":
        # Not interested in a mixed pick means the item itself: it's stored under its own
        # list ("anime", "artist", ...), so that list hides it too.
        kind, sep, item_key = item_key.partition(":")
        if not sep:
            return  # not a mixed pick's key: nothing to hide
    conn.execute(
        "INSERT INTO rec_dismissed (kind, item_key, dismissed_at, title) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (kind, item_key) DO NOTHING",
        (kind, item_key, utc_now(), title),
    )


REC_SETTINGS = [
    "mix_balance",
    "rec_theme_transfer",
    "rec_dismissal_signal",
    "rec_recent_ratings",
    "rec_count",
    "rec_min_raters",
    "rec_media_types",
    "rec_include_plan_to_watch",
    "rec_seed_artists",
    "include_nsfw",
    "film_prior_votes",
    "rec_model_anime",
    "rec_model_film",
    "rec_model_tv",
    "rec_model_book",
]


Built = list[tuple[str, list[Rec], dict[str, Any] | None]]  # (kind, picks, metrics)


def build_runs(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    kinds: tuple[str, ...] = ("anime", "music"),
    *,
    pool_cache: dict | None = None,
) -> Built:
    """Build the requested lists without saving them (save_runs does that). Reads only,
    apart from the calibrations selection.calibration saves, which wait in memory under
    selection.deferred_calibrations."""
    pools = {} if pool_cache is None else pool_cache
    cross = "everything" in kinds
    built: Built = []
    for kind, build, clock in (
        ("anime", anime_recommendations, now),
        ("film", film_recommendations, now.date() if now else None),
        ("tv", tv_recommendations, now.date() if now else None),
        ("book", book_recommendations, now),
    ):
        if kind in kinds or cross:
            if kind not in pools:
                pools[kind] = build(conn, clock, full_pool=True)
            recs, metrics = pools[kind]
            if kind in kinds:
                built.append((kind, pool_cut(recs), metrics))
    if "music" in kinds:
        discover, rediscover = music_recommendations(conn, now, full_pool=True)
        stamp = int((now or datetime.now(timezone.utc)).timestamp())
        check = music_model.check(
            conn, stamp, settings.get(conn, "rec_seed_artists"), settings.get(conn, "rec_count")
        )
        built.append(("music_discover", pool_cut(discover), {"check": check}))
        built.append(("music_rediscover", pool_cut(rediscover), None))
    if cross:
        picks, metrics = everything_recommendations(conn, pools, full_pool=True)
        built.append(("everything", pool_cut(picks), metrics))
    return built


def save_runs(conn: sqlite3.Connection, built: Built) -> None:
    for kind, recs, metrics in built:
        save_run(conn, kind, recs, metrics)


def list_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """How many picks each list shows now, from its latest saved run."""
    return {kind: len(latest(conn, kind)[0]) for kind in LIST_KINDS}


def compute_all(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    kinds: tuple[str, ...] = ("anime", "music"),
    *,
    pool_cache: dict | None = None,
) -> dict[str, int]:
    """Recompute and save the requested anime, music, film, TV, or book lists. No network.

    Returns counts per list. Lists that weren't recomputed are counted from
    their latest saved run.
    """
    save_runs(conn, build_runs(conn, now, kinds, pool_cache=pool_cache))
    return list_counts(conn)


LIST_KINDS = ("anime", "music_discover", "music_rediscover", "film", "tv", "book", "everything")
