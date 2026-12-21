"""The Search results page: Enter in the sidebar's field opens it inside the main window, with
the query in its own field, tabs with counts, cards 15 to a page, a sheet when a card is
clicked, and Back to where the search began. Real widgets, offscreen, on the small made-up
library in tests/search_world.py."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QScrollBar

from taste.desktop import search_page, sheets
from taste.desktop.main_window import PAGES
from tests import search_world
from tests.test_search_ui import add_anime, open_dialogs, rebuild, type_in, win  # noqa: F401


def enter(qtbot, win, text):  # noqa: F811
    """Type in the sidebar field and press Enter, like a person does."""
    win.focus_search()
    type_in(qtbot, win, text)
    qtbot.keyClick(win.search_box.field, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.search_page)
    return win.search_page


def titles(page):
    return [card.hit.title for card in page.cards]


def test_enter_opens_the_page_inside_the_window_with_the_query(qtbot, win):  # noqa: F811
    before = set(QApplication.topLevelWidgets())
    page = enter(qtbot, win, "neon")
    new = [w for w in set(QApplication.topLevelWidgets()) - before if w.isVisible()]
    assert not new  # a page, not a window (hidden pooled labels are not windows on screen)
    assert page.field.text() == "neon" and page.query == "neon"
    assert win.search_box.field.text() == "" and not win.search_box.results.isVisible()
    assert page.tab == "all" and page.counts["all"] == sum(
        page.counts[m] for m in ("anime", "film", "tv", "book", "artist", "track")
    )
    assert titles(page)[:2] == ["Neon", "Neon Garden"]  # the same ranking as the drop-down
    assert page.field.hasFocus() or win.focusWidget() is page.field
    # It is not a stop in the sidebar.
    assert win.search_page not in [win.page_for(name) for name in PAGES]


def test_the_tabs_show_counts_and_filter(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "neon")
    assert page.tabs.buttons["all"].text() == f"All · {page.counts['all']}"
    assert page.tabs.buttons["anime"].text() == "Anime · 4"
    assert page.tabs.buttons["film"].text() == "Films · 1"
    page.tabs.buttons["film"].click()
    assert page.tab == "film" and titles(page) == ["Neon Frontier Film"]
    page.tabs.buttons["anime"].click()
    assert titles(page) == ["Neon", "Neon Garden", "Neon Genesis Example", "Garden of Neon"]
    page.tabs.buttons["tv"].click()
    assert titles(page) == [] and page.note.text().startswith("No tv match")


def test_results_come_fifteen_to_a_page_with_a_pager(qtbot, win):  # noqa: F811
    add_anime(qtbot, win, 40)
    page = enter(qtbot, win, "garden tale")
    page.tabs.buttons["anime"].click()
    assert page.counts["anime"] == 40 and len(page.cards) == 15
    assert page.showing.text() == "1 to 15 of 40" and page.pager.isVisible()
    assert [b.text() for b in page.pager.numbers if b.isVisible()] == ["1", "2", "3"]
    page.pager.next.click()
    assert page.page == 1 and page.showing.text() == "16 to 30 of 40"
    page.pager.numbers[2].click()
    assert len(page.cards) == 10 and page.showing.text() == "31 to 40 of 40"
    assert not page.pager.next.isEnabled()
    page.pager.previous.click()
    assert page.page == 1 and len(page.cards) == 15
    assert len({hit.key for hit in page.hits}) == 40  # nothing repeated


def test_a_card_opens_its_details_sheet_and_the_page_keeps_its_place(qtbot, win):  # noqa: F811
    add_anime(qtbot, win, 40)
    page = enter(qtbot, win, "garden tale")
    page.tabs.buttons["anime"].click()
    page.pager.next.click()
    card = page.cards[2]
    wanted = card.hit.title
    qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[0]
    qtbot.waitUntil(lambda: dialog.loaded, timeout=5000)
    assert dialog.heading.text() == wanted
    assert win.stack.currentWidget() is page  # the page is still behind the sheet
    dialog.reject()
    assert (page.query, page.tab, page.page) == ("garden tale", "anime", 1)
    assert win.focusWidget() is card  # focus goes back to the card that was clicked


def test_enter_or_space_on_a_focused_card_opens_it(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "neon garden")
    card = page.cards[0]
    card.setFocus()
    qtbot.keyClick(card, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    assert open_dialogs(win)[0].hit == card.hit


def test_back_returns_to_the_page_it_came_from(qtbot, win):  # noqa: F811
    win.show_page("Books")
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.reports)
    page = enter(qtbot, win, "neon")
    page.back_button.click()
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.reports)
    # Alt+Left does the same, and so does the mouse's back button.
    enter(qtbot, win, "neon")
    qtbot.keyClick(win, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert win.stack.currentWidget() is win.reports
    enter(qtbot, win, "neon")
    qtbot.mouseClick(page.showing, Qt.MouseButton.BackButton)
    assert win.stack.currentWidget() is win.reports
    # Clicking the sidebar row of the page underneath leaves too, and so does another row.
    enter(qtbot, win, "neon")
    qtbot.mouseClick(win.sidebar.item(PAGES.index("Books")), Qt.MouseButton.LeftButton)
    assert win.stack.currentWidget() is win.reports
    enter(qtbot, win, "neon")
    win.sidebar.setCurrentRow(PAGES.index("Settings"))
    assert win.stack.currentWidget() is win.settings


def test_back_with_a_sheet_open_closes_the_sheet_first(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "neon garden")
    win.open_search_hit(page.cards[0].hit)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    win.go_back()
    assert sheets.current_sheet(win) is None and win.stack.currentWidget() is page


def test_editing_the_page_field_searches_live(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "neon")
    page.field.selectAll()
    qtbot.keyClicks(page.field, "velvet")
    qtbot.waitUntil(lambda: page.query == "velvet" and page.counts["all"] > 0, timeout=3000)
    assert titles(page) == ["Velvet Static"]
    page.field.clear()
    qtbot.waitUntil(lambda: page.query == "", timeout=3000)
    assert page.cards == [] and "Type something" in page.note.text()
    qtbot.keyClicks(page.field, "zzzz")
    qtbot.waitUntil(lambda: page.query == "zzzz", timeout=3000)
    assert "Nothing found" in page.note.text()


def test_the_page_answers_again_when_the_index_is_rebuilt(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "garden tale")
    assert page.counts["anime"] == 0
    add_anime(qtbot, win, 3)  # rebuilds the index, as a sync does
    qtbot.waitUntil(lambda: page.counts["anime"] == 3, timeout=5000)
    assert len(page.cards) == 3 and page.query == "garden tale"


def test_the_page_says_so_while_the_library_is_still_being_read(qtbot, win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(win, "rebuild_search", lambda drop=False: None)  # the read is slow
    win.search_box.clear_index()
    page = enter(qtbot, win, "neon")
    assert "Still reading" in page.note.text()
    monkeypatch.delattr(win, "rebuild_search")  # the real read, from here
    rebuild(qtbot, win)
    assert page.counts["all"] > 0 and page.cards


def test_a_new_profile_starts_with_no_query(qtbot, win):  # noqa: F811
    page = enter(qtbot, win, "neon")
    assert win.new_profile(("other", "Other"))
    assert page.query == "" and page.field.text() == ""
    assert win.stack.currentWidget() is not page


def test_cards_are_plain_text_and_never_blank(qtbot, win):  # noqa: F811
    conn = win.ctx.connect("me")
    try:
        search_world.anime(conn, 150, "<b>Bold</b> Zed & Co", score=4)
        search_world.anime(conn, 151, "", en="", ja=None, score=3)
    finally:
        conn.close()
    rebuild(qtbot, win)
    page = enter(qtbot, win, "zed")
    card = page.cards[0]
    assert card.title.text() == "<b>Bold</b> Zed & Co"
    from PySide6.QtWidgets import QLabel

    assert all(lab.textFormat() == Qt.TextFormat.PlainText for lab in page.findChildren(QLabel))
    page.field.setText("untitled")
    page._search_now()
    assert titles(page) == ["Untitled"] and page.cards[0].title.text() == "Untitled"


def test_split_line_puts_my_number_on_the_right():
    from taste.search import Hit

    anime = Hit("anime", 1, "A", "You 9 · MAL 8.1", None)
    assert search_page.split_line(anime) == ("MAL 8.1", "You 9")
    planned = Hit("anime", 1, "A", "Plan to watch · MAL 8.1", None)
    assert search_page.split_line(planned) == ("MAL 8.1", "Plan to watch")
    book = Hit("book", 1, "B", "Ada Example · You 4.5★ · Hardcover 4.3", None)
    assert search_page.split_line(book) == ("Ada Example · Hardcover 4.3", "You 4.5★")
    track = Hit("track", 1, "T", "Some Band · 12 plays", None)
    assert search_page.split_line(track) == ("Some Band", "12 plays")
    artist = Hit("artist", 1, "Z", "310 plays", None)
    assert search_page.split_line(artist) == ("", "310 plays")


def test_a_wide_window_gets_more_columns_not_wider_cards():
    narrow = search_page.plan(900, 520)
    wide = search_page.plan(2284, 1100)
    assert wide.cols > narrow.cols and wide.vertical
    for size in ((1644, 760), (2284, 1100), (3170, 1000), (3500, 1600), (904, 520), (300, 400)):
        got = search_page.plan(*size)
        # Never more than one empty slot in the last row, and a page of 15 fits the height
        # unless the window is too small for it (then a scroll holds it).
        assert got.cols * -(-search_page.PAGE_SIZE // got.cols) - search_page.PAGE_SIZE <= 1
        rows = -(-search_page.PAGE_SIZE // got.cols)
        if size[1] >= 760:
            assert rows * got.cell_h + search_page.GAP * (rows - 1) <= size[1]
    assert search_page.plan(300, 400).cols == 1  # a sliver still gets a plan


def test_the_page_never_scrolls_sideways_at_the_smallest_window(qtbot, win):  # noqa: F811
    """1180 x 820 and up are checked in test_resolutions.py; this is the window's minimum."""
    add_anime(qtbot, win, 20)
    win.resize(900, 620)
    page = enter(qtbot, win, "garden tale")
    qtbot.wait(150)
    bars = [
        b
        for b in page.findChildren(QScrollBar)
        if b.orientation() == Qt.Orientation.Horizontal and b.isVisible() and b.maximum()
    ]
    assert not bars
    right = page.mapToGlobal(QPoint(page.width(), 0)).x()
    assert all(card.mapToGlobal(QPoint(card.width(), 0)).x() <= right for card in page.cards)


def test_posters_keep_their_shape_and_music_is_square(qtbot, win):  # noqa: F811
    add_anime(qtbot, win, 20)
    for size in ((1180, 820), (1920, 1080), (2560, 1380)):
        win.resize(*size)
        page = enter(qtbot, win, "garden tale")
        qtbot.wait(150)
        anime = [c for c in page.cards if c.hit.medium == "anime"]
        assert anime, size
        for card in anime:
            art = card.art.art_size
            assert art.height() > art.width(), size  # portrait, never a landscape crop
            assert abs(art.width() / art.height() - search_page.ASPECT) < 0.08 or not card.vertical
        page.tabs.buttons["all"].click()
        music = [c for c in page.cards if c.hit.medium in ("artist", "track")]
        for card in music:
            assert card.art.art_size.width() == card.art.art_size.height() or not card.vertical


def test_tall_cards_are_sized_to_a_poster(qtbot, win):  # noqa: F811
    add_anime(qtbot, win, 20)
    win.resize(2560, 1380)
    page = enter(qtbot, win, "garden tale")
    page.tabs.buttons["anime"].click()
    qtbot.wait(150)
    card = page.cards[0]
    assert card.vertical and page._geometry[0] >= 5  # many columns on a wide window
    art = card.art.art_size
    assert abs(art.width() / art.height() - search_page.ASPECT) < 0.03
