"""In-app sheets: they open inside the main window (no window of their own, so no second
title bar), dim the page, close with Esc, the x, or a click on the dimmed page, take
keyboard focus in and give it back, keep Tab inside, replace each other, and follow the
motion setting. Real widgets, offscreen, on the small made-up library in tests/search_world.py."""

import shiboken6
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from taste import details
from taste.desktop import motion, sheets
from taste.desktop.details_dialog import DetailsDialog, open_details
from taste.desktop.dialogs import ConfirmDeleteDialog
from taste.desktop.item_dialog import ItemDialog
from tests.test_search_ui import open_dialogs, type_in, win  # noqa: F401 (the window fixture)


def open_item_sheet(qtbot, win, text="neon garden") -> ItemDialog:  # noqa: F811
    type_in(qtbot, win, text)
    win.search_box.results.choose(0)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    dialog = open_dialogs(win)[-1]
    qtbot.waitUntil(lambda: dialog.loaded, timeout=5000)
    return dialog


def open_list_sheet(qtbot, win, count=40) -> DetailsDialog:  # noqa: F811
    rows = [details.Row(f"Track {i}", f"Artist {i}", f"{i} plays", None, i) for i in range(count)]
    found = details.build("Plays in March", "music", rows, noun="track")
    dialog = open_details(win.ctx, win, "me", lambda conn: found, "music")
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    return dialog


def test_a_sheet_opens_inside_the_window_and_adds_no_window(qtbot, win):  # noqa: F811
    before = set(QApplication.topLevelWidgets())
    dialog = open_item_sheet(qtbot, win)
    assert set(QApplication.topLevelWidgets()) == before  # nothing new as a window
    assert not dialog.isWindow() and dialog.window() is win
    assert dialog.isVisible() and win.rect().contains(dialog.mapTo(win, QPoint(0, 0)))
    # The page behind is dimmed by one painted layer, with no graphics effect anywhere.
    assert dialog.host.isVisible() and dialog.host.graphicsEffect() is None
    assert dialog.graphicsEffect() is None


def test_escape_closes_the_sheet(qtbot, win):  # noqa: F811
    open_item_sheet(qtbot, win)
    qtbot.keyClick(win.focusWidget(), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not open_dialogs(win))


def test_the_x_closes_the_sheet(qtbot, win):  # noqa: F811
    dialog = open_item_sheet(qtbot, win)
    assert dialog.close_button.text() == "×" and dialog.close_button.accessibleName() == "Close"
    qtbot.mouseClick(dialog.close_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not open_dialogs(win))


def test_a_click_on_the_dimmed_page_closes_it_and_one_inside_does_not(qtbot, win):  # noqa: F811
    dialog = open_item_sheet(qtbot, win)
    host = dialog.host
    inside = dialog.rect().center()
    qtbot.mouseClick(dialog, Qt.MouseButton.LeftButton, pos=inside)
    assert dialog.isVisible()
    qtbot.mouseClick(host, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
    qtbot.waitUntil(lambda: not open_dialogs(win))
    assert not host.isVisible()


def test_focus_moves_into_the_sheet_and_goes_back_where_it_was(qtbot, win):  # noqa: F811
    button = win.sidebar.item(1)
    button.setFocus()
    qtbot.waitUntil(button.hasFocus)
    dialog = open_item_sheet(qtbot, win)
    focus = win.focusWidget()
    assert focus is dialog or dialog.isAncestorOf(focus)
    dialog.reject()
    assert win.focusWidget() is button


def test_tab_never_leaves_the_sheet(qtbot, win):  # noqa: F811
    dialog = open_list_sheet(qtbot, win)
    seen = set()
    for step in range(14):
        key = Qt.Key.Key_Backtab if step >= 9 else Qt.Key.Key_Tab
        qtbot.keyClick(win.focusWidget(), key)
        focus = win.focusWidget()
        assert focus is dialog or dialog.isAncestorOf(focus), focus
        seen.add(focus)
    assert len(seen) > 3  # it walked the buttons in the sheet, and wrapped around


def test_opening_another_replaces_the_first(qtbot, win):  # noqa: F811
    first = open_item_sheet(qtbot, win)
    second = open_list_sheet(qtbot, win)
    assert win.findChildren(sheets.SheetHost)[0].sheet is second
    qtbot.waitUntil(lambda: not shiboken6.isValid(first) or not first.isVisible())
    assert sum(1 for s in win.findChildren(sheets.Sheet) if s.isVisible()) == 1


def test_a_profile_switch_closes_the_sheet(qtbot, win):  # noqa: F811
    open_item_sheet(qtbot, win)
    assert win.new_profile(("other", "Other"))
    qtbot.waitUntil(lambda: sheets.current_sheet(win) is None)


def test_the_sheet_follows_the_window_when_it_is_resized(qtbot, win):  # noqa: F811
    dialog = open_item_sheet(qtbot, win)
    win.resize(1500, 950)
    qtbot.waitUntil(lambda: dialog.host.width() == win.centralWidget().width())
    middle = dialog.geometry().center() - win.centralWidget().rect().center()
    assert abs(middle.x()) <= 2 and abs(middle.y()) <= 2


def test_with_motion_off_a_sheet_opens_and_closes_at_once(qtbot, win):  # noqa: F811
    dialog = open_item_sheet(qtbot, win)
    host = dialog.host
    assert host.alpha == 1.0 and not dialog._fade.isVisible()
    dialog.reject()
    assert not host.isVisible()


def test_a_sheet_slides_up_and_back_down_at_full_motion(qtbot, win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(motion, "override", "full")
    dialog = open_item_sheet(qtbot, win)
    host = dialog.host
    qtbot.waitUntil(lambda: host.alpha == 1.0, timeout=3000)
    assert dialog.graphicsEffect() is None and host.graphicsEffect() is None
    home = dialog.home.topLeft()
    dialog.reject()
    lowest = 0
    for _ in range(200):
        if shiboken6.isValid(dialog):
            lowest = max(lowest, dialog.y() - home.y())
        if not host.isVisible():
            break
        qtbot.wait(5)
    assert not host.isVisible()
    assert lowest > 0  # it slid down while it faded, like the open played backwards


def test_a_confirm_sheet_returns_the_answer_and_esc_says_no(qtbot, win):  # noqa: F811
    QTimer.singleShot(50, lambda: sheets.current_sheet(win).yes_button.click())
    assert sheets.confirm(win, "Sure?", "Really sure?")
    QTimer.singleShot(50, lambda: qtbot.keyClick(win.focusWidget(), Qt.Key.Key_Escape))
    assert not sheets.confirm(win, "Sure?", "Really sure?")


def test_the_quit_question_is_a_sheet(qtbot, win):  # noqa: F811
    QTimer.singleShot(50, lambda: sheets.current_sheet(win).yes_button.click())
    assert win._confirm_quit_during_sync()  # not a QMessageBox: it is in the window
    QTimer.singleShot(50, lambda: sheets.current_sheet(win).no_button.click())
    assert not win._confirm_quit_during_sync()


def test_deleting_a_profile_is_confirmed_in_a_sheet(qtbot, win):  # noqa: F811
    sheet = ConfirmDeleteDialog("me", win)

    def answer():
        qtbot.keyClicks(sheet.confirm, "me")
        qtbot.keyClick(sheet.confirm, Qt.Key.Key_Return)  # Enter in the field presses Delete

    QTimer.singleShot(80, answer)
    assert sheet.exec() == QDialog.DialogCode.Accepted
    assert not sheet.isWindow()
