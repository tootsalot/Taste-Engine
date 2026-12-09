"""The After Hours brand: colors, fonts, and the Qt stylesheet.

Dark-first by design. The app uses this palette whatever the Windows theme is.
"""

from __future__ import annotations

import functools
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QIcon,
    QImageReader,
    QPainter,
    QPalette,
    QPixmap,
)
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).resolve().parent / "assets"

# The November 2026 overhaul (mockups I approved): a deep navy page, and cards set apart
# from it by tone alone, with no borders and no shadows.
BG = "#0D1020"  # page ground, and the sidebar
PANEL = "#161A2E"  # the profile switcher's chip (the same tone as a card)
SURFACE = "#161A2E"  # cards
RAISED = "#1D2238"  # inputs, chips inside cards, hovered rows
LINE = "#262C47"  # thin separators only; cards have no border
EDGE = "#676D92"  # input edges: 3.4:1 against cards, so fields are findable
TEXT = "#EEF0FA"
MUTED = "#8A90AD"  # 5.5:1 on cards, 6.0:1 on the page, 5.0:1 on raised chips
LILAC = "#B39CFF"  # anime and primary actions
CORAL = "#FF8A6B"  # music
TEAL = "#4FD1C5"  # films and TV (lilac and coral stay anime and music only)
AMBER = "#F5C26B"  # books
# Each medium color a step lighter, for hover: every accent button lightens the same way.
LILAC_HOVER = "#C7B3FF"
LILAC_PRESSED = "#D4C5FF"  # the sync button's arrow half, hovered
CORAL_HOVER = "#FFA68E"
TEAL_HOVER = "#7CDDD4"
AMBER_HOVER = "#F8D493"
SOURCE_COLORS = {"mal": LILAC, "lastfm": CORAL, "tmdb": TEAL, "hardcover": AMBER}
ON_ACCENT = "#120F1F"  # text on any of the four medium colors (8:1 or more)
DANGER = "#FF8A8A"
GOOD = "#86E0A8"

HEADING_FAMILY = "Space Grotesk"
BODY_FAMILY = "Inter"
GAP = 18  # between cards on every page (2.4: was 12 to 14)
CARD_RADIUS = 20  # was 16 before the overhaul
CARD_PADDING = (22, 20)  # left and right, top and bottom (was 20 by 18)
CARD_TITLE_PX = 15  # one card title size everywhere, Settings too (was 16, and 18 in Settings)
PAGE_TITLE_PX = 30  # page titles in Space Grotesk (was 28)
# Every page's edges and the gap under its header, so titles line up page to page
# (the design pass, 2026-12-05: pages had 20 or 24 above the title and 12 to 18 under it).
PAGE_MARGINS = (28, 20, 28, 20)  # left, top, right, bottom
PAGE_SPACING = 12
INNER_RADIUS = 14  # anything rounded inside a card or on the page that isn't a card
# Big numbers: a hero number (a card's main figure) and a tile number.
NUMBER_PX = 36
NUMBER_SMALL_PX = 26
# A title for one item (a recommendation, the taste headline), and a smaller one.
ITEM_TITLE_PX = 22
ITEM_TITLE_SMALL_PX = 18
EMPTY_TITLE_PX = 24  # the heading of a page that has nothing to show yet
EMPTY_PADDING = (40, 36)  # and its card's padding, across and down
# Every dialog and sheet: the same padding and title size.
DIALOG_MARGINS = (28, 26, 28, 22)
DIALOG_TITLE_PX = 22


def load_fonts() -> None:
    for name in ("SpaceGrotesk.ttf", "Inter.ttf"):
        QFontDatabase.addApplicationFont(str(ASSETS / "fonts" / name))


def pixel_ratio() -> float:
    """The sharpest display scale any screen has (150% is 1.5), never under 2: pictures
    the app draws itself (dots, avatars, thumbnails) are made at this many pixels per
    logical pixel, so Qt only ever shrinks them. One made at the plain size and
    stretched to a scaled display is soft."""
    ratios = [screen.devicePixelRatio() for screen in QGuiApplication.screens()]
    return max([2.0, *ratios])


def source_dot(source: str, size: int = 10) -> QIcon:
    """A small dot in a source's color, for the sync menu and the Sources rows."""
    ratio = pixel_ratio()
    pixmap = QPixmap(round(size * 2 * ratio), round(size * 2 * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(SOURCE_COLORS[source]))
        painter.drawEllipse(size // 2, size // 2, size, size)
    finally:
        painter.end()
    return QIcon(pixmap)


def app_icon() -> QIcon:
    return QIcon(str(ASSETS / "logo.svg"))


@functools.cache
def _svg_text(name: str) -> str:
    return (ASSETS / "icons" / f"{name}.svg").read_text(encoding="utf-8")


def _svg_pixmap(name: str, color: str, size: int) -> QPixmap:
    """A line icon from assets/icons, drawn in `color` (the SVGs use currentColor)."""
    text = _svg_text(name)
    buffer = QBuffer()
    buffer.setData(QByteArray(text.replace("currentColor", color).encode("utf-8")))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"svg")
    reader.setScaledSize(QSize(size, size))
    return QPixmap.fromImage(reader.read())


ICON_SCALES = (1, 1.25, 1.5, 2, 3, 4)  # Windows display scales the icons are drawn for


def icon(name: str, color: str = MUTED, selected: str = LILAC, size: int = 18) -> QIcon:
    """`color` normally, `selected` on the current page's sidebar row (checked, focused
    or not), and the text color on hover. Drawn at each display scale's own pixel size,
    so Qt never stretches a 2x drawing (blurry at 300%) or shrinks one (thin lines at 100%)."""
    result = QIcon()
    for scale in ICON_SCALES:
        px = round(size * scale)
        result.addPixmap(_svg_pixmap(name, color, px), QIcon.Mode.Normal)
        result.addPixmap(_svg_pixmap(name, TEXT, px), QIcon.Mode.Active)
        lit = _svg_pixmap(name, selected, px)
        for mode in (QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Selected):
            result.addPixmap(lit, mode, QIcon.State.On)
        result.addPixmap(lit, QIcon.Mode.Selected)
    return result


def tmdb_logo(height: int) -> QPixmap:
    """TMDB's official logo (assets/tmdb.svg, from themoviedb.org/about/logos-attribution),
    drawn at `height` px and 2x for sharp edges."""
    reader = QImageReader(str(ASSETS / "tmdb.svg"))
    size = reader.size()
    width = round(size.width() * height / size.height()) if size.height() > 0 else height * 8
    reader.setScaledSize(QSize(width * 2, height * 2))
    pixmap = QPixmap.fromImage(reader.read())
    pixmap.setDevicePixelRatio(2)
    return pixmap


def number_font(size: int) -> QFont:
    """Big numbers use Inter: its figures are clearer than Space Grotesk's at this size."""
    font = QFont(BODY_FAMILY)
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.ExtraBold)
    return font


def title_font(size: int) -> QFont:
    """Card titles: bold Inter, which fits long names in a narrow column."""
    return number_font(size)


def card_title_font() -> QFont:
    """Every card's title: semibold Inter at CARD_TITLE_PX (widgets.card_title)."""
    font = QFont(BODY_FAMILY)
    font.setPixelSize(CARD_TITLE_PX)
    font.setWeight(QFont.Weight.DemiBold)
    return font


def heading_font(size: int, weight: QFont.Weight = QFont.Weight.Bold) -> QFont:
    font = QFont(HEADING_FAMILY)
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def apply(app: QApplication) -> None:
    """Fonts, palette, and stylesheet for the whole app."""
    load_fonts()
    app.setWindowIcon(app_icon())
    body = QFont(BODY_FAMILY)
    body.setPixelSize(14)
    app.setFont(body)

    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, BG),
        (QPalette.ColorRole.WindowText, TEXT),
        (QPalette.ColorRole.Base, RAISED),
        (QPalette.ColorRole.AlternateBase, SURFACE),
        (QPalette.ColorRole.Text, TEXT),
        (QPalette.ColorRole.Button, SURFACE),
        (QPalette.ColorRole.ButtonText, TEXT),
        (QPalette.ColorRole.Highlight, LILAC),
        (QPalette.ColorRole.HighlightedText, ON_ACCENT),
        (QPalette.ColorRole.ToolTipBase, SURFACE),
        (QPalette.ColorRole.ToolTipText, TEXT),
        (QPalette.ColorRole.PlaceholderText, MUTED),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)


CHEVRON_UP = (ASSETS / "chevron-up.svg").as_posix()
CHEVRON_DOWN = (ASSETS / "chevron-down.svg").as_posix()
CHEVRON_DOWN_DARK = (ASSETS / "chevron-down-dark.svg").as_posix()  # on lilac
CHECK_DARK = (ASSETS / "check-dark.svg").as_posix()  # on a lilac checkbox (2.4)
ON_ACCENT_LINE = "rgba(18, 15, 31, 0.35)"  # the split in a lilac split button
# Qt draws a rounded rectangle square when its radius is over half its height, which
# turned the For You switch into a box. These stay at or under half a switch's height.
SEGMENTED_RADIUS = 16  # a switch is 33 px tall
SEGMENT_RADIUS = 13  # each button in it 27 px
# A sidebar row. The height goes in the stylesheet, not setFixedHeight: a style sheet's
# min-height wins over the widget's own, and "min-height: 0" had let the rows shrink to
# 22 px, too short for their 12 px pill corners (Qt then draws them square).
NAV_ROW = 40
NAV_RADIUS = 12
BUTTON_RADIUS = 18  # a button is 36 to 38 px tall
# A compact button is 24 px tall when it has no border (a compact primary, "Make them"):
# 13 px drew it with square corners.
COMPACT_RADIUS = 12

STYLESHEET = f"""
QMainWindow, QDialog {{ background: {BG}; }}
QWidget {{ color: {TEXT}; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="error"] {{ color: {DANGER}; }}
QLabel[role="ok"] {{ color: {GOOD}; }}
QLabel[role="strong"] {{ font-weight: 700; }}
QFrame#SourceLine {{ background: {LINE}; }}
/* A tool button's font is point-sized (10.5 pt is the body's 14 px at the 96 dpi Qt uses). The
   Windows 11 style asks a hovered, style-sheet-boxed tool button for its point size; with the
   pixel-sized app font that is -1 and Qt printed "QFont::setPointSize: Point size <= 0". */
QToolButton {{ font-size: 10.5pt; }}
QToolButton#CardThumb {{ background: transparent; border: 2px solid transparent;
    border-radius: 8px; padding: 2px; }}
QToolButton#CardThumb:hover {{ border-color: {EDGE}; }}
QToolButton#CardThumb:checked, QToolButton#CardThumb:focus {{ border-color: {LILAC}; }}

#NavPanel {{ background: {BG}; border: none; }}
QPushButton#ProfileSwitcher {{ background: {PANEL}; border: 1px solid transparent;
    border-radius: 14px; padding: 0 28px 0 8px; text-align: left; color: {TEXT};
    font-size: 15px; font-weight: 600; }}
QPushButton#ProfileSwitcher:hover {{ background: {RAISED}; border-color: transparent; }}
QPushButton#ProfileSwitcher:focus {{ border-color: {LILAC}; }}
QPushButton#ProfileSwitcher:pressed {{ background: {RAISED}; }}
QMenu#ProfileMenu {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 14px;
    padding: 6px; }}
QMenu#ProfileMenu::item {{ padding: 8px 14px 8px 10px; border-radius: 8px; }}
QMenu#ProfileMenu::item:selected {{ background: {RAISED}; }}
QMenu#ProfileMenu::separator {{ margin: 4px 6px; }}
QToolButton#RowMenu {{ background: transparent; border: 1px solid {LINE}; border-radius: 17px;
    padding: 0; }}
QToolButton#RowMenu:hover {{ background: {RAISED}; }}
QToolButton#RowMenu:focus {{ border-color: {LILAC}; }}
QToolButton#RowMenu::menu-indicator {{ image: none; width: 0; }}
QLabel[role="toast"] {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE};
    border-radius: 14px; padding: 10px 16px; font-size: 13px; }}
QFrame#SearchResults {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 14px; }}
QScrollArea#SearchScroll, QWidget#SearchList {{ background: transparent; border: none; }}
QWidget[role="search-row"] {{ background: transparent; border-radius: 10px; }}
QWidget[role="search-row"][current="true"] {{ background: {RAISED}; }}
QLabel[role="search-heading"] {{ color: {MUTED}; font-size: 11px; font-weight: 700;
    letter-spacing: 1.5px; padding: 8px 0 2px 8px; }}
QLabel[role="search-note"] {{ color: {MUTED}; padding: 10px 8px; }}
QLabel[role="search-more"] {{ color: {LILAC}; font-weight: 600; }}
QToolButton#SheetClose {{ background: transparent; color: {MUTED}; border: 1px solid transparent;
    border-radius: 16px; font-size: 16.5pt; padding: 0 0 3px 0; }}  /* 22 px, in points */
QToolButton#SheetClose:hover {{ background: {RAISED}; color: {TEXT}; }}
QToolButton#SheetClose:focus {{ border-color: {LILAC}; color: {TEXT}; }}
QWidget#SearchPageList {{ background: transparent; }}
QWidget[role="result-card"] {{ background: {SURFACE}; border: 2px solid transparent;
    border-radius: {INNER_RADIUS}px; }}
QWidget[role="result-card"]:hover {{ background: {RAISED}; }}
QWidget[role="result-card"]:focus {{ border-color: {LILAC}; }}
QLabel[role="result-tag"] {{ color: {MUTED}; font-size: 11px; font-weight: 700;
    letter-spacing: 1.2px; }}
QLabel[role="result-tag"][accent="anime"] {{ color: {LILAC}; }}
QLabel[role="result-tag"][accent="music"] {{ color: {CORAL}; }}
QLabel[role="result-tag"][accent="books"] {{ color: {AMBER}; }}
QLabel[role="result-tag"][accent="screen"] {{ color: {TEAL}; }}
QScrollArea#DetailsScroll, QWidget#DetailsList {{ background: transparent; border: none; }}
QWidget[role="detail-row"] {{ background: {SURFACE}; border: 2px solid transparent;
    border-radius: 14px; }}
QWidget[role="detail-row"]:hover {{ background: {RAISED}; }}
QWidget[role="detail-row"]:focus {{ border-color: {LILAC}; }}
QFrame[role="card"] QWidget[role="detail-row"] {{ background: {RAISED}; }}
QFrame[role="card"] QWidget[role="detail-row"]:hover {{ background: {LINE}; }}
QLabel[role="detail-value"] {{ color: {TEXT}; font-weight: 700; }}
QLabel[role="detail-value"][accent="anime"] {{ color: {LILAC}; }}
QLabel[role="detail-value"][accent="music"] {{ color: {CORAL}; }}
QLabel[role="detail-value"][accent="books"] {{ color: {AMBER}; }}
QLabel[role="detail-value"][accent="screen"] {{ color: {TEAL}; }}
QPushButton[role="page"] {{ background: transparent; border: 1px solid transparent;
    border-radius: {COMPACT_RADIUS}px; padding: 3px 4px; min-width: 24px; min-height: 18px;
    color: {MUTED}; font-weight: 600; }}
QPushButton[role="page"]:hover {{ color: {TEXT}; border-color: {LINE}; }}
QPushButton[role="page"]:focus {{ color: {TEXT}; border-color: {TEXT}; background: transparent; }}
QPushButton[role="page"]:disabled {{ color: {MUTED}; border-color: transparent;
    background: transparent; }}
QPushButton[role="page"][current="true"] {{ background: {LILAC}; color: {ON_ACCENT};
    font-weight: 700; border-color: transparent; }}
QPushButton[role="page"][current="true"][accent="music"] {{ background: {CORAL}; }}
QPushButton[role="page"][current="true"][accent="books"] {{ background: {AMBER}; }}
QPushButton[role="page"][current="true"][accent="screen"] {{ background: {TEAL}; }}
QPushButton[role="nav"] {{ background: transparent; border: 1px solid transparent;
                           border-radius: {NAV_RADIUS}px; padding: 0 0 0 10px; text-align: left;
                           color: {MUTED}; min-height: {NAV_ROW - 2}px;
                           max-height: {NAV_ROW - 2}px; }}
QLabel[role="nav-heading"] {{ color: {MUTED}; font-size: 11px; font-weight: 700;
                              letter-spacing: 1.5px; padding: 0 0 4px 11px; }}
QFrame[role="nav-line"] {{ background: {LINE}; margin: 6px 10px; }}
QPushButton[role="nav"]:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton[role="nav"]:checked {{ background: {LILAC}; color: {ON_ACCENT}; font-weight: 700; }}
QPushButton[role="nav"][accent="anime"]:checked {{ background: {LILAC}; }}
QPushButton[role="nav"][accent="music"]:checked {{ background: {CORAL}; }}
QPushButton[role="nav"][accent="books"]:checked {{ background: {AMBER}; }}
QPushButton[role="nav"][accent="screen"]:checked {{ background: {TEAL}; }}
QPushButton[role="nav"]:focus {{ border-color: {LILAC}; }}
QPushButton[role="nav"]:checked:focus {{ border-color: {TEXT}; }}
QFrame[role="segmented"] {{ background: {SURFACE}; border: none;
                             border-radius: {SEGMENTED_RADIUS}px; }}
QFrame[role="card"] QFrame[role="segmented"] {{ background: {RAISED}; }}
QPushButton[role="segment"] {{ background: transparent; border: 1px solid transparent;
                               border-radius: {SEGMENT_RADIUS}px; padding: 4px 14px;
                               color: {MUTED}; font-weight: 600; min-height: 0; }}
QPushButton[role="segment"]:hover {{ color: {TEXT}; }}
QPushButton[role="segment"]:checked {{ background: transparent; color: {TEXT};
                                       font-weight: 700; }}
QPushButton[role="segment"][lit="true"] {{ background: transparent; color: {ON_ACCENT};
                                           font-weight: 700; }}
QPushButton[role="segment"]:focus {{ border-color: {TEXT}; }}

QFrame[role="card"] {{ background: {SURFACE}; border-radius: {CARD_RADIUS}px; }}
QLabel[role="card-title"] {{ color: {TEXT}; }}
QFrame[role="card"][raised="true"] {{ background: {RAISED}; border-radius: 14px; }}
QFrame[role="setting-tile"] {{ background: transparent; border: 1px solid {LINE};
                               border-radius: 14px; }}
QFrame[role="tile"] {{ background: transparent; border: 2px solid transparent;
                       border-radius: 14px; }}
QFrame[role="tile"]:hover {{ background: {RAISED}; }}
QFrame[role="tile"]:focus {{ border-color: {EDGE}; }}
QFrame[role="tile"][selected="true"] {{ background: {RAISED}; border-color: {LILAC}; }}
QFrame[role="tile"][selected="true"][accent="music"] {{ border-color: {CORAL}; }}
QFrame[role="tile"][selected="true"][accent="tv"],
QFrame[role="tile"][selected="true"][accent="film"] {{ border-color: {TEAL}; }}
QFrame[role="tile"][selected="true"][accent="book"] {{ border-color: {AMBER}; }}
QLabel[role="tile-score"] {{ color: {LILAC}; font-weight: 800; font-size: 14px; }}
QLabel[role="tile-score"][accent="music"] {{ color: {CORAL}; }}
QLabel[role="tile-score"][accent="tv"],
QLabel[role="tile-score"][accent="film"] {{ color: {TEAL}; }}
QLabel[role="tile-score"][accent="book"] {{ color: {AMBER}; }}
QFrame[role="step"] {{ background: {RAISED}; border-radius: 14px; }}
QFrame[role="trait"] {{ background: {RAISED}; border-radius: 14px; }}
QFrame[role="banner"] {{ background: {RAISED}; border: none; border-radius: {INNER_RADIUS}px; }}
/* One badge style everywhere (on covers and on For You cards), colored by medium. */
QLabel[role="badge"] {{ background: {ON_ACCENT}; color: {LILAC}; border-radius: 8px;
                        padding: 1px 7px; font-size: 11px; font-weight: 700; }}
QLabel[role="badge"][accent="books"] {{ color: {AMBER}; }}
QLabel[role="badge"][accent="screen"] {{ color: {TEAL}; }}
QLabel[role="badge"][accent="anime"] {{ color: {LILAC}; }}
QLabel[role="badge"][accent="music"] {{ color: {CORAL}; }}
QLabel[role="reason"] {{ color: {TEXT}; font-size: 13px; }}
QLabel[role="chip"] {{ background: {RAISED}; color: {TEXT}; border-radius: 8px;
                       padding: 5px 10px; font-size: 12px; }}
QLabel[role="section"] {{ color: {MUTED}; font-size: 12px; font-weight: 700;
                          letter-spacing: 1px; }}
QPushButton[role="link"] {{ background: transparent; border: none; color: {LILAC};
                            padding: 4px 0; font-weight: 700; }}
QPushButton[role="link"]:hover {{ color: {LILAC_HOVER}; text-decoration: underline; }}
QPushButton[role="link"]:focus {{ color: {LILAC_HOVER}; text-decoration: underline; }}
QPushButton[role="link"]:disabled {{ color: {MUTED}; }}

QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: {BUTTON_RADIUS}px;
               padding: 8px 16px; min-height: 20px; }}
QPushButton:hover {{ border-color: {LILAC}; }}
QPushButton:focus {{ border-color: {LILAC}; background: {LINE}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {RAISED}; }}
QPushButton[role="deck-arrow"] {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE};
                                  border-radius: 24px; min-width: 48px; max-width: 48px;
                                  min-height: 48px; max-height: 48px; padding: 0;
                                  font-size: 24px; }}
QPushButton[role="deck-arrow"]:hover {{ border-color: {LILAC}; }}
QPushButton[role="deck-arrow"]:focus {{ border: 2px solid {TEXT}; }}
QPushButton[role="deck-arrow"]:disabled {{ background: transparent; color: {LINE}; }}
/* Rev's earlier and later buttons: the deck's round arrows, at the header's size. */
QPushButton[role="period-arrow"] {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE};
                                    border-radius: 16px; min-width: 32px; max-width: 32px;
                                    min-height: 32px; max-height: 32px; padding: 0 0 2px 0;
                                    font-size: 20px; }}
QPushButton[role="period-arrow"]:hover {{ border-color: {LILAC}; }}
QPushButton[role="period-arrow"]:focus {{ border: 2px solid {TEXT}; }}
QPushButton[role="period-arrow"]:disabled {{ background: transparent; color: {LINE}; }}
QPushButton[role="primary"] {{ background: {LILAC}; color: {ON_ACCENT}; border: none;
                               font-weight: 700; }}
QPushButton[role="primary"]:hover {{ background: {LILAC_HOVER}; }}
QPushButton[role="primary"]:focus {{ border: 2px solid {TEXT}; padding: 6px 14px; }}
QPushButton[role="primary"]:disabled {{ background: {RAISED}; color: {MUTED}; }}
QPushButton[role="primary"][accent="music"] {{ background: {CORAL}; }}
QPushButton[role="primary"][accent="screen"] {{ background: {TEAL}; }}
QPushButton[role="primary"][accent="books"] {{ background: {AMBER}; }}
QPushButton[role="primary"][accent="music"]:hover {{ background: {CORAL_HOVER}; }}
QPushButton[role="primary"][accent="screen"]:hover {{ background: {TEAL_HOVER}; }}
QPushButton[role="primary"][accent="books"]:hover {{ background: {AMBER_HOVER}; }}
QPushButton[compact="true"] {{ padding: 3px 12px; min-height: 18px;
                                border-radius: {COMPACT_RADIUS}px; }}
QPushButton[role="primary"][compact="true"]:focus {{ padding: 1px 10px; }}
QPushButton[role="danger"] {{ background: transparent; color: {DANGER}; border-color: {DANGER}; }}
QToolButton#SyncButton {{ background: {LILAC}; color: {ON_ACCENT}; border: none;
    border-radius: 18px; padding: 8px 44px 8px 16px; min-height: 20px; font-weight: 700; }}
QToolButton#SyncButton:hover {{ background: {LILAC_HOVER}; }}
QToolButton#SyncButton:focus {{ border: 2px solid {TEXT}; padding: 6px 42px 6px 14px; }}
QToolButton#SyncButton:disabled {{ background: {RAISED}; color: {MUTED}; }}
QToolButton#SyncButton::menu-button {{ border: none; border-left: 1px solid {ON_ACCENT_LINE};
    width: 32px; border-top-right-radius: 18px; border-bottom-right-radius: 18px; }}
QToolButton#SyncButton::menu-button:hover {{ background: {LILAC_PRESSED}; }}
QToolButton#SyncButton::menu-arrow {{ image: url("{CHEVRON_DOWN_DARK}");
    width: 10px; height: 10px; }}
QToolButton#SyncButton::menu-arrow:disabled {{ image: url("{CHEVRON_DOWN}"); }}
QToolButton#ExportButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 18px;
                            padding: 8px 32px 8px 16px; min-height: 20px; }}
QToolButton#ExportButton:hover {{ border-color: {LILAC}; }}
QToolButton#ExportButton:focus, QToolButton#ExportButton:open {{
    border-color: {LILAC}; background: {LINE}; }}
QToolButton#ExportButton::menu-indicator {{ image: url("{CHEVRON_DOWN}"); width: 10px; height: 10px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 14px; }}
QMenu {{ background: {SURFACE}; border: 1px solid {LINE}; padding: 6px; }}
QMenu::item {{ padding: 7px 18px 7px 14px; border-radius: 8px; }}
QMenu::item:selected {{ background: {RAISED}; color: {TEXT}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 12px; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {{
    background: {RAISED}; border: 1px solid {EDGE}; border-radius: 10px; padding: 6px 8px;
    selection-background-color: {LILAC}; selection-color: {ON_ACCENT}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus {{ border-color: {LILAC}; }}
QSpinBox, QDoubleSpinBox {{ padding-left: 10px; padding-right: 30px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: padding; subcontrol-position: top right; width: 26px;
    border: none; background: transparent; border-top-right-radius: 9px; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: padding; subcontrol-position: bottom right; width: 26px;
    border: none; background: transparent; border-bottom-right-radius: 9px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{ background: {LINE}; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{CHEVRON_UP}");
                                                width: 9px; height: 9px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{CHEVRON_DOWN}");
                                                    width: 9px; height: 9px; }}
QSlider::groove:horizontal {{ height: 6px; background: {RAISED}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ height: 6px; background: {LINE}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
                              background: {LILAC}; }}
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ background: {TEXT}; }}
QToolButton#TuneMenu {{ background: {RAISED}; border: 1px solid {EDGE}; border-radius: 10px;
                        padding: 6px 30px 6px 10px; text-align: left; }}
QToolButton#TuneMenu:hover, QToolButton#TuneMenu:focus {{ border-color: {LILAC}; }}
QPushButton[role="chip"] {{ background: {RAISED}; border: 1px solid {EDGE}; border-radius: 14px;
                           padding: 5px 14px; font-size: 12px; font-weight: 700; }}
QPushButton[role="chip"]:hover, QPushButton[role="chip"]:focus {{ border-color: {LILAC}; }}
QToolButton#TuneMenu::menu-indicator {{ image: url("{CHEVRON_DOWN}"); width: 10px; height: 10px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 10px; }}
QComboBox {{ padding-left: 10px; padding-right: 30px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
                        width: 30px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{CHEVRON_DOWN}"); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid {LINE};
                               selection-background-color: {RAISED}; selection-color: {TEXT}; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px;
                        border: 1px solid {EDGE}; background: {RAISED}; }}
QCheckBox::indicator:checked {{ background: {LILAC}; border-color: {LILAC};
    image: url("{CHECK_DARK}"); }}
QCheckBox:focus {{ color: {LILAC}; }}
QCheckBox::indicator:focus {{ border: 2px solid {TEXT}; }}

QFrame[role="strip"] {{ background: transparent; border: none; }}
QFrame#StatusDot {{ background: {MUTED}; border-radius: 4px; }}
QFrame#StatusDot[state="running"] {{ background: {LILAC}; }}
QFrame#StatusDot[state="ok"] {{ background: {GOOD}; }}
QFrame#StatusDot[state="error"] {{ background: {DANGER}; }}
QLabel[role="caption"] {{ color: {MUTED}; font-size: 12px; }}
QLabel[role="airing-time"] {{ color: {LILAC}; font-size: 12px; font-weight: 700; }}

QProgressBar {{ background: {RAISED}; border: none; border-radius: 4px; height: 8px;
                text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {LILAC}; border-radius: 4px; }}  /* coral means music only */

QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 10px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; border: 1px solid {LINE};
    border-radius: 17px; padding: 7px 16px; margin: 0 8px 10px 0; font-weight: 600; }}
QTabBar::tab:hover {{ background: {RAISED}; color: {TEXT}; }}
QTabBar::tab:selected {{ background: {TEXT}; color: {ON_ACCENT}; border-color: {TEXT}; }}
QTabBar::tab:focus {{ border-color: {LILAC}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px 4px 0; border: none; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 3px; min-height: 32px;
                               margin: 0 2px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{ background: {EDGE}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0 4px 2px 4px;
                         border: none; }}
QScrollBar::handle:horizontal {{ background: {LINE}; border-radius: 3px; min-width: 32px;
                                 margin: 2px 0; }}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {{ background: {EDGE}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none;
                                              background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QAbstractScrollArea::corner {{ background: transparent; }}

QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {LINE}; }}
QMessageBox {{ background: {BG}; }}
"""
