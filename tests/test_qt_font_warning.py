"""Qt must not warn about fonts while the app runs. On Windows the console once printed
"QFont::setPointSize: Point size <= 0 (-1), must be greater than 0" at startup: the app's
font is sized in pixels (point size -1), and a stylesheet rule or a menu button that copies
and resizes it by points trips that message. Every page is visited, the menus popped, and a
tooltip and a sheet shown with a message handler watching, on the small made-up library in
tests/search_world.py. (Offscreen here; the same walk on the real Windows platform is
reports/dev-scripts/qt_warning_trace.py.)"""

import pytest
from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QPushButton,
    QToolButton,
    QToolTip,
    QWidget,
)

from taste.desktop.main_window import PAGES
from tests.test_search_ui import open_dialogs, type_in, win  # noqa: F401 (the window fixture)


@pytest.fixture
def qt_messages():
    seen: list[str] = []

    def handler(kind: QtMsgType, context, message: str) -> None:
        seen.append(message)

    before = qInstallMessageHandler(handler)
    yield seen
    qInstallMessageHandler(before)


def font_warnings(seen: list[str]) -> list[str]:
    return [m for m in seen if "QFont" in m or "setPointSize" in m or "Point size" in m]


def test_tool_buttons_are_given_point_sized_fonts_by_the_stylesheet():
    """The cause of the warning (found 2026-11-28 on the real windows platform, style
    windows11): hovering a QToolButton that a style sheet boxes (border, padding, radius) makes
    that style ask the button's font for its point size, and the app's pixel-sized font has
    none (-1). It only shows on Windows 11, so offscreen this checks what cures it: every font
    size a style sheet gives a QToolButton is in points, and a general rule covers the rest.
    10.5 pt is the body's 14 px at the 96 dpi Qt uses, so nothing changes size."""
    import re

    from PySide6.QtGui import QFont, QFontInfo

    from taste.desktop import theme

    rules = re.findall(
        r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", theme.STYLESHEET, flags=re.DOTALL)
    )
    sizes = {
        selector.strip(): re.findall(r"font-size:\s*([^;]+);?", body)
        for selector, body in rules
        if "QToolButton" in selector and "font-size" in body
    }
    assert sizes["QToolButton"] == ["10.5pt"]  # the general rule
    for selector, found in sizes.items():
        assert all(size.strip().endswith("pt") for size in found), (selector, found)
    # Points that equal the pixels they replace (the body is 14 px, the close button's × 22 px).
    for points, pixels in ((10.5, 14), (16.5, 22)):
        font = QFont(theme.BODY_FAMILY)
        font.setPointSizeF(points)
        assert QFontInfo(font).pixelSize() == pixels


def test_visiting_every_page_and_opening_menus_and_tips_prints_no_font_warning(
    qtbot,
    win,  # noqa: F811
    qt_messages,
):
    for name in PAGES:
        win.sidebar.setCurrentRow(PAGES.index(name))
        QApplication.processEvents()
        for button in win.findChildren(QAbstractButton):
            menu = button.menu() if isinstance(button, (QToolButton, QPushButton)) else None
            if menu is not None and button.isVisible():
                menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
                QApplication.processEvents()
                menu.close()
        for box in win.findChildren(QComboBox):
            if box.isVisible():
                box.showPopup()
                QApplication.processEvents()
                box.hidePopup()
        for widget in win.findChildren(QWidget):
            if widget.toolTip() and widget.isVisible():
                QToolTip.showText(widget.mapToGlobal(widget.rect().center()), widget.toolTip())
                QApplication.processEvents()
        QToolTip.hideText()
    switcher = win.profile_picker
    switcher.menu_.popup(switcher.mapToGlobal(switcher.rect().bottomLeft()))
    QApplication.processEvents()
    switcher.menu_.close()
    type_in(qtbot, win, "neon garden")
    win.search_box.results.choose(0)
    qtbot.waitUntil(lambda: bool(open_dialogs(win)))
    qtbot.waitUntil(lambda: open_dialogs(win)[-1].loaded, timeout=5000)
    assert font_warnings(qt_messages) == []
