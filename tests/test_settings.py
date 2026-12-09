import pytest

from taste import settings
from taste.settings import SettingError
from tests.test_reports import add_scored_anime


def test_defaults_exist_for_every_setting(conn):
    values = settings.get_all(conn)
    assert values["timezone"] == "America/Phoenix"
    assert values["genre_min_sample"] == 5
    assert values["include_nsfw"] is True
    assert values["lastfm_capture_scope"] == "unknown"
    stored = conn.execute("SELECT COUNT(*) FROM app_settings").fetchone()[0]
    assert stored == len(settings.SETTINGS)


@pytest.mark.parametrize(
    ("key", "raw", "message"),
    [
        ("genre_min_sample", "0", "at least 1"),
        ("genre_min_sample", "abc", "must be a number"),
        ("in_line_threshold", "-1", "at least 0"),
        ("timezone", "Mars/Olympus_Mons", "Unknown time zone"),
        ("lastfm_capture_scope", "tablet", "pick one"),
        ("lastfm_lookback_days", "400", "at most 365"),
        ("display_name", "x" * 201, "too long"),
        ("not_a_setting", "1", "Unknown setting"),
        ("rec_media_types", "tv,tvv", "Anime types to suggest: no choice called tvv"),
        ("dashboard_cards", "crowd,clock", "Dashboard cards: no choice called clock"),
        ("rec_media_types", " , ", "at least one"),
    ],
)
def test_validation_errors(conn, key, raw, message):
    with pytest.raises(SettingError, match=message):
        settings.set_value(conn, key, raw)


def test_anime_types_are_stored_tidy_in_a_fixed_order(conn):
    # A typo used to slip through as free text and quietly filter out every show.
    assert settings.set_value(conn, "rec_media_types", "Movie, tv") == "tv,movie"
    assert settings.set_value(conn, "rec_media_types", ["ova", "tv", "ova"]) == "tv,ova"
    assert settings.get(conn, "rec_media_types") == "tv,ova"
    assert set(settings.BY_KEY["rec_media_types"].choices) == {
        "tv",
        "movie",
        "ona",
        "ova",
        "special",
        "tv_special",
        "music",
    }


def test_every_setting_belongs_to_a_group_in_display_order():
    assert [s.group for s in settings.SETTINGS] == sorted(
        (s.group for s in settings.SETTINGS), key=settings.GROUPS.index
    )
    by_group = {g: [s.key for s in settings.SETTINGS if s.group == g] for g in settings.GROUPS}
    assert by_group["Recommendations"] == [
        "rec_count",
        "rec_min_raters",
        "rec_media_types",
        "rec_include_plan_to_watch",
        "film_prior_votes",
        "rec_seed_artists",
        "rec_model_anime",
        "rec_model_film",
        "rec_model_tv",
        "rec_model_book",
        "rec_dismissal_signal",
        "rec_recent_ratings",
        "rec_theme_transfer",
        "mix_balance",
    ]
    assert by_group["Sources"] == ["mal_username", "lastfm_username"]  # the Sources card
    assert settings.GROUPS == [
        "Sources",
        "Profile",
        "Last.fm",
        "Reports",
        "Recommendations",
        "Recaps",
        "Syncing and storage",
        "Backups",
    ]
    assert by_group["Backups"] == ["auto_backup", "backup_every", "backup_keep"]


def test_the_backup_settings_default_to_what_every_profile_did_before(conn):
    assert settings.get(conn, "auto_backup") is True
    assert settings.get(conn, "backup_every") == "weekly"
    assert settings.get(conn, "backup_keep") == "4"
    assert settings.BY_KEY["auto_backup"].label == "Back up automatically"
    assert not settings.BY_KEY["auto_backup"].advanced
    assert not settings.BY_KEY["backup_every"].advanced
    assert settings.BY_KEY["backup_keep"].advanced
    assert list(settings.BY_KEY["backup_every"].choices) == ["daily", "weekly", "monthly"]
    assert list(settings.BY_KEY["backup_keep"].choices) == ["2", "4", "8", "12"]
    for key in ("auto_backup", "backup_every", "backup_keep"):
        assert settings.BY_KEY[key].help.endswith(".")
    with pytest.raises(settings.SettingError):
        settings.set_value(conn, "backup_keep", "5")
    settings.set_value(conn, "backup_keep", "12")
    settings.set_value(conn, "backup_every", "monthly")
    assert settings.get(conn, "backup_keep") == "12"


def test_values_round_trip_with_types(conn):
    settings.set_value(conn, "genre_min_sample", " 7 ")
    settings.set_value(conn, "in_line_threshold", "0.5")
    settings.set_value(conn, "include_nsfw", "off")
    assert settings.get(conn, "genre_min_sample") == 7
    assert settings.get(conn, "in_line_threshold") == 0.5
    assert settings.get(conn, "include_nsfw") is False


def test_mix_balance_is_advanced_and_saved_only_for_the_mixed_list(conn):
    import json

    from taste.recommend.runs import REC_SETTINGS, save_run

    choice = settings.BY_KEY["mix_balance"]
    assert choice.advanced
    assert settings.get(conn, "mix_balance") == "balanced"
    assert choice.choices == {
        "balanced": "Balanced",
        "best": "Best first",
        "rotation": "Strict rotation",
    }
    assert "mix_balance" in REC_SETTINGS
    for value in choice.choices:
        settings.set_value(conn, "mix_balance", value)
        assert settings.get(conn, "mix_balance") == value
    with pytest.raises(SettingError, match="pick one"):
        settings.set_value(conn, "mix_balance", "invented_unknown_mode")
    for kind in ("anime", "film", "tv", "book", "music_discover", "everything"):
        run = save_run(conn, kind, [])
        params = json.loads(
            conn.execute(
                "SELECT params_json FROM rec_runs WHERE rec_run_id = ?", (run,)
            ).fetchone()[0]
        )
        if kind == "everything":
            assert params["mix_balance"] == "rotation"
        else:
            assert "mix_balance" not in params


def test_views_use_genre_min_and_threshold(conn):
    add_scored_anime(conn, 6, "Drama", my_score=8.2, community_mean=8)  # +0.2
    add_scored_anime(conn, 3, "Mecha", my_score=6, community_mean=8)
    rows = conn.execute("SELECT genre, vs_community FROM rpt_mal_genre_vs_community").fetchall()
    assert [tuple(r) for r in rows] == [("Drama", "in_line")]

    settings.set_value(conn, "genre_min_sample", 3)
    settings.set_value(conn, "in_line_threshold", 0.1)
    rows = conn.execute(
        "SELECT genre, vs_community, min_sample_size FROM rpt_mal_genre_vs_community ORDER BY genre"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("Drama", "above", 3), ("Mecha", "below", 3)]


def test_top_n_setting_limits_rows(conn, make_client):
    from tests.test_reports import seed_lastfm

    seed_lastfm(conn, make_client)
    assert conn.execute("SELECT COUNT(*) FROM rpt_lastfm_top_artists_all_time").fetchone()[0] == 3
    settings.set_value(conn, "top_n_all_time", 1)
    assert conn.execute("SELECT COUNT(*) FROM rpt_lastfm_top_artists_all_time").fetchone()[0] == 1


def store_raw(conn, key, text):
    """A stored value that no longer validates: an older version's choice, a hand edit."""
    conn.execute("UPDATE app_settings SET setting_value = ? WHERE setting_key = ?", (text, key))


@pytest.mark.parametrize(
    ("key", "text"),
    [
        ("lastfm_capture_scope", "tablet"),
        ("rec_count", "many"),
        ("rec_model_anime", "a_model_from_the_future"),
        ("timezone", "Mars/Olympus_Mons"),
        ("in_line_threshold", "nan"),
        ("rec_media_types", "tvv"),
    ],
)
def test_a_stored_value_that_no_longer_validates_reads_as_the_default(conn, key, text):
    store_raw(conn, key, text)
    assert settings.get(conn, key) == settings.BY_KEY[key].default


def test_a_profile_with_an_unknown_capture_scope_still_opens(tmp_path):
    from taste import db

    path = tmp_path / "taste.db"
    conn = db.connect(path)
    store_raw(conn, "lastfm_capture_scope", "tablet")
    conn.execute("PRAGMA user_version = 0")  # the next open sets up in full
    conn.close()
    conn = db.connect(path)
    scope = conn.execute(
        "SELECT default_capture_scope FROM core_sources WHERE source = 'lastfm'"
    ).fetchone()[0]
    assert scope == "unknown"
    conn.close()


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf"])
def test_a_number_must_be_finite(conn, raw):
    with pytest.raises(SettingError, match="must be a number"):
        settings.set_value(conn, "in_line_threshold", raw)
