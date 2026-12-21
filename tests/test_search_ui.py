"""The sidebar's search field: Ctrl+K, the drop-down, the keyboard, the collapsed rail, and
the pop-up a result opens. Real widgets, offscreen, on the small made-up library in
tests/search_world.py written straight into a profile."""

import time
from datetime import datetime, timezone

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QLabel

from taste import auto_backup, settings
from taste.desktop import item_dialog
from taste.desktop.context import AppContext
from taste.desktop.item_dialog import ItemDialog
from taste.desktop.main_window import MainWindow
from taste.secrets_store import SecretStore
from tests import search_world
from tests.conftest import FakeKeyring
from tests.fake_images import FakeImageSession
from tests.test_fill import library, pump  # noqa: F401 (the big made-up library)


def rebuild(qtbot, win):
    with qtbot.waitSignal(win.search_index_built, timeout=20_000):
        win.rebuild_search()


@pytest.fixture
def win(qtbot):
    # Answered already: the first-backup question would open over the sheets these tests
    # look at when a profile is made or switched in a window that is showing.
    auto_backup.keep_default()
    ctx = AppContext(
        store=SecretStore(backend=FakeKeyring()),
        image_session=FakeImageSession(),
        clock=lambda: datetime(2026, 10, 14, 18, tzinfo=timezone.utc),
    )
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    assert window.new_profile(("me", "Me"))
    conn = window.ctx.connect("me")
    try:
        search_world.seed(conn)
    finally:
        conn.close()
    window.resize(1180, 820)
    window.show()
    qtbot.waitExposed(window)
    # Off the profile picker: work that starts while it has focus moves focus on, and Qt's
    # way there crosses the search field, which cancels a search these tests just typed.
    window.sidebar.focus_current()
    rebuild(qtbot, window)
    yield window
    ctx.shutdown()


def type_in(qtbot, win, text):
    """Type into the field and wait out the debounce."""
    box = win.search_box
    box.field.clear()
    qtbot.keyClicks(box.field, text)
    qtbot.waitUntil(lambda: box.shown_for == text, timeout=15_000)


def row_titles(box):
    return [row.hit.title for row in box.results.rows]


def headings(box):
    return [h.text() for h in box.results.headings]


def open_dialogs(win):
    return win.findChildren(ItemDialog)


def label_texts(widget):
    return [lab.text() for lab in widget.findChildren(QLabel)]


# -- where it is, and Ctrl+K ------------------------------------------------------------


def test_the_field_sits_under_the_profile_switcher(win):
    box = win.search_box
    assert box.field.placeholderText() == "Search"
    top = win.profile_picker.mapTo(win, QPoint(0, 0)).y()
    below = box.field.mapTo(win, QPoint(0, 0)).y()
    page_list = win.sidebar.mapTo(win, QPoint(0, 0)).y()
    assert top < below < page_list


def test_ctrl_k_focuses_the_field_from_any_page(qtbot, win):
    win.show_page("Settings")
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.settings)
    assert not win.search_box.field.hasFocus()
    qtbot.keyClick(win, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(win.search_box.field.hasFocus)


def test_escape_clears_the_field_and_hands_focus_back(qtbot, win):
    button = win.sidebar.item(1)
    button.setFocus()
    qtbot.waitUntil(button.hasFocus)
    win.focus_search()
    qtbot.waitUntil(win.search_box.field.hasFocus)
    type_in(qtbot, win, "neon")
    assert win.search_box.results.isVisible()
    qtbot.keyClick(win.search_box.field, Qt.Key.Key_Escape)
    assert win.search_box.field.text() == ""
    assert not win.search_box.results.isVisible()
    qtbot.waitUntil(button.hasFocus)


# -- the drop-down ------------------------------------------------------------------------


def test_results_drop_down_grouped_by_medium(qtbot, win):
    box = win.search_box
    type_in(qtbot, win, "neon")
    assert box.results.isVisible()
    assert headings(box) == ["Anime", "Films", "Artists", "Tracks"]
    assert row_titles(box) == [
        "Neon",
        "Neon Garden",
        "Neon Genesis Example",
        "Garden of Neon",
        "Neon Frontier Film",
        "Neon Ferry",
        "Neon Lights",
    ]
    lines = [row.line.text() for row in box.results.rows]
    assert "You 9 · MAL 8.1" in lines
    assert "5 plays" in lines


def test_typing_is_debounced_into_one_search(qtbot, win):
    box = win.search_box
    assert box.DELAY_MS <= 60  # a pause in typing, not a wait (it was 120)
    before = box.searches
    qtbot.keyClicks(box.field, "neon g")
    qtbot.waitUntil(lambda: box.shown_for == "neon g", timeout=15_000)
    assert box.searches == before + 1


def test_clearing_the_field_closes_the_list(qtbot, win):
    box = win.search_box
    type_in(qtbot, win, "neon")
    box.field.clear()
    qtbot.waitUntil(lambda: not box.results.isVisible())


def test_nothing_found_says_so(qtbot, win):
    type_in(qtbot, win, "zzzz")
    assert win.search_box.results.isVisible()
    assert row_titles(win.search_box) == []
    assert any("Nothing found" in t for t in label_texts(win.search_box.results))


def test_while_the_library_is_still_being_read_it_says_so(qtbot, win):
    win.search_box.clear_index()
    type_in(qtbot, win, "neon")
    assert any("still reading" in t.lower() for t in label_texts(win.search_box.results))


def test_the_list_is_plain_text_and_stays_inside_the_window(qtbot, win):
    conn = win.ctx.connect("me")
    try:
        search_world.anime(conn, 150, "<b>Bold</b> Neon & Co", score=4)
    finally:
        conn.close()
    rebuild(qtbot, win)
    type_in(qtbot, win, "bold")
    box = win.search_box
    assert row_titles(box) == ["<b>Bold</b> Neon & Co"]
    assert all(
        lab.textFormat() == Qt.TextFormat.PlainText for lab in box.results.findChildren(QLabel)
    )
    popup = box.results
    assert not popup.isWindow() and popup.window() is win
    assert win.rect().contains(popup.geometry())


def test_an_adult_show_is_not_listed_until_nsfw_is_included(qtbot, win):
    type_in(qtbot, win, "velvet")
    assert row_titles(win.search_box) == ["Velvet Static"]
    conn = win.ctx.connect("me")
    try:
        settings.set_value(conn, "include_nsfw", True)
    finally:
        conn.close()
    with qtbot.waitSignal(win.search_index_built, timeout=20_000):
        win._after_settings_saved(["include_nsfw"])
    # The old list is dropped at once, so a stale index can never show an adult title.
    type_in(qtbot, win, "velvet hidden")
    assert row_titles(win.search_box) == ["Velvet Hidden"]
    win.search_box.field.clear()
    conn = win.ctx.connect("me")
    try:
        settings.set_value(conn, "include_nsfw", False)
    finally:
        conn.close()
    win._after_settings_saved(["include_nsfw"])
    assert not win.search_box.ready  # dropped before the new one arrives
    assert win.search_box.index is None


# -- the keyboard -----------------------------------------------------------------------


def current_title(box):
    return box.results.rows[box.results.current].hit.title


def test_arrow_keys_move_through_the_results_and_enter_opens_one(qtbot, win):
    box = win.search_box
    win.focus_search()
    type_in(qtbot, win, "neon")
    assert current_title(box) == "Neon"  # the best match is ready for Enter
    qtbot.keyClick(box.field, Qt.Key.Key_Down)
    qtbot.keyClick(box.field, Qt.Key.Key_Down)
    assert current_title(box) == "Neon Genesis Example"
    qtbot.keyClick(box.field, Qt.Key.Key_Up)
    assert current_title(box) == "Neon Garden"
    for _ in range(20):
        qtbot.keyClick(box.field, Qt.Key.Key_Down)
    assert current_title(box) == "Neon Lights"  # the end: it doesn't wrap
    for _ in range(20):
        qtbot.keyClick(box.field, Qt.Key.Key_Up)
    assert current_title(box) == "Neon"
    qtbot.keyClick(box.field, Qt.Key.Key_Down)
    qtbot.keyClick(box.field, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[0]
    qtbot.waitUntil(lambda: dialog.loaded)
    assert dialog.heading.text() == "Neon Garden"
    assert not box.results.isVisible()  # the list closes behind it


def test_rows_have_accessible_names_and_the_field_describes_the_highlighted_one(qtbot, win):
    box = win.search_box
    win.focus_search()
    assert box.field.accessibleDescription() == ""
    type_in(qtbot, win, "neon")
    rows = box.results.rows
    for row in rows:
        assert row.hit.title in row.accessibleName() and row.hit.line in row.accessibleName()
    first = box.field.accessibleDescription()
    assert rows[0].accessibleName() in first and f"1 of {len(rows)}" in first
    qtbot.keyClick(box.field, Qt.Key.Key_Down)
    second = box.field.accessibleDescription()
    assert rows[1].accessibleName() in second and f"2 of {len(rows)}" in second
    box.close_results()
    assert box.field.accessibleDescription() == ""  # nothing highlighted


def test_a_click_on_a_result_opens_it(qtbot, win):
    box = win.search_box
    type_in(qtbot, win, "neon ferry")
    row = box.results.rows[0]
    assert row.hit.medium == "artist"
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[0]
    qtbot.waitUntil(lambda: dialog.loaded)
    assert dialog.heading.text() == "Neon Ferry"


# -- what a result opens ------------------------------------------------------------------


def open_hit(qtbot, win, text, index=0):
    type_in(qtbot, win, text)
    win.search_box.results.choose(index)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[-1]
    qtbot.waitUntil(lambda: dialog.loaded, timeout=5000)
    return dialog


def test_a_title_opens_its_details_with_a_link(qtbot, win, monkeypatch):
    opened = []
    monkeypatch.setattr(item_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url))
    dialog = open_hit(qtbot, win, "neon garden")
    assert dialog.heading.text() == "Neon Garden"
    text = " ".join(label_texts(dialog))
    for expected in (
        "9 of 10",
        "8.12",
        "Completed",
        "2024-01-02",
        "2024-02-03",
        "A made-up story.",
    ):
        assert expected in text
    assert dialog.link_button.text() == "Open on MyAnimeList"
    assert dialog.link_button.isEnabled()
    dialog.link_button.click()
    assert [u.toString() for u in opened] == ["https://myanimelist.net/anime/100"]
    assert all(lab.textFormat() == Qt.TextFormat.PlainText for lab in dialog.findChildren(QLabel))


def test_a_book_and_a_film_open_too(qtbot, win):
    book = open_hit(qtbot, win, "garden atlas")
    text = " ".join(label_texts(book))
    assert "4.5★" in text and "Ada Example" in text and "320" in text and "2025-01-20" in text
    assert book.link_button.text() == "Open on Hardcover"
    film = open_hit(qtbot, win, "neon frontier")
    assert "8.5 of 10" in " ".join(label_texts(film))
    assert film.link_button.text() == "Open on TMDB"


def test_an_artist_opens_with_plays_tracks_and_albums(qtbot, win):
    dialog = open_hit(qtbot, win, "neon ferry")
    assert dialog.heading.text() == "Neon Ferry"
    text = " ".join(label_texts(dialog))
    assert "2025-10-01" in text and "2025-10-03" in text
    assert [s.text() for s in dialog.section_titles] == ["Top tracks", "Top albums"]
    titles = [row.row.title for row in dialog.rows]
    assert titles == ["Signal 1", "Static 2", "Harbor Lights"]
    assert dialog.link_button.text() == "Open on Last.fm"


def test_escape_closes_the_window(qtbot, win):
    dialog = open_hit(qtbot, win, "neon garden")
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not open_dialogs(win))


def test_a_result_that_vanished_says_so(qtbot, win):
    type_in(qtbot, win, "neon garden")
    hit = win.search_box.results.rows[0].hit
    conn = win.ctx.connect("me")
    try:
        conn.execute("UPDATE stg_mal_list_entries SET removed_at = '2026-10-02 00:00:00'")
    finally:
        conn.close()
    win.open_search_hit(hit)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[0]
    qtbot.waitUntil(lambda: dialog.loaded)
    assert "isn't in your library" in " ".join(label_texts(dialog))


# -- the collapsed rail --------------------------------------------------------------------


def test_collapsed_the_field_is_an_icon_that_opens_the_sidebar(qtbot, win):
    box = win.search_box
    win.set_nav_collapsed(True, remember=False)
    assert box.field.isHidden() and not box.rail.isHidden()
    assert "Search" in box.rail.toolTip()
    qtbot.mouseClick(box.rail, Qt.MouseButton.LeftButton)
    assert not win.nav_collapsed
    assert not box.field.isHidden() and box.rail.isHidden()
    qtbot.waitUntil(box.field.hasFocus)
    # Leaving the search puts the sidebar back the way it was.
    qtbot.keyClick(box.field, Qt.Key.Key_Escape)
    assert win.nav_collapsed
    assert box.field.isHidden()


def test_ctrl_k_opens_a_collapsed_sidebar_too(qtbot, win):
    win.set_nav_collapsed(True, remember=False)
    qtbot.keyClick(win, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    assert not win.nav_collapsed
    qtbot.waitUntil(win.search_box.field.hasFocus)


def test_opening_a_result_from_the_rail_puts_the_rail_back(qtbot, win):
    win.set_nav_collapsed(True, remember=False)
    win.focus_search()
    type_in(qtbot, win, "neon garden")
    win.search_box.results.choose(0)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    assert win.nav_collapsed
    assert win.search_box.field.text() == ""


def test_opening_the_sidebar_for_a_search_is_not_remembered(win):
    from taste.desktop import ui_state

    win.set_nav_collapsed(True)
    win.focus_search()
    assert not win.nav_collapsed
    assert ui_state.load().get("nav_collapsed") is True


# -- speed on the big made-up library ----------------------------------------------------------


def test_a_keystroke_puts_rows_on_screen_quickly(qtbot, library):  # noqa: F811
    win = library
    rebuild(qtbot, win)
    box = win.search_box
    started = time.perf_counter()
    box.show_results("a")  # the first one makes the rows every later keystroke reuses
    first = time.perf_counter() - started
    times = []
    for word in ["ne", "star", "garden", "hollow", "example", "ii", "a", "ne"]:
        started = time.perf_counter()
        box.show_results(word)
        times.append(time.perf_counter() - started)
        assert box.results.isVisible()
    print(
        f"drop-down: first {first * 1000:.1f} ms, then median "
        f"{sorted(times)[len(times) // 2] * 1000:.1f} ms, worst {max(times) * 1000:.1f} ms"
    )
    # Medians are the speed; a loaded machine can stretch any single call.
    assert first < 1.0
    assert sorted(times)[len(times) // 2] < 0.040
    assert max(times) < 0.250
    # Reused rows: a keystroke never grows the window's widget count.
    rows = len(box.results._row_pool)
    box.show_results("ne")
    assert len(box.results._row_pool) == rows


# -- more of a medium, the fade, and the first keystroke ------------------------------------


def add_anime(qtbot, win, count: int, word: str = "Tale") -> None:
    conn = win.ctx.connect("me")
    try:
        for n in range(count):
            search_world.anime(conn, 500 + n, f"Garden {word} {n:02d}", score=1 + n % 10)
    finally:
        conn.close()
    rebuild(qtbot, win)


def anime_titles(box) -> list[str]:
    return [row.hit.title for row in box.results.rows if row.hit.medium == "anime"]


def test_a_medium_starts_with_five_and_show_more_reveals_fifteen_at_a_time(qtbot, win):
    add_anime(qtbot, win, 40)
    box = win.search_box
    type_in(qtbot, win, "garden tale")
    assert len(anime_titles(box)) == 5
    assert [m.text.text() for m in box.results.mores] == ["Show 15 more anime"]
    more = box.results.mores[0]
    qtbot.mouseClick(more, Qt.MouseButton.LeftButton)
    assert len(anime_titles(box)) == 20
    assert [m.text.text() for m in box.results.mores] == ["Show 15 more anime"]
    qtbot.mouseClick(box.results.mores[0], Qt.MouseButton.LeftButton)
    assert len(anime_titles(box)) == 35
    assert [m.text.text() for m in box.results.mores] == ["Show 5 more anime"]
    qtbot.mouseClick(box.results.mores[0], Qt.MouseButton.LeftButton)
    assert len(anime_titles(box)) == 40 and not box.results.mores
    # Best matches stay first and nothing repeats.
    assert len(set(anime_titles(box))) == 40


def test_show_more_is_a_stop_for_the_arrow_keys_and_enter(qtbot, win):
    add_anime(qtbot, win, 12)
    box = win.search_box
    win.focus_search()
    type_in(qtbot, win, "garden tale")
    results = box.results
    for _ in range(5):
        qtbot.keyClick(box.field, Qt.Key.Key_Down)
    assert results.current == 5 and results.stops[5] is results.mores[0]  # the line after five
    assert results.current_row is None
    assert "Show 7 more anime" in box.field.accessibleDescription()
    qtbot.keyClick(box.field, Qt.Key.Key_Return)  # opens more, it does not open a result
    assert not open_dialogs(win) and len(anime_titles(box)) == 12
    # The highlight went to the first new result: Down carries on from there.
    assert results.current_row is not None and results.current_row.hit.title == anime_titles(box)[5]
    qtbot.keyClick(box.field, Qt.Key.Key_Down)
    assert results.current_row.hit.title == anime_titles(box)[6]


def test_a_medium_keeps_its_best_sixty_and_says_the_rest_are_left(qtbot, win):
    add_anime(qtbot, win, 70)
    box = win.search_box
    type_in(qtbot, win, "garden tale")
    for _ in range(5):
        box.results.expand("anime")
    assert len(anime_titles(box)) == 60 and not box.results.mores
    assert any("and 10 more anime" in t for t in label_texts(box.results))


def test_a_new_search_starts_every_medium_over(qtbot, win):
    add_anime(qtbot, win, 30)
    box = win.search_box
    type_in(qtbot, win, "garden tale")
    box.results.expand("anime")
    assert len(anime_titles(box)) == 20
    type_in(qtbot, win, "garden tale 1")
    assert len(anime_titles(box)) <= 5


def test_the_best_match_is_still_first_among_the_shown_and_the_hidden(qtbot, win):
    add_anime(qtbot, win, 20)
    conn = win.ctx.connect("me")
    try:
        search_world.anime(conn, 900, "Garden Tale", score=9)  # an exact name
    finally:
        conn.close()
    rebuild(qtbot, win)
    type_in(qtbot, win, "garden tale")
    assert anime_titles(win.search_box)[0] == "Garden Tale"


def test_the_list_fades_in_when_it_opens_and_not_again_on_a_keystroke(qtbot, win, monkeypatch):
    from taste.desktop import motion

    monkeypatch.setattr(motion, "override", "full")
    box = win.search_box
    box.field.clear()
    qtbot.keyClicks(box.field, "neon")
    qtbot.waitUntil(lambda: box.shown_for == "neon", timeout=15_000)
    assert box.results.graphicsEffect() is not None  # fading in
    assert box.results._fade is not None
    qtbot.waitUntil(lambda: box.results.graphicsEffect() is None, timeout=3000)
    qtbot.keyClicks(box.field, " g")
    qtbot.waitUntil(lambda: box.shown_for == "neon g", timeout=15_000)
    assert box.results.graphicsEffect() is None  # already open: no new fade


def test_the_list_opens_at_once_with_motion_off(qtbot, win):
    type_in(qtbot, win, "neon")
    assert win.search_box.results.graphicsEffect() is None
    assert win.search_box.results.isVisible()


def test_entering_the_field_makes_the_rows_ahead_of_the_first_keystroke(qtbot, win):
    from taste.desktop import search_box

    results = win.search_box.results
    before = len(results._row_pool)
    win.focus_search()
    qtbot.waitUntil(lambda: len(results._row_pool) >= search_box.PREWARM_ROWS, timeout=3000)
    assert len(results._row_pool) >= max(before, search_box.PREWARM_ROWS)
    assert not results.isVisible()  # ready, and not in the way
    made = len(results._row_pool)
    win.search_box.show_results("neon")
    assert len(results._row_pool) == made  # the first search made no widgets
    assert all(row.isVisible() for row in results.rows)


def test_a_keystroke_shows_its_results_soon_after_the_pause(qtbot, win):
    box = win.search_box
    win.focus_search()
    qtbot.waitUntil(lambda: len(box.results._row_pool) >= 20, timeout=3000)
    waits = []
    for word in ["neon", "garden", "neon g", "frontier", "neon ferry"]:
        box.field.clear()
        started = time.perf_counter()
        qtbot.keyClicks(box.field, word)
        qtbot.waitUntil(lambda w=word: box.shown_for == w, timeout=15_000)
        waits.append(time.perf_counter() - started)
    print(
        f"keystroke to results: median {sorted(waits)[2] * 1000:.0f} ms (pause {box.DELAY_MS} ms)"
    )
    assert sorted(waits)[2] < 0.25  # the pause plus the work, on a loaded machine too


# -- Enter, the results page, and one thing after another --------------------------------------


def test_enter_in_the_field_opens_the_results_page_but_enter_on_a_row_opens_that_row(qtbot, win):
    box = win.search_box
    win.focus_search()
    type_in(qtbot, win, "neon")
    assert current_title(box) == "Neon"  # highlighted by default, not chosen
    qtbot.keyClick(box.field, Qt.Key.Key_Return)  # no arrow key: the page
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.search_page)
    assert not open_dialogs(win) and win.search_page.query == "neon"
    assert not box.results.isVisible() and box.field.text() == ""
    win.leave_search()
    win.focus_search()
    type_in(qtbot, win, "neon")
    qtbot.keyClick(box.field, Qt.Key.Key_Down)  # the arrow keys chose a row
    qtbot.keyClick(box.field, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    assert win.stack.currentWidget() is not win.search_page
    dialog = open_dialogs(win)[0]
    qtbot.waitUntil(lambda: dialog.loaded)
    assert dialog.heading.text() == "Neon Garden"


def test_enter_closes_the_list_first_and_the_page_and_the_rail_follow_in_turn(
    qtbot, win, monkeypatch
):
    from taste.desktop import motion

    win.set_nav_collapsed(True, remember=False)
    monkeypatch.setattr(motion, "override", "full")
    win.focus_search()  # opens the sidebar for the search
    assert not win.nav_collapsed
    type_in(qtbot, win, "neon")
    qtbot.keyClick(win.search_box.field, Qt.Key.Key_Return)
    assert not win.search_box.results.isVisible()  # the list is gone at once
    assert win.stack.currentWidget() is not win.search_page  # and the page is not up yet
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.search_page, timeout=3000)
    assert not win.nav_collapsed  # the sidebar folds only after that
    qtbot.waitUntil(lambda: win.nav_collapsed, timeout=3000)
    qtbot.wait(500)  # the slide ends before the window goes (an animation outliving it warns)


def test_a_sidebar_the_user_had_open_stays_open(qtbot, win, monkeypatch):
    from taste.desktop import motion

    monkeypatch.setattr(motion, "override", "full")
    win.focus_search()
    type_in(qtbot, win, "neon")
    win.search_box.results.choose(0)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)), timeout=3000)
    qtbot.wait(700)
    assert not win.nav_collapsed


def test_picking_a_result_closes_the_list_then_opens_the_sheet(qtbot, win, monkeypatch):
    from taste.desktop import motion

    monkeypatch.setattr(motion, "override", "full")
    type_in(qtbot, win, "neon garden")
    win.search_box.results.choose(0)
    assert not win.search_box.results.isVisible() and not open_dialogs(win)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)), timeout=3000)


def test_the_list_stays_while_the_field_has_text_even_through_an_empty_moment(qtbot, win):
    box = win.search_box
    box.empty_timer.setInterval(1000)  # a loaded machine can be slow between two keys
    type_in(qtbot, win, "neon")
    assert box.results.isVisible()
    box.field.clear()  # backspacing through nothing
    assert box.results.isVisible() and box.empty_timer.isActive()  # still there for a moment
    qtbot.keyClicks(box.field, "ne")
    qtbot.waitUntil(lambda: box.shown_for == "ne", timeout=15_000)
    assert box.results.isVisible() and not box.empty_timer.isActive()
    box.field.clear()  # and left empty it does close
    qtbot.waitUntil(lambda: not box.results.isVisible(), timeout=5000)


def test_spaces_alone_leave_the_list_as_it_is(qtbot, win):
    box = win.search_box
    type_in(qtbot, win, "neon")
    qtbot.keyClick(box.field, Qt.Key.Key_Space)
    qtbot.wait(150)
    assert box.results.isVisible()


def test_every_row_in_the_list_has_a_title(qtbot, win):
    conn = win.ctx.connect("me")
    try:
        search_world.anime(conn, 170, "", en="", ja=None, score=2)
        conn.execute(
            "UPDATE stg_mal_anime SET synonyms_json = '[\"kqq name\"]' WHERE mal_anime_id = 170"
        )
        search_world.anime(conn, 171, "", en="", ja="Kqq Original", score=2)
    finally:
        conn.close()
    rebuild(qtbot, win)
    type_in(qtbot, win, "kqq")
    assert sorted(row_titles(win.search_box)) == ["Kqq Original", "kqq name"]
    assert all(row.title.text().strip() for row in win.search_box.results.rows)
    type_in(qtbot, win, "untitled")
    assert row_titles(win.search_box) == []  # nothing is called that here
