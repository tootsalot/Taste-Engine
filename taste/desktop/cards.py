"""Reusable report cards, genre panels, ranked lists, and stat tiles."""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import partial

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QPainter
from PySide6.QtWidgets import (
    QBoxLayout,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from taste import charts, overview
from taste.desktop import theme
from taste.desktop.plots import LeanAxis, LeanBar, Sparkline
from taste.desktop.widgets import (
    Card,
    ClickLabel,
    ElidedLabel,
    card_title,
    elided,
    label,
    plain_tip,
)


def lean_heading(kind: str, genres: list[overview.GenreLean]) -> str:
    """Headings that match the numbers: a harsh critic's "generous" end may still be below MAL."""
    values = [g.avg_diff for g in genres]
    if kind == "generous":
        return "Furthest above MAL" if all(v > 0 for v in values) else "Closest to MAL"
    return "Furthest below MAL" if all(v < 0 for v in values) else "Lowest against MAL"


class GenreCard(Card):
    """Genres against the MAL community: bars from a MAL line, with my usual marked.

    One column stacks the two lists (the Dashboard); two put them side by side.
    """

    NAME_W = 130
    MIN_ROWS = 3  # genres per list it always has room for, when it fits its height

    picked = Signal(str)  # a genre's row was clicked (when `clickable`): the genre

    def __init__(
        self,
        title: str = "Genres vs the MAL crowd",
        columns: int = 1,
        fit: bool = False,
        clickable: bool = False,
    ) -> None:
        """`fit`: show as many genres as the card's height has room for (the Dashboard,
        where rows share the window height). Otherwise every genre given is shown.
        `clickable`: each row opens what is behind it (its name takes the keyboard)."""
        super().__init__()
        self.fit = fit
        self.clickable = clickable
        self._row_widgets: dict[str, list[list[QWidget]]] = {"generous": [], "harsh": []}
        self.body.setSpacing(6)
        self.body.addWidget(card_title(title))
        self.note = label("", role="muted", wrap=True)
        self.body.addWidget(self.note)
        self.note.setVisible(False)
        row = QHBoxLayout()
        row.setSpacing(32)
        self.grids: list[QGridLayout] = []
        for _ in range(columns):
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(3)
            grid.setColumnStretch(1, 1)
            row.addLayout(grid, 1)
            self.grids.append(grid)
        self.body.addLayout(row)
        self.empty = label("", role="muted", wrap=True)
        self.body.addWidget(self.empty)
        self.body.addStretch()
        self._rows: dict[str, list[tuple[str, str]]] = {"generous": [], "harsh": []}
        self._headings: list[str] = []
        self.scale = (0.0, 0.0)
        self.usual: float | None = None

    def rows(self, kind: str) -> list[tuple[str, str]]:
        """(genre, value text) for every genre given, for tests."""
        return list(self._rows[kind])

    def shown_rows(self, kind: str) -> list[tuple[str, str]]:
        """The rows on screen (fewer than `rows` when the card fits its height)."""
        shown = [not widgets[0].isHidden() for widgets in self._row_widgets[kind]]
        return [row for row, visible in zip(self._rows[kind], shown, strict=True) if visible]

    def _row_height(self) -> int:
        return max(self.fontMetrics().height() + 2, 16) + self.grids[0].verticalSpacing()

    def _overhead(self) -> int:
        """Height taken by everything but the genre rows."""
        margins = self.body.contentsMargins()
        height = margins.top() + margins.bottom() + self.body.itemAt(0).widget().sizeHint().height()
        if not self.note.isHidden():
            width = max(self.width() - margins.left() - margins.right(), 100)
            height += self.note.heightForWidth(width) + self.body.spacing()
        return height + self.body.spacing()

    def _fit_rows(self) -> None:
        """Show as many rows as fit, sharing them between the two lists."""
        if not self.fit:
            return
        groups = [k for k in ("generous", "harsh") if self._row_widgets[k]]
        room = (self.height() - self._overhead()) // self._row_height() - len(groups)
        room = max(room, self.MIN_ROWS * len(groups))
        sizes = {k: len(self._row_widgets[k]) for k in groups}
        counts = {k: min(n, room) for k, n in sizes.items()}
        if len(groups) == 2:
            first, second = groups
            # Half each, and a short list hands its spare rows to the other one.
            counts[first] = min(sizes[first], max(room // 2, room - sizes[second]))
            counts[second] = min(sizes[second], room - counts[first])
        for kind in groups:
            for i, widgets in enumerate(self._row_widgets[kind]):
                for widget in widgets:
                    widget.setVisible(i < counts[kind])

    def _base_height(self) -> int:
        groups = [k for k in ("generous", "harsh") if self._row_widgets[k]]
        rows = sum(min(len(self._row_widgets[k]), self.MIN_ROWS) for k in groups) + len(groups)
        return self._overhead() + max(rows, 2) * self._row_height()

    def sizeHint(self):  # noqa: N802 (Qt naming)
        hint = super().sizeHint()
        if self.fit:
            hint.setHeight(self.minimumHeight())
        return hint

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt naming)
        # Fitting its height, the card mustn't ask its rows how tall to be.
        return not self.fit and super().hasHeightForWidth()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._fit_rows()

    def headings(self) -> list[str]:
        return list(self._headings)

    def set_genres(
        self,
        generous: list[overview.GenreLean],
        harsh: list[overview.GenreLean],
        empty: str,
        usual: float | None = None,
    ) -> None:
        for grid in self.grids:
            while grid.count():
                widget = grid.takeAt(0).widget()
                if widget is not None:
                    widget.deleteLater()
        self._rows = {"generous": [], "harsh": []}
        self._row_widgets = {"generous": [], "harsh": []}
        self._headings = []
        self.usual = usual
        ends = [g.avg_diff for g in generous + harsh] + [0.0]
        if usual is not None:
            ends.append(usual)
        low, high = min(ends), max(ends)
        self.scale = (low, high)
        lines = [0] * len(self.grids)
        groups = [(k, g) for k, g in (("generous", generous), ("harsh", harsh)) if g]
        for index, (kind, genres) in enumerate(groups):
            column = min(index, len(self.grids) - 1)
            grid = self.grids[column]
            line = lines[column]
            title = lean_heading(kind, genres)
            self._headings.append(title)
            grid.addWidget(label(title, role="muted"), line, 0)
            if line == 0:  # the MAL and usual labels, once per column
                grid.addWidget(LeanAxis(low, high, usual), line, 1)
            line += 1
            for g in genres:
                value = f"{g.avg_diff:+.2f}"
                tip = (
                    f"{g.genre}: you average {g.my_avg_score:.2f}, the MAL community "
                    f"{g.community_avg_score:.2f}, across {g.shows_scored} scored shows."
                )
                name = ClickLabel() if self.clickable else label()
                name.setFixedWidth(self.NAME_W)
                name.setText(elided(g.genre, name.font(), self.NAME_W))
                bar = LeanBar(g.avg_diff, low, high, usual=usual)
                number = ClickLabel(value) if self.clickable else label(value)
                number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                number.setFixedWidth(48)
                if self.clickable:
                    name.set_clickable(True)
                    number.set_clickable(True, focus=False)
                    bar.set_clickable(True)
                    for widget in (name, bar, number):
                        widget.clicked.connect(partial(self.picked.emit, g.genre))
                for col, widget in enumerate((name, bar, number)):
                    widget.setToolTip(plain_tip(tip))
                    grid.addWidget(widget, line, col)
                self._rows[kind].append((g.genre, value))
                self._row_widgets[kind].append([name, bar, number])
                line += 1
            lines[column] = line
        if usual is not None:
            self.note.setText(
                f"Points above or below the MAL average. The dashed line is your usual, "
                f"{usual:+.2f}."
            )
        self.note.setVisible(usual is not None and bool(generous or harsh))
        self.empty.setText(empty)
        self.empty.setVisible(not (generous or harsh))
        if self.fit:
            # The layout mustn't size the card from every row, or a tall window's rows
            # would hold it tall after the window shrinks. It fits rows to its height.
            self.setMinimumHeight(self._base_height())
            self._fit_rows()


class RankList(QWidget):
    """A ranked list as bars from zero: name, bar, number. Used for top artists and tracks."""

    NAME_W = 150

    def __init__(self, color: str = theme.CORAL, empty_text: str = "Nothing yet") -> None:
        super().__init__()
        self.color = color
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(4)
        self.grid.setColumnStretch(1, 1)
        self.empty_text = empty_text
        self._rows: list[tuple[str, str]] = []

    def rows(self) -> list[tuple[str, str]]:
        """(name, number) as shown, for tests. Names are the full ones."""
        return list(self._rows)

    def set_rows(self, rows: Sequence[tuple[str, int]], tips: Sequence[str] = ()) -> None:
        while self.grid.count():
            widget = self.grid.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        self._rows = []
        if not rows:
            self.grid.addWidget(label(self.empty_text, role="muted"), 0, 0, 1, 3)
            return
        top = max(value for _, value in rows) or 1
        for line, (name, value) in enumerate(rows):
            text = label()
            text.setFixedWidth(self.NAME_W)
            text.setText(elided(name, text.font(), self.NAME_W))
            text.setToolTip(plain_tip(tips[line] if line < len(tips) else name))
            bar = LeanBar(value, 0.0, float(top), self.color)
            number = label(f"{value:,}")
            number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            number.setFixedWidth(44)
            for column, widget in enumerate((text, bar, number)):
                self.grid.addWidget(widget, line, column)
            self._rows.append((name, f"{value:,}"))


# Report pages: a row of big numbers, and charts on cards.

KIND_COLORS = {
    "anime": theme.LILAC,
    "music": theme.CORAL,
    "books": theme.AMBER,
    "screen": theme.TEAL,
}
# Words on a bold tile: dark text at reduced opacity, 5.5:1 or more on every medium color.
ON_TILE_CAPTION = "rgba(18, 15, 31, 0.86)"
ON_TILE_DETAIL = "rgba(18, 15, 31, 0.78)"


class StatTile(Card):
    """A big number, what it counts, and a second line (sometimes with a tiny trend)."""

    def __init__(self) -> None:
        super().__init__()
        top = QHBoxLayout()
        self.value = label("-")
        self.value.setFont(theme.number_font(theme.NUMBER_SMALL_PX))
        top.addWidget(self.value)
        top.addStretch()
        self.trend = Sparkline()
        top.addWidget(self.trend, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(top)
        # The lines under the number wrap to a second line in a narrow window, then
        # shorten with "...", rather than push six tiles (and the page) wider than it (2.5)
        # or cut a caption to "your film av..." (the overhaul).
        # In one block, so StatRow can give every tile's words the same height and their
        # numbers stay level when one caption takes two lines.
        self.words = QWidget()
        words = QVBoxLayout(self.words)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(self.body.spacing())
        self.caption = ElidedLabel(role="muted", lines=2)
        words.addWidget(self.caption)
        self.detail = ElidedLabel(role="caption", lines=2)
        words.addWidget(self.detail)
        words.addStretch(1)
        self.body.addWidget(self.words)
        # Centered top to bottom when the row is taller (a hero tile stacked in a narrow
        # window), rather than the three lines spread apart.
        self.body.insertStretch(0, 1)
        self.body.addStretch(1)
        self.trend.setVisible(False)

    def set(self, tile: charts.Tile) -> None:
        self.value.setText(tile.value)
        self.caption.setText(tile.caption)
        self.detail.setText(tile.detail)
        color = KIND_COLORS.get(tile.kind, theme.CORAL)
        self.value.setStyleSheet(f"color: {color};")
        self.trend.color = QColor(color)
        self.trend.set_values(tile.trend)
        self.trend.setToolTip(plain_tip(tile.trend_tip))


def tile_font(px: int) -> QFont:
    """Inter 800 with tight tracking, for the numbers on bold tiles."""
    font = theme.number_font(px)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -round(px * 0.03, 1))
    return font


class FitNumber(QWidget):
    """A big number on one line that draws itself smaller when its width is tight, down
    to MIN_PX, instead of ending in "…": a cut number reads as a different number.
    Painted, not a QLabel, so a smaller font never changes its size hint mid-layout.
    Plain text only: drawText never reads markup."""

    MIN_PX = 14

    def __init__(self, px: int, color: str = theme.ON_ACCENT) -> None:
        super().__init__()
        self.px = px
        self.color = QColor(color)
        self.centered = False  # drawn in the middle of its width (the month tiles)
        self._text = "-"
        self._fitted: tuple[tuple[int, str], int] | None = None
        metrics = QFontMetrics(tile_font(px))
        self.baseline = metrics.ascent()
        self.setFixedHeight(metrics.height())
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(self._text)

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self._text = text
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def width_at(self, px: int) -> int:
        return math.ceil(QFontMetricsF(tile_font(px)).horizontalAdvance(self._text)) + 2

    def fitted_px(self) -> int:
        """The largest size, up to `px`, at which the whole number fits the width. Kept
        per width and text, so a repaint doesn't measure the number at every size again."""
        key = (self.width(), self._text)
        if self._fitted is None or self._fitted[0] != key:
            size = next(
                (px for px in range(self.px, self.MIN_PX - 1, -1) if self.width_at(px) <= key[0]),
                self.MIN_PX,
            )
            self._fitted = (key, size)
        return self._fitted[1]

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(self.width_at(self.px), self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        # Never narrower than the number at its smallest, so it's never cut.
        return QSize(self.width_at(self.MIN_PX), self.height())

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            font = tile_font(self.fitted_px())
            painter.setFont(font)
            painter.setPen(self.color)
            x = 0.0
            if self.centered:
                x = max(0.0, (self.width() - QFontMetricsF(font).horizontalAdvance(self._text)) / 2)
            painter.drawText(QPointF(x, self.baseline), self._text)
        finally:
            painter.end()


class TileFigure(QWidget):
    """One number on a bold tile, what it counts, and an optional smaller line."""

    def __init__(self, px: int, caption_px: int = 13) -> None:
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(1)
        self.value = FitNumber(px)
        box.addWidget(self.value)
        self.caption = ElidedLabel(min_width=40)
        font = QFont(theme.BODY_FAMILY)
        font.setPixelSize(caption_px)
        font.setWeight(QFont.Weight.DemiBold)
        self.caption.setFont(font)
        self.caption.setStyleSheet(f"color: {ON_TILE_CAPTION};")
        box.addWidget(self.caption)
        self.detail = ElidedLabel(min_width=40)
        small = QFont(theme.BODY_FAMILY)
        small.setPixelSize(12)
        self.detail.setFont(small)
        self.detail.setStyleSheet(f"color: {ON_TILE_DETAIL};")
        box.addWidget(self.detail)

    def center_lines(self) -> None:
        """Every line in the middle of the figure's width: the number, what it counts,
        and the smaller line."""
        self.value.centered = True
        for line in (self.caption, self.detail):
            line.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

    def set(self, tile: charts.Tile) -> None:
        self.set_text(tile.value, tile.caption, tile.detail)

    def set_text(self, value: str, caption: str, detail: str = "") -> None:
        self.value.setText(value)
        self.caption.setText(caption)
        self.detail.setText(detail)

    def spoken(self) -> str:
        words = " ".join(t for t in (self.value.text(), self.caption.text()) if t)
        return f"{words} ({self.detail.text()})" if self.detail.text() else words


class BoldTile(QWidget):
    """A headline number on a full medium-colored tile, in dark text (the overhaul's
    mockups). `subs` adds that many smaller numbers: a Reports page's hero tile. They sit
    at the right when the tile is wide enough for every word, else in a row under the
    headline. The Dashboard's month numbers are four of these without subs."""

    SUB_GAP = 28
    HEAD_GAP = 48  # from the headline to the smaller numbers beside it
    STACK_GAP = 14  # from the headline to the smaller numbers under it

    def __init__(
        self,
        color: str,
        px: int = 40,
        subs: int = 0,
        sub_px: int = 24,
        caption_px: int = 14,
        centered: bool = False,
    ) -> None:
        """`centered` (the Dashboard's month tiles): the number and its words sit in the
        middle of the tile both ways, and the detail line keeps its room even when empty,
        so the tiles in a row put their numbers and words on the same lines."""
        super().__init__()
        self.color = QColor(color)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(0)
        # Centered top to bottom: the row may be taller than the numbers (the small
        # tiles beside the hero, or the Dashboard row the month card shares).
        outer.addStretch(1)
        self.inner = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.inner.setSpacing(22)
        outer.addLayout(self.inner)
        outer.addStretch(1)
        self.head = TileFigure(px, caption_px)
        self.subs = [TileFigure(sub_px) for _ in range(subs)]
        if not subs and centered:
            self.head.detail.setMinimumHeight(self.head.detail.fontMetrics().height())
            # Each line centered across the whole tile, not a left-aligned block placed
            # in the middle: the owner saw the block as off center.
            self.head.center_lines()
            self.inner.addWidget(self.head, 1)
        elif not subs:
            self.inner.addWidget(self.head)
        else:
            # Headline, a fixed gap, the smaller numbers, then the spare room (the Music
            # mockup): pushed to the far right, they left a wide empty band between.
            self.inner.setSpacing(0)
            self.inner.addWidget(self.head, 0, Qt.AlignmentFlag.AlignBottom)
            self.head_gap = QSpacerItem(
                self.HEAD_GAP, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
            self.inner.addSpacerItem(self.head_gap)
            self.sub_row = QHBoxLayout()
            self.sub_row.setSpacing(self.SUB_GAP)
            for sub in self.subs:
                self.sub_row.addWidget(sub)
            # Bottoms line up with the headline's, so their captions share a line.
            self.inner.addLayout(self.sub_row)
            self.inner.setAlignment(self.sub_row, Qt.AlignmentFlag.AlignBottom)
            self.inner.addStretch(1)
        self.name_it()

    def side_by_side(self) -> bool:
        """Whether the sub-numbers sit beside the headline, each with all its words."""
        return self.inner.direction() == QBoxLayout.Direction.LeftToRight

    def _arrange(self) -> None:
        if not self.subs:
            return
        left, _, right, _ = self.layout().getContentsMargins()
        room = self.width() - left - right
        need = (
            self.head.sizeHint().width()
            + self.HEAD_GAP
            + sum(s.sizeHint().width() for s in self.subs)
            + self.SUB_GAP * (len(self.subs) - 1)
        )
        wide = room >= need
        if wide == self.side_by_side():
            return
        if wide:
            self.inner.setDirection(QBoxLayout.Direction.LeftToRight)
            self.inner.setAlignment(self.sub_row, Qt.AlignmentFlag.AlignBottom)
            self.head_gap.changeSize(
                self.HEAD_GAP, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
        else:
            self.inner.setDirection(QBoxLayout.Direction.TopToBottom)
            self.inner.setAlignment(self.sub_row, Qt.AlignmentFlag.AlignLeft)
            self.head_gap.changeSize(
                0, self.STACK_GAP, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
        self.inner.invalidate()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._arrange()

    @property
    def figures(self) -> list[TileFigure]:
        return [self.head, *self.subs]

    def set(self, head: charts.Tile, subs: Sequence[charts.Tile] = ()) -> None:
        self.head.set(head)
        for figure, tile in zip(self.subs, subs, strict=True):
            figure.set(tile)
        self.name_it()
        self._arrange()  # new words may no longer fit beside the headline

    def name_it(self) -> None:
        """What a screen reader says: every number on the tile and what it counts."""
        self.setAccessibleName(", ".join(f.spoken() for f in self.figures))

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.color)
            radius = min(theme.CARD_RADIUS, self.height() / 2)
            painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        finally:
            painter.end()


class StatRow(QWidget):
    """The numbers across the top of every Reports page: the first three on a bold hero
    tile in the medium's color (the headline, then two smaller ones), the other three on
    small dark cards. `tiles` is all six in order, each with `value` and `caption`."""

    HERO_SUBS = 2
    HERO_SHARE = 3  # of six: the hero takes half the row

    def __init__(self, kind: str) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.GAP)
        self.hero = BoldTile(KIND_COLORS[kind], subs=self.HERO_SUBS)
        row.addWidget(self.hero, self.HERO_SHARE)
        self.small = [StatTile() for _ in range(5 - self.HERO_SUBS)]
        for tile in self.small:
            row.addWidget(tile, 1)
        self.tiles: list[TileFigure | StatTile] = [*self.hero.figures, *self.small]

    def set(self, values: Sequence[charts.Tile]) -> None:
        """The six numbers, in the order the page lists them."""
        head, *rest = values
        count = len(self.hero.subs)
        self.hero.set(head, rest[:count])
        for tile, value in zip(self.small, rest[count:], strict=True):
            tile.set(value)
        self._level()

    def _level(self) -> None:
        """The small tiles' words share one height (the tallest), so their numbers line up."""
        heights = [t.words.layout().heightForWidth(t.words.width()) for t in self.small]
        tallest = max(heights, default=0)
        for tile in self.small:
            if tile.words.minimumHeight() != tallest:
                tile.words.setMinimumHeight(tallest)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._level()


class HeaderRow(QWidget):
    """A card's title with a control (a switch) beside it, or under it when the card is
    too narrow for both on one line, so the control never makes the card, and the page,
    wider than the window (2.5)."""

    def __init__(self, title: QWidget, side: QWidget, card: Card | None = None) -> None:
        """`card`: the card it heads. Its top padding gives up half the height the control
        adds to the row, so this title's words line up with the titles of the cards
        beside it (a 33 px switch had pushed them 7 px lower)."""
        super().__init__()
        self.title, self.side = title, side
        self.card = card
        self.top = card.body.contentsMargins().top() if card is not None else 0
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(8)
        # The title takes the free width: its size hint leaves out the theme's letter
        # spacing, so held to it the last letter or two were cut off.
        self.box.addWidget(title, 1)
        self.box.addWidget(side, 0, Qt.AlignmentFlag.AlignLeft)

    def needed(self) -> int:
        return self.title.sizeHint().width() + self.side.sizeHint().width() + 8

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        width = max(self.title.minimumSizeHint().width(), self.side.minimumSizeHint().width())
        return QSize(width, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        stacked = self.width() < self.needed()
        direction = (
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        if self.box.direction() != direction:
            self.box.setDirection(direction)
        if self.card is not None:
            # Stacked, the title is the row's top line already.
            extra = self.side.sizeHint().height() - self.title.sizeHint().height()
            lift = 0 if stacked else max(extra, 0) // 2
            margins = self.card.body.contentsMargins()
            if margins.top() != self.top - lift:
                margins.setTop(self.top - lift)
                self.card.body.setContentsMargins(margins)


def chart_card(title: str, chart: QWidget, note: str = "", side: QWidget | None = None) -> Card:
    """A small title (with `side`, such as a switch, at the right), a note, and a chart."""
    card = Card()
    card.title = card_title(title)
    if side is None:
        card.body.addWidget(card.title)
    else:
        card.header = HeaderRow(card.title, side, card)
        card.body.addWidget(card.header)
    card.note = label(note, role="muted", wrap=True)
    card.body.addWidget(card.note)
    card.note.setVisible(bool(note))  # after it has a parent, or it opens as its own window
    card.body.addWidget(chart, 1)
    if hasattr(chart, "set_chart_title"):
        chart.set_chart_title(title)
    return card
