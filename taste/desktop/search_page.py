"""The search results page: every match for what was typed in the sidebar's search field.

It is a page inside the main window (reached only by pressing Enter in that field, so it is
not in the sidebar's list), with the field at its top (filled with the query, editable, live),
tabs for All, Anime, Films, TV, Books, Artists and Tracks with a count on each, and the
results as cards, 15 to a page with Previous, page numbers and Next. A card is the details
sheet's look: art, name, a line under it, and my score or plays. Clicking one (or Enter on
it) opens its details sheet over this page, and the page keeps its query, tab and page
while that is open. Back (the button, Alt+Left, or the mouse's back button) returns to the
page the search was started from.

It searches the same in-memory index as the sidebar's drop-down (taste/search.py), so it
never reads the database, and it searches again when that index is rebuilt (after a sync).
The cards are sized to their art (portrait posters for anime, films, TV and books, squares
for music), never a crop of the cell: on a wide window that means more columns, not wider
cards (see `plan`), tall ones (art above the words) when a page of 15 fits the height, else
wide ones (art beside them). Nothing scrolls sideways.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import ceil

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QBoxLayout,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste import search
from taste.desktop import motion, theme
from taste.desktop.art import ArtTile
from taste.desktop.context import AppContext
from taste.desktop.details_dialog import PAGE_SIZE, Pager
from taste.desktop.widgets import (
    ACCENTS,
    ElidedLabel,
    ScrollArea,
    Segmented,
    label,
    page_title,
    plain_tip,
)
from taste.search import BOOK_STATUS, LABELS, MEDIA, UNTITLED, Group, Hit, Index

FETCH = 600  # the best matches kept per medium (40 pages of it)
DELAY_MS = 40  # typing pauses this long before the page searches again
GAP = 14
PAD = 12
TEXT_HEIGHT = 100  # the words under the picture of a tall card
TALL_SPACING = 8  # between a tall card's picture and its words
TALL_MIN = 170  # the narrowest a tall card gets (its picture is the width less PAD)
TALL_FILL = 0.6  # tall cards must fill this much of the height, else wide ones
COLUMNS = (1, 2, 3, 4, 5, 8, 15)  # the column counts that leave at most one slot empty
MAX_COLS = max(COLUMNS)
ASPECT = 0.7  # a poster's width over its height; music's pictures are square
WIDE_ART_MIN = 100  # a wide card's picture height, at least and at most
WIDE_ART_MAX = 360
WIDE_TEXT = 170  # the room a wide card keeps for its words
TABS = (("all", "All"), *((medium, LABELS[medium]) for medium in MEDIA))
# What each medium is called on a card, and the accent that colors its number.
TAG = {
    "anime": "Anime",
    "film": "Film",
    "tv": "TV",
    "book": "Book",
    "artist": "Artist",
    "track": "Track",
}
ACCENT = {
    "anime": "anime",
    "film": "screen",
    "tv": "screen",
    "book": "books",
    "artist": "music",
    "track": "music",
}
TAB_ACCENT = {"all": "anime", **ACCENT}
POSTER = QSize(70, 100)  # until the first layout


def split_line(hit: Hit) -> tuple[str, str]:
    """A result's line as (the words under the name, the number on the right): "You 9" or
    "310 plays" is the number, what else the line says stays under the name."""
    parts = [p for p in hit.line.split(" · ") if p]
    if hit.medium == "artist":
        return "", hit.line
    if hit.medium == "track":
        return " · ".join(parts[:-1]), parts[-1] if parts else ""
    mine = next((p for p in parts if p.startswith("You ")), None)
    if mine is None:
        statuses = (
            set(BOOK_STATUS.values()) if hit.medium == "book" else set(search.ANIME_STATUS.values())
        )
        mine = next((p for p in parts if p in statuses), None)
    rest = [p for p in parts if p != mine]
    return " · ".join(rest), mine or ""


@dataclass(frozen=True)
class Plan:
    """How a page of cards is laid out: columns across, each cell's size, and whether a
    card has its picture above the words (tall) or beside them (wide)."""

    cols: int
    cell_w: int
    cell_h: int
    vertical: bool


def tall_height(cell_w: int) -> int:
    """A tall card's height: a poster-shaped picture as wide as the card, then the words."""
    return round((cell_w - 2 * PAD) / ASPECT) + TEXT_HEIGHT + 2 * PAD + TALL_SPACING


def plan(width: int, height: int) -> Plan:
    """Cards sized to their art, in as few columns as keep a page of 15 inside `height`.
    Only column counts that leave at most one empty slot are used (15 cards in 6 columns
    would leave three). Tall cards (a portrait picture over the words) when they fill the
    height well, which on a big window means many columns, not wide cards; else wide cards
    (picture beside the words) in the most columns whose picture is still worth looking at;
    on a small window that fits none, the cards a scroll will hold."""

    def cell(cols: int) -> int:
        return (width - GAP * (cols - 1)) // cols

    for cols in COLUMNS:
        w = cell(cols)
        if w < TALL_MIN:
            break
        rows = ceil(PAGE_SIZE / cols)
        used = rows * tall_height(w) + GAP * (rows - 1)
        if used <= height:
            if used >= height * TALL_FILL:
                return Plan(cols, w, tall_height(w), True)
            break  # more columns only make them smaller
    for cols in reversed(COLUMNS):
        w = cell(cols)
        rows = ceil(PAGE_SIZE / cols)
        cell_h = (height - GAP * (rows - 1)) // rows
        art_h = min(cell_h - 2 * PAD, WIDE_ART_MAX)
        if art_h >= WIDE_ART_MIN and w >= round(art_h * ASPECT) + WIDE_TEXT + 2 * PAD + 14:
            return Plan(cols, w, art_h + 2 * PAD, False)
    cols = 3 if width >= 760 else 2 if width >= 520 else 1
    return Plan(cols, cell(cols), WIDE_ART_MIN + 2 * PAD, False)


class ResultCard(QWidget):
    """One result: art, a small tag for its medium, the name, a line, and the number.
    Wide (art on the left) or tall (art on top), whichever the cell it is in suits."""

    clicked = Signal(object)  # the Hit

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.hit: Hit | None = None
        self.vertical = False
        self.setProperty("role", "result-card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(PAD, PAD, PAD, PAD)
        self.box.setSpacing(14)
        self.art = ArtTile(ctx.art, POSTER, radius=10)
        self.box.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
        self.words = QVBoxLayout()
        self.words.setSpacing(3)
        self.box.addLayout(self.words, 1)
        self.tag = label("", role="result-tag")
        font = self.tag.font()
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        self.tag.setFont(font)
        self.title = ElidedLabel("", min_width=40, lines=2)
        title_font = self.title.font()
        title_font.setWeight(QFont.Weight.DemiBold)
        self.title.setFont(title_font)
        self.line = ElidedLabel("", role="muted", min_width=40)
        self.value = label("", role="detail-value")
        self.words.addWidget(self.tag)
        self.words.addWidget(self.title)
        self.words.addWidget(self.line)
        self.words.addStretch(1)
        self.words.addWidget(self.value)

    def bind(self, hit: Hit) -> None:
        self.hit = hit
        title = hit.title.strip() or UNTITLED
        line, value = split_line(hit)
        accent = ACCENT.get(hit.medium, "anime")
        self.tag.setText(TAG.get(hit.medium, ""))
        self.tag.setProperty("accent", accent)
        self.value.setProperty("accent", accent)
        for widget in (self.tag, self.value):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.title.setText(title)
        self.line.setText(line)
        self.line.setVisible(bool(line))
        self.value.setText(value)
        self.value.setVisible(bool(value))
        self.art.accent = QColor(ACCENTS.get(accent, theme.LILAC))
        self.art.set_art(hit.art, title)
        self.setToolTip(plain_tip("\n".join(t for t in (title, hit.line) if t)))
        self.setAccessibleName(f"{title}. {TAG.get(hit.medium, '')}. {hit.line}".strip())

    def set_cell(self, width: int, height: int, vertical: bool) -> None:
        """Take the size of the grid cell this card fills. The picture is poster-shaped
        (square for music), never cropped to the cell: anime, films, TV and books keep the
        shape their posters and covers have."""
        self.vertical = vertical
        self.setFixedHeight(height)
        inner_w, inner_h = width - 2 * PAD, height - 2 * PAD
        square = self.hit is not None and self.hit.medium in ("artist", "track")
        if vertical:
            self.box.setDirection(QBoxLayout.Direction.TopToBottom)
            self.box.setSpacing(TALL_SPACING)
            art_h = inner_w if square else round(inner_w / ASPECT)
            art = QSize(max(inner_w, 40), max(min(art_h, inner_h - TEXT_HEIGHT), 50))
        else:
            self.box.setDirection(QBoxLayout.Direction.LeftToRight)
            self.box.setSpacing(14)
            art_h = max(inner_h, 40)
            art_w = art_h if square else round(art_h * ASPECT)
            art = QSize(max(min(art_w, round(inner_w * 0.42)), 36), art_h)
        self.art.set_size(art)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if self.hit is not None:
                self.clicked.emit(self.hit)
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()  # so the release comes here, not to the window behind

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if (
            self.hit is not None
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit(self.hit)


class SearchPage(QWidget):
    picked = Signal(object)  # a Hit: open its sheet
    back_requested = Signal()

    def __init__(self, ctx: AppContext, source: Callable[[], tuple[Index | None, bool]]) -> None:
        """`source` says where the search index is now: (the index or None, whether adult
        anime may be listed)."""
        super().__init__()
        self.ctx = ctx
        self._source = source
        self.query = ""
        self.tab = "all"
        self.page = 0
        self.groups: list[Group] = []
        self.counts: dict[str, int] = {key: 0 for key, _ in TABS}
        self.hits: list[Hit] = []  # the shown tab's results, all pages
        self.cards: list[ResultCard] = []  # the cards on screen: this page's
        self.searches = 0
        self._message = ""
        self._pool: list[ResultCard] = []
        self._geometry: tuple | None = None
        self._compact: bool | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*theme.PAGE_MARGINS)
        outer.setSpacing(theme.PAGE_SPACING)
        top = QHBoxLayout()
        top.setSpacing(16)
        self.back_button = QPushButton("←  Back")
        self.back_button.setProperty("compact", True)
        self.back_button.setAccessibleName("Back to the page you came from")
        self.back_button.setToolTip("Back (Alt+Left)")
        self.back_button.clicked.connect(self.back_requested)
        top.addWidget(self.back_button)
        top.addWidget(page_title("Search"))
        top.addStretch(1)
        outer.addLayout(top)

        self.field = QLineEdit()
        self.field.setPlaceholderText("Search your library")
        self.field.setAccessibleName("Search your library")
        self.field.setClearButtonEnabled(True)
        self.field.addAction(
            QIcon(theme.icon("search", color=theme.MUTED, size=16)),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.field.setMinimumHeight(40)
        self.field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.field)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(DELAY_MS)
        self.timer.timeout.connect(self._search_now)
        self.field.textChanged.connect(self._typed)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.tabs = Segmented(
            [(key, name) for key, name in TABS],
            accent="anime",
            accents={key: TAB_ACCENT[key] for key, _ in TABS},
        )
        self.tabs.set_value("all")
        self.tabs.changed.connect(self.show_tab)
        row.addWidget(self.tabs)
        row.addStretch(1)
        self.showing = label("", role="caption")
        row.addWidget(self.showing)
        outer.addLayout(row)

        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("SearchPageList")
        stack = QVBoxLayout(holder)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        self.grid_box = QWidget()
        self.grid = QGridLayout(self.grid_box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(GAP)
        stack.addWidget(self.grid_box)
        self.note = label("", role="muted", wrap=True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stack.addWidget(self.note)
        stack.addStretch(1)
        self.scroll.setWidget(holder)
        self.note.setVisible(False)
        self.scroll.viewport_size.connect(self._on_viewport)
        outer.addWidget(self.scroll, 1)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.pager = Pager("anime")
        self.pager.changed.connect(self.go_to)
        self.pager.setVisible(False)
        bar.addWidget(self.pager)
        outer.addLayout(bar)

    # -- the query ----------------------------------------------------------------------

    def set_query(self, text: str, focus: bool = True) -> None:
        """A search started from the sidebar: this query, from the first page of All."""
        self.timer.stop()
        self.field.blockSignals(True)
        self.field.setText(text)
        self.field.blockSignals(False)
        self.tab = "all"
        self.tabs.set_value("all")
        self.page = 0
        self._search_now()
        if focus:
            self.field.setFocus(Qt.FocusReason.OtherFocusReason)
            self.field.setCursorPosition(len(text))

    def reset(self) -> None:
        """Forget the query (another profile's library is not this one's)."""
        self.timer.stop()
        self.field.blockSignals(True)
        self.field.clear()
        self.field.blockSignals(False)
        self.query = ""
        self.tab = "all"
        self.page = 0
        self.run()

    def _typed(self, _text: str) -> None:
        self.timer.start()

    def _search_now(self) -> None:
        self.timer.stop()
        self.query = self.field.text().strip()
        self.page = 0
        self.run()

    def refresh(self) -> None:
        """The index changed (a sync, a setting, a profile): answer again, keeping the tab
        and, as far as it still exists, the page."""
        page = self.page
        self.run()
        if page and page < self._pages():
            self._show_page(page)

    def run(self) -> None:
        """Search the index for the current query and show the first page of the tab."""
        self.searches += 1
        index, include_nsfw = self._source()
        self.groups = []
        self._message = ""
        if not self.query:
            self._message = "Type something to search your library."
        elif index is None:
            self._message = "Still reading your library. This fills in a moment."
        else:
            self.groups = index.search(self.query, include_nsfw=include_nsfw, limit=FETCH)
            if not self.groups:
                self._message = f"Nothing found for “{self.query}”"
        self.counts = {"all": 0, **dict.fromkeys(MEDIA, 0)}
        for group in self.groups:
            self.counts[group.medium] = group.total
            self.counts["all"] += group.total
        self._update_tabs()
        self._show_tab(self.tab)

    # -- tabs and pages -----------------------------------------------------------------

    def _tab_hits(self, tab: str) -> list[Hit]:
        if tab == "all":
            return [hit for group in self.groups for hit in group.hits]
        group = next((g for g in self.groups if g.medium == tab), None)
        return list(group.hits) if group is not None else []

    def show_tab(self, tab: str) -> None:
        if tab in self.counts:
            self.tab = tab
            self.page = 0
            self._show_tab(tab)

    def _show_tab(self, tab: str) -> None:
        self.tabs.set_value(tab)
        self.hits = self._tab_hits(tab)
        accent = TAB_ACCENT.get(tab, "anime")
        self.pager.set_accent(accent)
        self._show_page(min(self.page, self._pages() - 1))

    def _pages(self) -> int:
        return max(1, ceil(len(self.hits) / PAGE_SIZE))

    def go_to(self, page: int) -> None:
        if 0 <= page < self._pages() and page != self.page:
            self._show_page(page, fade=True)

    def _update_tabs(self) -> None:
        compact = self.width() < 860
        self._compact = compact
        for key, name in TABS:
            count = self.counts.get(key, 0)
            text = name if compact or not self.query else f"{name} · {count:,}"
            self.tabs.set_text(key, text)
            self.tabs.buttons[key].setToolTip(f"{name}: {count:,}")
            self.tabs.buttons[key].setAccessibleName(f"{name}, {count:,} results")

    def _show_page(self, page: int, fade: bool = False) -> None:
        self.page = min(max(page, 0), self._pages() - 1)
        start = self.page * PAGE_SIZE
        chunk = self.hits[start : start + PAGE_SIZE]
        self.cards = []
        for at, hit in enumerate(chunk):
            card = self._card(at)
            card.bind(hit)
            card.setVisible(True)
            self.cards.append(card)
        for card in self._pool[len(chunk) :]:
            card.setVisible(False)
        message = self._message if not self.hits else ""
        if self.hits == [] and not message and self.query:
            name = dict(TABS).get(self.tab, "")
            message = f"No {name.lower()} match “{self.query}”"
        self.note.setText(message)
        self.note.setVisible(bool(message))
        self.grid_box.setVisible(bool(chunk))
        self.pager.setVisible(self._pages() > 1)
        self.pager.set_pages(self.page, self._pages())
        self.showing.setText(
            f"{start + 1:,} to {start + len(chunk):,} of {len(self.hits):,}" if chunk else ""
        )
        self.scroll.verticalScrollBar().setValue(0)
        self._geometry = None
        self._arrange()
        if fade and chunk:
            motion.fade_in([self.grid_box], stagger=False)

    def _card(self, at: int) -> ResultCard:
        while len(self._pool) <= at:
            card = ResultCard(self.ctx, self.grid_box)
            card.clicked.connect(self.picked)
            self._pool.append(card)
        return self._pool[at]

    # -- laying the cards out to fill the room -------------------------------------------

    def _on_viewport(self, _size: QSize) -> None:
        self._arrange()

    def _arrange(self) -> None:
        size = self.scroll.viewport().size()
        width, height = size.width(), size.height()
        if width <= 0 or height <= 0:
            return
        chosen = plan(width, height)
        cols, cell_w, cell_h, vertical = chosen.cols, chosen.cell_w, chosen.cell_h, chosen.vertical
        key = (cols, cell_w, cell_h, vertical, len(self.cards))
        if key == self._geometry:
            return
        self._geometry = key
        for card in self._pool:
            self.grid.removeWidget(card)
        for at, card in enumerate(self._pool):
            self.grid.addWidget(card, at // cols, at % cols)
        for column in range(MAX_COLS):
            self.grid.setColumnStretch(column, 1 if column < cols else 0)
            self.grid.setColumnMinimumWidth(column, 0)
        for card in self.cards:
            card.set_cell(cell_w, cell_h, vertical)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        if (self.width() < 860) != self._compact:
            self._update_tabs()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self._geometry = None
        self._arrange()
