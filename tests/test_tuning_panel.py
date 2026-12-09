"""For You's Tune panel: live reordering from the saved pool, saved controls, and the
list settings moved from Settings (made-up library)."""

from PySide6.QtCore import Qt

from taste import settings
from taste.desktop import for_you
from taste.recommend import tuning
from tests import test_for_you
from tests.test_for_you import refreshed, synced, tiles

images = test_for_you.images
window = test_for_you.window


def keys(win, kind):
    return [tile.rec.item_key for tile in tiles(win, kind)]


def saved_tuning(win, kind):
    conn = win.ctx.connect(win.current_profile())
    try:
        return tuning.load(conn, kind)
    finally:
        conn.close()


def test_tune_opens_the_panel_for_the_list_in_front(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    assert not page.panel.isVisible()
    window.show_page("For You")
    qtbot.mouseClick(page.tune_button, Qt.MouseButton.LeftButton)
    assert page.panel.isVisibleTo(page)
    assert page.panel.title.text() == "Tune Anime"
    assert page.panel.taste.isVisibleTo(page.panel)
    assert page.panel.sequels.isVisibleTo(page.panel)
    assert page.panel.inputs["rec_model_anime"].isVisibleTo(page.panel)
    assert not page.panel.inputs["rec_seed_artists"].isVisibleTo(page.panel)
    assert page.panel.count_line.text().startswith("Showing ")
    page.switch.set_value("music_discover")
    page._switch_to("music_discover")
    assert page.panel.title.text() == "Tune Discover music"
    assert not page.panel.taste.isVisibleTo(page.panel)
    assert page.panel.discovery.isVisibleTo(page.panel)
    assert page.panel.inputs["rec_seed_artists"].isVisibleTo(page.panel)
    assert not page.panel.inputs["rec_model_anime"].isVisibleTo(page.panel)


def test_controls_reorder_at_once_and_are_saved(window, qtbot, monkeypatch):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    before = keys(window, "anime")
    # No recompute: the pool already holds everything the controls need.
    monkeypatch.setattr(page, "start_refresh", lambda **_: (_ for _ in ()).throw(AssertionError))
    saved = page.panel.saved
    saved.setChecked(False)
    qtbot.waitUntil(lambda: keys(window, "anime") != before, timeout=3000)
    assert "104" not in keys(window, "anime")  # on my Plan to Watch
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").saved is False, timeout=5000)
    assert page.panel.reset_button.isEnabled()

    page.panel.taste.slider.setValue(20)  # your taste counts double
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").taste == 2.0, timeout=5000)
    page.panel.reset()
    qtbot.waitUntil(lambda: saved_tuning(window, "anime") == tuning.defaults("anime"), timeout=5000)
    assert keys(window, "anime") == before
    assert not page.panel.reset_button.isEnabled()


def test_blocked_genres_leave_the_list(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    name, _count = page.panel.block.choices[0]
    action = next(a for a in page.panel.block.menu_.actions() if a.text().startswith(name))
    action.setChecked(True)
    qtbot.waitUntil(
        lambda: all(
            name.casefold() not in {g.casefold() for g in t.rec.facts["tune"]["genres"]}
            for t in tiles(window, "anime")
        ),
        timeout=3000,
    )
    assert page.panel.block.text() == f"Never show genres: {name}"


def test_list_settings_save_and_rebuild_from_the_cache(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    with qtbot.waitSignal(page.refresh_finished, timeout=15000):
        page.panel.inputs["rec_count"].setValue(5)
    conn = window.ctx.connect(window.current_profile())
    try:
        assert settings.get(conn, "rec_count") == 5
    finally:
        conn.close()

    # A value that can't be saved says why instead of emptying the list.
    for box in page.panel.inputs["rec_media_types"].boxes.values():
        box.setChecked(False)
    qtbot.waitUntil(lambda: "at least one" in page.panel.settings_note.text(), timeout=3000)


def test_settings_points_to_the_panel(window, qtbot):
    synced(window, qtbot)
    assert not any(key.startswith("rec_") for key in window.settings.inputs)
    window.show_page("Settings")
    qtbot.mouseClick(window.settings.moved_button, Qt.MouseButton.LeftButton)
    assert window.for_you.tune_button.isChecked()
    assert window.for_you.panel.isVisibleTo(window.for_you)


def test_scores_can_be_hidden_on_one_list_and_reset_keeps_that(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    assert page.panel.show_match.isChecked()
    assert all(tile.score.text() for tile in tiles(window, "anime"))
    page.panel.show_match.setChecked(False)
    qtbot.waitUntil(lambda: not tiles(window, "anime")[0].score.text(), timeout=3000)
    assert not any(tile.score.text() for tile in tiles(window, "anime"))
    card = test_for_you.detail(window, "anime")
    assert card.score.isHidden() and card.caption.isHidden() and card.chance.isHidden()
    assert test_for_you.texts(card, "reason")  # the reasons stay
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").show_match is False, timeout=5000)
    assert not page.panel.reset_button.isEnabled()  # hiding scores isn't tuning the list
    page.panel.reset()
    assert not page.panel.show_match.isChecked()
    # Only this list: Discover music keeps its match numbers.
    assert all(tile.score.text() for tile in tiles(window, "music_discover"))
    page.switch.set_value("music_rediscover")
    page._switch_to("music_rediscover")
    assert not page.panel.show_match.isVisibleTo(page.panel)  # its number is plays
    assert not page.panel.show_details.isVisibleTo(page.panel)


def test_behind_the_score_can_be_hidden_on_one_list(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    card = test_for_you.detail(window, "anime")
    assert "Behind the score" in test_for_you.texts(card, "section") and card.toolTip()
    page.panel.show_details.setChecked(False)
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").show_details is False, timeout=5000)
    page.reload()  # read back from what was saved
    card = test_for_you.detail(window, "anime")
    assert card.rec.facts.get("hide_details")
    assert test_for_you.texts(card, "caption") == [] and card.toolTip() == ""
    assert "Behind the score" not in test_for_you.texts(card, "section")
    assert card.score.text()  # the score itself stays


def test_a_read_from_before_a_save_never_brings_old_controls_back(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    window.show_page("For You")
    page.show_tuning(True)
    conn = window.ctx.connect(window.current_profile())
    try:
        stale = for_you.read_lists(conn)  # a read that began before the change
    finally:
        conn.close()
    page.panel.show_details.setChecked(False)
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").show_details is False, timeout=5000)
    page._apply(stale)  # ...and answered after it was saved
    assert page.tunings["anime"].show_details is False
    assert test_for_you.detail(window, "anime").rec.facts.get("hide_details")


def test_switching_profile_saves_controls_on_the_profile_they_were_moved_on(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    profile = window.current_profile()
    window.show_page("For You")
    page.show_tuning(True)
    page.panel.show_match.setChecked(False)  # saved a moment later, unless the profile changes
    page.set_profile(None)
    qtbot.waitUntil(lambda: saved_tuning(window, "anime").show_match is False, timeout=5000)
    assert page._moved == {}
    page.set_profile(profile)
