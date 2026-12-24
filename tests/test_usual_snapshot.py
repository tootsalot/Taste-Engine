"""Single lists retain the captures apart from 4.0's anime film routing.

The fixture's base_sha records the original capture. Only its film and everything
hashes first changed when Japanese animation stopped appearing in film suggestions.
The mixed hashes now capture 4.0's relative scores, balancing, and surprise card.
The music_discover and everything hashes changed again only to add each Discover
pick's best_match fact. The everything hashes then follow Across media: cross-media
picks, and later its fill to rec_count with one shared specific term.

5.1: lists are captured with each model pinned to Usual (Auto became the default),
learning from Not interested off (now on by default), wild cards off, the recency and
theme switches (now Auto, On, or Off) set and read back as Off or On, and without the
numbers For You's tuning reads (facts "tune" and "medium_ratings") and the rated lists'
accuracy check for Reports (metrics "check"), so the cards compare as before. The film,
tv, book, and everything hashes changed because Usual now fits films', TV's, and books'
own shrinkage; the music_discover hashes because Discover music has its own model
(music_model.py) and saves its check. The anime hashes changed because the saved
experiment check counts dropped, unscored anime with Not interested, and the anime,
film, tv, and book hashes because the checks name each switch's setting. The theme
detail lost its "Experimental" label in 5.1; the capture puts it back so the hashes hold.
Later in 5.1 the reasons and a few detail lines were reworded in simpler words: every
hash but music_rediscover's changed, and a before and after capture differed in nothing
but the reasons, surprise_reason, usual_comparison, and details.
"""

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from taste import recommend, settings
from taste.recommend import tuning
from tests.fill_world import NOW_DT
from tests.model_world import fill_model_library

MODEL_SETTINGS = ("rec_model_anime", "rec_model_film", "rec_model_tv", "rec_model_book")
GOLDEN = Path(__file__).parent / "fixtures" / "rec_usual_before31.json"


def _canonical_hash(run):
    payload = json.dumps(run, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


TUNING_FACTS = ("tune", "medium_ratings")
# Switches that were on/off and became Auto, On, or Off in 5.1: the captures hold them as
# booleans, and Off and On are the old meanings.
SIGNALS = ("rec_recent_ratings", "rec_theme_transfer")
THEME_DETAIL = "Theme adjustment: "


def _captured_run(conn, kind):
    recs, metrics, _ = recommend.latest(conn, kind)
    if kind in tuning.RATED:
        metrics.pop("check")  # Reports' accuracy check, new in 5.1
    for rec in recs:
        for key in TUNING_FACTS:
            rec.facts.pop(key, None)
        if "details" in rec.facts:
            rec.facts["details"] = [
                "Experimental theme" + d[len("Theme") :] if d.startswith(THEME_DETAIL) else d
                for d in rec.facts["details"]
            ]
    row = conn.execute(
        "SELECT params_json FROM rec_runs WHERE kind = ? ORDER BY rec_run_id DESC LIMIT 1",
        (kind,),
    ).fetchone()
    params = json.loads(row[0])
    if kind in ("film", "tv"):
        params.pop("anime_visibility")  # stamped since 5.1.1
    for key in SIGNALS:
        params[key] = {"on": True, "off": False}[params[key]]
    assert {key: params.pop(key) for key in MODEL_SETTINGS} == dict.fromkeys(
        MODEL_SETTINGS, "usual"
    )
    return {"recs": [asdict(rec) for rec in recs], "metrics": metrics, "params": params}


def _verify_cases(conn, golden):
    assert golden["base_sha"] == "696c7d7dbbf4944c108c548badd2ea1e5b799550"
    assert golden["library_recipe"]["now"] == NOW_DT.isoformat()
    for name, case in golden["cases"].items():
        conn.execute("SAVEPOINT usual_before31")
        try:
            for key in MODEL_SETTINGS:
                settings.set_value(conn, key, "usual")
            settings.set_value(conn, "rec_dismissal_signal", False)  # on by default since 5.1
            for kind in tuning.RATED + ("music_discover",):
                tuning.save(conn, kind, replace(tuning.defaults(kind), wild="off"))
            for key, value in case["settings"].items():
                settings.set_value(
                    conn, key, ("on" if value else "off") if key in SIGNALS else value
                )
            for key in case["adult_anime_ids"]:
                conn.execute(
                    "UPDATE stg_mal_anime SET nsfw_rating = 'black' WHERE mal_anime_id = ?",
                    (key,),
                )
            for kind, key in case["dismissals"]:
                conn.execute(
                    "INSERT INTO rec_dismissed (kind, item_key, dismissed_at) VALUES (?, ?, ?) "
                    "ON CONFLICT (kind, item_key) DO NOTHING",
                    (kind, key, "2026-10-14 18:00:00"),
                )
            recommend.compute_all(
                conn, NOW_DT, ("anime", "music", "film", "tv", "book", "everything")
            )
            assert set(case["runs"]) == set(recommend.LIST_KINDS)
            for kind, expected in case["runs"].items():
                actual = _captured_run(conn, kind)
                assert _canonical_hash(actual) == expected, f"{name}/{kind}"
        finally:
            conn.execute("ROLLBACK TO usual_before31")
            conn.execute("RELEASE usual_before31")


@pytest.fixture
def full_usual_library(conn, tmp_path, monkeypatch):
    return fill_model_library(conn, tmp_path, monkeypatch)


def test_usual_saved_runs_match_before31_in_full(full_usual_library):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    _verify_cases(full_usual_library, golden)
