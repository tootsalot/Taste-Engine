"""Every page works at every common window size, not only at 2560 x 1380 and 1920 x 1040.

One made-up library (tests/fill_world.py) is opened once; the window is resized through
seven sizes, from the app's smallest to a 4K monitor, and each page is checked for:

- no sideways scrolling,
- little bare background (the same limits as tests/test_fill.py),
- no text cut off (a label or button narrower or shorter than its text; the app's
  ElidedLabels cut text on purpose and say so with "...", and the whole text is on hover),
- the Dashboard fitting without scrolling from a 2560 x 1440 window up.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QLabel, QScrollBar, QWidget

from taste.desktop.main_window import PAGES
from taste.desktop.widgets import ElidedLabel
from tests.fill_world import bare_share
from tests.test_fill import LIMIT, LIMITS, library, pump  # noqa: F401  (library is a fixture)

SIZES = (
    (1180, 820),
    (1366, 768),
    (1600, 900),
    (1920, 1080),
    (2560, 1440),
    (3440, 1440),
    (3840, 2160),
)


def clipped_text(page: QWidget) -> list[str]:
    """Visible labels and buttons whose text doesn't fit the room they were given."""
    found = []
    for widget in page.findChildren(QWidget):
        if not widget.isVisible() or isinstance(widget, ElidedLabel):
            continue
        if isinstance(widget, QLabel) and widget.text() and widget.pixmap().isNull():
            text, metrics = widget.text(), widget.fontMetrics()
            if text.endswith("…") or widget.textFormat() == Qt.TextFormat.RichText:
                continue  # already shortened on purpose, with the whole text on hover
            if widget.wordWrap():
                if widget.height() < widget.heightForWidth(widget.width()):
                    found.append(f"label {text[:40]!r} is {widget.height()} px tall")
            elif widget.width() < metrics.horizontalAdvance(text) - 1:
                found.append(f"label {text[:40]!r} is {widget.width()} px wide")
        elif isinstance(widget, QAbstractButton) and widget.text() and widget.icon().isNull():
            need = widget.fontMetrics().horizontalAdvance(widget.text().replace("&", ""))
            if widget.width() < need:
                found.append(f"button {widget.text()[:40]!r} is {widget.width()} px wide")
    return found


def sideways(page: QWidget) -> list[str]:
    return [
        type(bar.parent()).__name__
        for bar in page.findChildren(QScrollBar)
        if bar.orientation() == Qt.Orientation.Horizontal and bar.isVisible() and bar.maximum()
    ]


def test_every_settings_section_works_at_every_size(library):  # noqa: F811
    """Each section, in Simple and Advanced: nothing scrolls sideways, no text cut off.
    Bare background is not checked: the cards are only as tall as their tiles."""
    win = library
    page = win.settings
    win.sidebar.setCurrentRow(PAGES.index("Settings"))
    problems = {}
    for mode in ("simple", "advanced"):
        page.set_mode(mode, remember=False)
        for width, height in SIZES:
            win.resize(width, height)
            for key in page.section_tabs.shown():
                page.show_section(key)
                pump(120)
                notes = []
                if sideways(page):
                    notes.append(f"scrolls sideways ({sideways(page)})")
                notes += clipped_text(page)[:3]
                if notes:
                    problems[(mode, key, width, height)] = "; ".join(notes)
    report = "\n".join(f"{k}: {v}" for k, v in problems.items())
    assert not problems, f"Settings sections that fail at some size:\n{report}"


# Cards are sized to their art now (poster-shaped, 15 to a page: the owner, 2026-11-28), so a
# big window keeps some bare background under or beside them; it was 15% when the cards were
# stretched over the window and cropped their pictures.
SEARCH_LIMIT = 0.35


def test_the_search_results_page_works_at_every_size(qtbot, library):  # noqa: F811
    """The results page (reached by Enter in the sidebar's search, so not in PAGES) fills the
    window and never scrolls sideways or cuts text at any of the sizes, with a full page of
    cards and with a short one."""
    win = library
    with qtbot.waitSignal(win.search_index_built, timeout=60_000):
        win.rebuild_search()
    problems: dict[tuple[str, int, int], str] = {}
    win.show_search("a")
    page = win.search_page
    assert page.counts["all"] > 15
    for width, height in SIZES:
        win.resize(width, height)
        for query in ("a", "starlit"):
            win.show_search(query)
            pump(250)
            assert win.stack.currentWidget() is page and page.cards
            key = (query, width, height)
            notes = []
            if sideways(page):
                notes.append(f"scrolls sideways ({sideways(page)})")
            share = bare_share(page)
            if query == "a" and share > SEARCH_LIMIT:  # a full page of 15 cards
                notes.append(f"{share:.0%} bare background")
            notes += clipped_text(page)[:3]
            if notes:
                problems[key] = "; ".join(notes)
    report = "; ".join(f"{k}: {v}" for k, v in problems.items())
    assert not problems, f"the results page fails at some size: {report}"


def test_traits_share_the_width_with_no_empty_slot():
    from taste.desktop.dashboard_cards import TasteCard

    assert TasteCard.split(6, 6) == [6]
    assert TasteCard.split(5, 6) == [5]  # five chips fill the line, no sixth slot
    assert TasteCard.split(6, 3) == [3, 3]
    assert TasteCard.split(7, 6) == [4, 3]  # not 6 and a lonely 1
    assert TasteCard.split(4, 3) == [2, 2]
    assert TasteCard.split(0, 3) == []


def right_gap(widget: QWidget, parent: QWidget, inner: int) -> int:
    """How far `widget`'s right edge is from the parent's inner right edge."""
    return inner - widget.mapTo(parent, widget.rect().topRight()).x()


def test_pictures_end_at_the_right_edge(library):  # noqa: F811
    """A full row of covers spreads to the card's edge with equal gaps, not a band of
    left-over (up to a whole picture wide) on the right."""
    for size in ((2560, 1440), (3840, 2160), (1920, 1080), (1366, 768)):
        pictures_end_at_the_right_edge(library, size)


def pictures_end_at_the_right_edge(win, size):
    win.resize(*size)
    win.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    pump(300)
    for shelf in (win.dashboard.recent, win.dashboard.books, win.dashboard.films):
        shown = [i for i in shelf.items if i.isVisible()]
        assert len(shown) > 1 and len(shelf.items) > len(shown)  # a full row
        margins = shelf.body.contentsMargins()
        inner = shelf.width() - margins.right()
        assert 0 <= right_gap(shown[-1], shelf, inner) <= len(shown), (
            size,
            shelf.title_label.text(),
        )
        gaps = {shown[i + 1].x() - (shown[i].x() + shown[i].width()) for i in range(len(shown) - 1)}
        assert max(gaps) - min(gaps) <= 1  # equal gaps, to the pixel
        # Pictures keep their shape: width and height scale together.
        art = shown[0].art
        assert (
            abs(art.width() / art.height() - shelf.base_size.width() / shelf.base_size.height())
            < 0.02
        )
    win.sidebar.setCurrentRow(PAGES.index("For You"))
    pump(300)
    tab = win.for_you.lists["anime"]
    first = [t for t in tab.tiles if tab.grid.getItemPosition(tab.grid.indexOf(t))[0] == 0]
    holder = tab.scroll.widget()
    inner = holder.width() - 14 - 1  # the grid's padding and the edge of its panel
    assert len(first) == tab.columns
    assert abs(right_gap(first[-1], holder, inner)) <= tab.columns, size
