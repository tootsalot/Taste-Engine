"""A row in a chart's list opens that title's details, the same sheet a search result
opens, over the list; closing it brings the list back as it was. Real widgets, offscreen,
made-up data."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from taste import details, item_details
from taste.desktop import sheets
from taste.desktop.details_dialog import PAGE_SIZE, DetailsDialog
from taste.desktop.item_dialog import ItemDialog
from tests.test_details_ui import close_dialog, finish, me, open_fake, show_page  # noqa: F401
from tests.test_fill import library, pump  # noqa: F401 (the made-up library fixture)


def linked_details(n: int = 3) -> details.Details:
    rows = [
        details.Row(f"Track {i}", "Example Band", "2 plays", None, 2, medium="track", key=i)
        for i in range(n)
    ]
    rows.append(details.Row("An album", "Example Band", "9 plays", None, 9))  # nothing to open
    return details.build("Plays in March 2026", "music", rows, noun="track")


def item_sheets(parent) -> list[ItemDialog]:
    return [d for d in parent.findChildren(ItemDialog) if d.isVisible()]


def test_a_row_with_details_opens_them_over_the_list_and_closing_brings_the_list_back(
    qtbot,
    me,  # noqa: F811
):
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, linked_details(PAGE_SIZE + 3))
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    dialog.next_page()
    assert dialog.page == 1
    row = dialog.rows[0]
    assert row.opens and row.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert row.cursor().shape() == Qt.CursorShape.PointingHandCursor
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    opened = dialog.opened
    assert isinstance(opened, ItemDialog) and opened.isVisible()
    assert opened.hit.medium == "track" and opened.hit.key == PAGE_SIZE
    assert not dialog.isVisible()  # waiting under it, not closed
    assert sheets.current_sheet(parent) is opened
    qtbot.waitUntil(lambda: opened.loaded, timeout=10000)
    qtbot.keyClick(opened, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert not opened.isVisible()
    assert dialog.isVisible() and sheets.current_sheet(parent) is dialog
    assert dialog.page == 1 and dialog.rows[0].title.text() == f"Track {PAGE_SIZE}"
    assert dialog.rows[0].hasFocus()  # focus goes back to the row that opened it
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and sheets.current_sheet(parent) is None


def test_the_keyboard_opens_a_row_and_a_row_with_nothing_to_open_takes_no_focus(
    qtbot,
    me,  # noqa: F811
):
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, linked_details())
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    album = dialog.rows[-1]
    assert not album.opens and album.focusPolicy() == Qt.FocusPolicy.NoFocus
    qtbot.mouseClick(album, Qt.MouseButton.LeftButton)
    assert dialog.opened is None and dialog.isVisible()
    first = dialog.rows[0]
    first.setFocus()
    qtbot.keyClick(first, Qt.Key.Key_Return)
    assert isinstance(dialog.opened, ItemDialog) and dialog.opened.hit.key == 0
    dialog.opened.reject()
    QApplication.processEvents()
    dialog.rows[1].setFocus()
    qtbot.keyClick(dialog.rows[1], Qt.Key.Key_Space)
    assert dialog.opened.hit.key == 1


def test_closing_every_sheet_or_opening_another_list_closes_the_one_underneath_too(
    qtbot,
    me,  # noqa: F811
):
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, linked_details())
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    opened = dialog.open_row(dialog.items[0])
    sheets.close_all(parent)
    QApplication.processEvents()
    assert sheets.current_sheet(parent) is None
    assert not dialog.isVisible() and not opened.isVisible()
    # An ordinary open replaces the whole stack: nothing comes back from under it.
    first, _ = open_fake(ctx, parent, linked_details())
    qtbot.waitUntil(lambda: first.loaded, timeout=10000)
    top = first.open_row(first.items[0])
    second, _ = open_fake(ctx, parent, linked_details())
    QApplication.processEvents()
    assert sheets.current_sheet(parent) is second
    assert not first.isVisible() and not top.isVisible()
    second.reject()
    QApplication.processEvents()
    assert sheets.current_sheet(parent) is None and not first.isVisible()


def opens_a_card(qtbot, win, dialog: DetailsDialog) -> ItemDialog:
    """The first row on the list opens a sheet that finds its title in the library."""
    row = dialog.rows[0]
    assert row.opens, row.row
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    opened = dialog.opened
    qtbot.waitUntil(lambda: opened.loaded, timeout=10000)
    assert opened.subtitle.text() not in (
        "This isn't in your library any more.",
        "Couldn't load this. Close it and try again in a moment.",
    ), (row.row, opened.subtitle.text())
    opened.reject()
    QApplication.processEvents()
    assert dialog.isVisible()
    return opened


def test_every_kind_of_chart_list_opens_its_rows_details(qtbot, library):  # noqa: F811
    win = library
    win.resize(1500, 900)
    pump()
    # Music: plays at the busiest hour, each row a track.
    show_page(win, "Music")
    music = win.reports.music
    music.hour_chart.index_clicked.emit(max(range(24), key=lambda h: music.stats.by_hour[h]))
    opened = opens_a_card(qtbot, win, finish(qtbot, win))
    assert opened.hit.medium == "track"
    close_dialog(win)
    # Anime: the most used score.
    show_page(win, "Anime")
    anime = win.reports.anime
    anime.spread.index_clicked.emit(max(range(10), key=lambda i: anime.stats.scores[i]))
    assert opens_a_card(qtbot, win, finish(qtbot, win)).hit.medium == "anime"
    close_dialog(win)
    # Books: the busiest year.
    show_page(win, "Books")
    books = win.reports.books
    per_year = books.stats.per_year
    books.per_year.index_clicked.emit(per_year.index(max(per_year, key=lambda kv: kv[1])))
    assert opens_a_card(qtbot, win, finish(qtbot, win)).hit.medium == "book"
    close_dialog(win)
    # Films: the most used rating.
    show_page(win, "Films and TV")
    screen = win.reports.screen
    screen.spread.index_clicked.emit(max(range(20), key=lambda i: screen.stats.film_spread[i]))
    assert opens_a_card(qtbot, win, finish(qtbot, win)).hit.medium == "film"
    close_dialog(win)
    # The Dashboard: Your scores, and a point of Taste over time.
    show_page(win, "Dashboard")
    board = win.dashboard
    board.score_chart.index_clicked.emit(max(range(10), key=lambda i: board.score_chart.values[i]))
    assert opens_a_card(qtbot, win, finish(qtbot, win)).hit.medium == "anime"
    close_dialog(win)
    for line in board.trend_chart.lines:
        point = line.points[-1]
        board.trend_chart.index_clicked.emit(board.trend_chart.index_for(line.kind, point.year))
        medium = opens_a_card(qtbot, win, finish(qtbot, win)).hit.medium
        assert (
            medium in {"anime": ("anime",), "screen": ("film", "tv"), "books": ("book",)}[line.kind]
        )
        close_dialog(win)


def test_an_artists_top_track_opens_its_own_details_over_the_artist(qtbot, library):  # noqa: F811
    from taste.desktop.item_dialog import open_item
    from taste.search import Hit

    win = library
    conn = win.ctx.connect(win.current_profile())
    try:
        name = conn.execute(
            "SELECT c.name FROM core_creators c JOIN core_item_creators ic "
            "ON ic.creator_id = c.creator_id WHERE ic.role = 'artist' AND ic.source = 'lastfm' "
            "LIMIT 1"
        ).fetchone()[0]
        card = item_details.describe(conn, "artist", name)
    finally:
        conn.close()
    assert card is not None and card.sections[0].rows[0].medium == "track"
    artist = open_item(win.ctx, win, win.current_profile(), Hit("artist", name, name, "", None))
    qtbot.waitUntil(lambda: artist.loaded, timeout=10000)
    track = artist.open_row(artist.rows[0].row)
    qtbot.waitUntil(lambda: track.loaded, timeout=10000)
    assert track.hit.medium == "track" and not artist.isVisible()
    track.reject()
    QApplication.processEvents()
    assert artist.isVisible()
    artist.reject()
    QApplication.processEvents()


@pytest.mark.parametrize("medium", ["anime", "film", "tv", "book"])
def test_sheet_keys_name_each_title_by_what_its_sheet_reads(library, medium):  # noqa: F811
    win = library
    media = {"anime": "anime", "film": "film", "tv": "tv_show", "book": "book"}[medium]
    conn = win.ctx.connect(win.current_profile())
    try:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT item_id FROM core_items WHERE media_type = ? LIMIT 5", (media,)
            )
        ]
        keys = details.sheet_keys(conn, ids)
        assert ids and set(keys) == set(ids)
        for found, key in keys.values():
            assert found == medium and isinstance(key, int)
    finally:
        conn.close()
