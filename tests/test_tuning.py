"""For You's tuning: filters, sliders, wild cards, and the saved controls (made-up picks)."""

import json

import pytest

from taste.recommend import Rec, tuning
from taste.recommend.tuning import Tuning


def pick(key, score, *, crowd=None, support=0.0, year=None, length=None, popularity=None,
         genres=(), saved=False, sequel=False, outside=False, kind="anime", **facts):  # fmt: skip
    tune = {
        "crowd": crowd if crowd is not None else score,
        "year": year,
        "length": length,
        "popularity": popularity,
        "genres": list(genres),
        "saved": saved,
        "sequel": sequel,
        "outside": outside,
        "type": facts.pop("type", "tv"),
    }
    return Rec(kind, key, f"Example {key}", score=score, support=support,
               facts={"tune": tune, **facts})  # fmt: skip


def keys(recs):
    return [r.item_key for r in recs]


def test_defaults_keep_the_builders_order():
    # The builders sort by predicted score plus 0.15 x log(1 + support).
    pool = [pick("a", 8.0, support=0.0), pick("b", 7.9, support=2.0), pick("c", 7.0)]
    off = Tuning(wild="off")
    assert keys(tuning.apply("anime", pool, off, 10)) == ["b", "a", "c"]
    assert all(r.reasons == [] for r in tuning.apply("anime", pool, off, 10))


def test_the_taste_slider_moves_between_the_crowd_and_my_own_prediction():
    # a: the crowd loves it, my model less so. b: the crowd is lukewarm, my model likes it.
    pool = [pick("a", 7.6, crowd=8.8), pick("b", 7.5, crowd=6.5)]
    crowd_only = Tuning(taste=0.0, wild="off")
    mine_double = Tuning(taste=2.0, wild="off")
    assert keys(tuning.apply("anime", pool, crowd_only, 10)) == ["a", "b"]
    assert keys(tuning.apply("anime", pool, mine_double, 10)) == ["b", "a"]
    moved = tuning.apply("anime", pool, mine_double, 10)[0]
    assert moved.reasons == ["Moved up because your own taste counts extra."]


def test_discovery_and_era_reorder_and_say_so():
    pool = [
        pick("famous", 8.0, popularity=900_000, year=1998),
        pick("niche", 7.8, popularity=2_000, year=2024),
    ]
    assert keys(tuning.apply("anime", pool, Tuning(discovery=1.0, wild="off"), 10)) == [
        "niche",
        "famous",
    ]
    newer = tuning.apply("anime", pool, Tuning(era=1.0, wild="off"), 10)
    assert keys(newer) == ["niche", "famous"]
    assert newer[0].reasons == ["Moved up because you asked for newer titles."]
    older = tuning.apply("anime", pool, Tuning(era=-1.0, wild="off"), 10)
    assert keys(older) == ["famous", "niche"]
    # A pick moved down is told what I asked for, not the opposite.
    assert older[1].reasons == ["Moved down because you asked for older titles."]
    assert newer[1].reasons == ["Moved down because you asked for newer titles."]
    known = tuning.apply("anime", pool, Tuning(discovery=-1.0, wild="off"), 10)
    assert known[1].reasons == ["Moved down because you asked for well-known picks."]


def test_filters_block_boost_and_limit():
    pool = [
        pick("long", 8.5, length=200, genres=["Action"]),
        pick("horror", 8.4, genres=["Horror"]),
        pick("romance", 7.0, genres=["Romance"]),
        pick("sequel", 8.3, sequel=True),
        pick("saved", 8.2, saved=True),
        pick("lowcrowd", 8.0, crowd=6.0),
    ]
    t = Tuning(
        wild="off",
        block=["horror"],  # any case
        boost=["Romance"],
        max_length=100,
        sequels=False,
        saved=False,
        min_crowd=7.0,
    )
    shown = tuning.apply("anime", pool, t, 10)
    assert keys(shown) == ["romance"]
    assert shown[0].reasons == ["Moved up because you boosted romance."]


def test_books_limits_are_in_stars():
    pool = [pick("a", 4.4, crowd=8.2, kind="book"), pick("b", 4.2, crowd=7.4, kind="book")]
    shown = tuning.apply("book", pool, Tuning(wild="off", min_crowd=4.0), 10)
    assert keys(shown) == ["a"]  # 4.0 stars is 8.0 on the shared scale


def test_wild_cards_take_every_fifth_slot_from_further_down():
    pool = [pick(f"p{i}", 9.0 - i * 0.1) for i in range(12)]
    pool.append(pick("wild", 6.0, outside=True, chance_8_plus=0.4))
    pool.append(pick("too_risky", 6.5, outside=True, chance_8_plus=0.1))
    shown = tuning.apply("anime", pool, Tuning(wild="5"), 10)
    assert len(shown) == 10
    assert shown[4].item_key == "wild"
    assert shown[4].badge == "Wild card"
    assert shown[4].facts["wild_card"] is True
    assert shown[4].reasons[0].startswith("Wild card:")
    assert "too_risky" not in keys(shown)  # too small a chance of an 8+
    assert keys(shown)[:4] == ["p0", "p1", "p2", "p3"]
    # Without a wild card candidate the slot keeps the next regular pick.
    assert keys(tuning.apply("anime", pool[:12], Tuning(wild="5"), 10)) == keys(pool[:10])


def test_rediscover_keeps_its_order_and_only_filters():
    pool = [Rec("artist", "x", "X", score=40), Rec("artist", "y", "Y", score=20)]
    assert keys(tuning.apply("music_rediscover", pool, Tuning(), 1)) == ["x"]


def test_discover_music_reorders_by_its_match_and_relabels_by_thirds():
    def artist(key, value, popularity):
        tune = {"value": value, "popularity": popularity, "genres": [], "outside": False}
        return Rec("artist", key, key, score=value / 10, facts={"tune": tune, "match_label": "x"})

    pool = [artist("a", 9.0, 900_000), artist("b", 8.8, 3_000), artist("c", 5.0, 50_000)]
    plain = tuning.apply("music_discover", pool, Tuning(wild="off"), 3)
    assert keys(plain) == ["a", "b", "c"]
    assert [r.facts["match_label"] for r in plain] == ["Strong match", "Good match", "Worth a try"]
    assert keys(tuning.apply("music_discover", pool, Tuning(wild="off", discovery=1), 3))[0] == "b"


def test_controls_are_saved_per_list_and_damaged_values_fall_back(conn):
    assert tuning.load(conn, "anime") == tuning.defaults("anime")
    tuning.save(conn, "anime", Tuning(taste=1.5, block=["Horror", " Horror", ""], wild="10"))
    saved = tuning.load(conn, "anime")
    assert (saved.taste, saved.block, saved.wild) == (1.5, ["Horror"], "10")
    assert tuning.load(conn, "film") == tuning.defaults("film")  # each list its own
    assert tuning.defaults("music_rediscover").wild == "off"

    raw = {"taste": 99, "discovery": "lots", "wild": "3", "sequels": "no", "boost": [1, "Drama"]}
    conn.execute(
        "UPDATE app_state SET state_value = ? WHERE state_key = 'rec_tuning:anime'",
        (json.dumps(raw),),
    )
    damaged = tuning.load(conn, "anime")
    assert (damaged.taste, damaged.discovery, damaged.wild, damaged.sequels) == (
        2.0,
        0.0,
        "5",
        True,
    )
    assert damaged.boost == ["Drama"]
    conn.execute(
        "UPDATE app_state SET state_value = 'not json' WHERE state_key = 'rec_tuning:anime'"
    )
    assert tuning.load(conn, "anime") == tuning.defaults("anime")
    with pytest.raises(ValueError):
        tuning.save(conn, "nonsense", Tuning())


def test_reset_is_default():
    assert tuning.is_default("anime", Tuning())
    assert not tuning.is_default("anime", Tuning(era=0.5))


def test_genre_choices_count_the_pool():
    pool = [pick("a", 8, genres=["Drama", "Action"]), pick("b", 7, genres=["drama"]),
            pick("c", 7, genres=["Drama"])]  # fmt: skip
    assert tuning.genre_choices(pool) == [("Drama", 2), ("Action", 1), ("drama", 1)]


def test_hiding_scores_marks_every_card_and_is_kept_but_not_tuning():
    pool = [pick("a", 8.0), pick("b", 7.0)]
    hidden = Tuning(wild="off", show_match=False)
    assert all(r.facts.get("hide_match") for r in tuning.apply("anime", pool, hidden, 10))
    assert not any("hide_match" in r.facts for r in tuning.apply("anime", pool, None, 10))
    assert tuning.is_default("anime", Tuning(show_match=False))
    assert tuning._clean("anime", {"show_match": False}).show_match is False
    assert tuning._clean("anime", {"show_match": "no"}).show_match is True  # damaged


def test_behind_the_score_can_be_hidden_and_is_not_tuning():
    pool = [pick("a", 8.0, details=["Example detail."])]
    hidden = Tuning(wild="off", show_details=False)
    (shown,) = tuning.apply("anime", pool, hidden, 10)
    assert shown.facts["hide_details"] and "hide_match" not in shown.facts
    assert tuning.is_default("anime", Tuning(show_details=False))
