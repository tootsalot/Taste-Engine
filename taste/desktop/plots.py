"""Painted charts, axes, and the helpers they use."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, timedelta

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QSizePolicy,
    QToolTip,
    QWidget,
)

from taste import charts, musicstats, overview
from taste.desktop import theme
from taste.desktop.widgets import ACCENTS, plain_tip, small_font


def nice_ticks(top: float) -> list[int]:
    """Two or three round values up to `top`, for faint scale lines: 250 and 500 for 550."""
    if top <= 0:
        return []
    raw = top / 2
    magnitude = 10 ** math.floor(math.log10(raw)) if raw >= 1 else 1
    step = 1
    for multiple in (1, 2, 2.5, 5, 10):
        candidate = multiple * magnitude
        if candidate <= raw and candidate == int(candidate):
            step = int(candidate)
    return list(range(step, int(top) + 1, step))


def axis_ticks(peak: float) -> list[int]:
    """Round values for a chart's scale lines, the last one at or above `peak`, so a
    curve through the data never pokes above the top line: 250, 500, 750 for 550."""
    if peak <= 0:
        return []
    base = nice_ticks(peak)
    if not base:
        return []
    step = base[0]
    return list(range(step, math.ceil(peak / step) * step + 1, step))


def short_count(value: float) -> str:
    """A count in four characters or so, for a label over a narrow bar: 940, 2.8k, 28k, 1.2M."""
    for size, suffix in ((1_000_000, "M"), (1_000, "k")):
        if value >= size:
            scaled = value / size
            text = f"{scaled:.1f}" if scaled < 10 else f"{scaled:.0f}"
            return text.removesuffix(".0") + suffix
    return f"{value:,.0f}"


def spoken(tips: Sequence[str], newest: int = 3) -> str:
    """What a screen reader says about a chart: every bar or point when there are a dozen
    or fewer, else the newest few (the same lines as the hover text)."""
    if len(tips) <= 12:
        return "; ".join(tips)
    return "Newest: " + "; ".join(tips[-newest:])


BAR_RADIUS = 10.0  # the most a bar's corners round, so wide bars don't turn into capsules


def pill_radius(rect: QRectF) -> float:
    """Rounded corners up to BAR_RADIUS, and never more than half of either side: past
    that Qt gives up and draws square corners."""
    return min(rect.width() / 2, rect.height() / 2, BAR_RADIUS)


class _Clickable:
    """What a chart needs to open something when a bar or point is clicked (a pop-up of
    what is behind it): a pointing hand over what can be opened, a click that says which
    one, and a keyboard path for everyone who doesn't use a mouse (Tab to the chart, the
    arrow keys, Home and End to choose, Enter or Space to open, a ring on the choice).

    Each chart defines its own `index_clicked = Signal(int)` (a signal has to live on a
    QObject class) and the hooks below. Indexes are into the whole series, so a chart
    showing only the newest bars still names the right one. A bar or point of 0 has
    nothing behind it: it is never clickable and the keyboard skips it. Charts are not
    clickable until a page says so with `set_clickable`.
    """

    NOUN = "bar"
    _NAV_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End)
    _always_tracks = False  # a chart that follows the mouse for its hover keeps doing so
    clickable = False
    _focus = -1  # the choice the keyboard has made
    _pressed = -1

    chart_title = ""  # the card's title, which names the chart for a screen reader

    def set_clickable(self, on: bool = True) -> None:
        self.clickable = on
        self.setMouseTracking(on or self._always_tracks)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if on else Qt.FocusPolicy.NoFocus)
        self._name_chart()
        if not on:
            self.unsetCursor()
            self._focus = -1

    def set_chart_title(self, title: str) -> None:
        """Name the chart after its card ("Your scores, 1 to 10"): a screen reader says
        what it is before how to use it. `chart_card` calls this; a card whose title
        changes calls it again."""
        self.chart_title = title
        self._name_chart()

    def _name_chart(self) -> None:
        if not self.clickable:
            self.setAccessibleName("")
            return
        how = (
            f"Chart. Use the arrow keys to choose a {self.NOUN}, and Enter to see what is "
            "behind it."
        )
        self.setAccessibleName(f"{self.chart_title}. {how}" if self.chart_title else how)

    def focus_index(self) -> int:
        """The bar or point the keyboard has chosen, or -1."""
        return self._focus

    def _hit(self, x: float) -> int:  # the index under `x` that can be opened, or -1
        raise NotImplementedError

    def _hit_point(self, pos: QPointF) -> int:
        """The same for a point: charts laid out across and down (the calendar, the lines)
        look at both coordinates; the rest only at `x`."""
        return self._hit(pos.x())

    def _selectable(self) -> list[int]:  # every index on screen that can be opened
        raise NotImplementedError

    def _tip_for(self, index: int) -> tuple[str, QPoint]:  # hover text, and where it points
        raise NotImplementedError

    def _default_focus(self, pick: list[int]) -> int:
        return pick[-1]

    def _focus_moved(self) -> None:
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.clickable:
            if self._hit_point(event.position()) >= 0:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.clickable and event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._hit_point(event.position())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.clickable and event.button() == Qt.MouseButton.LeftButton:
            index = self._hit_point(event.position())
            if index >= 0 and index == self._pressed:
                self.index_clicked.emit(index)
            self._pressed = -1
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.clickable and self._key(event.key()):
            event.accept()
            return
        super().keyPressEvent(event)

    def _move(self, key: int, here: int, pick: list[int]) -> int | None:
        """Where an arrow key (or Home or End) takes the choice from `here`; None for a key
        this chart doesn't use. A chart with another shape overrides it."""
        keys = Qt.Key
        if key == keys.Key_Right:
            return next((i for i in pick if i > here), here)
        if key == keys.Key_Left:
            return next((i for i in reversed(pick) if i < here), here)
        if key == keys.Key_Home:
            return pick[0]
        if key == keys.Key_End:
            return pick[-1]
        return None

    def _key(self, key: int) -> bool:
        pick = self._selectable()
        if not pick:
            return False
        keys = Qt.Key
        if self._focus not in pick:
            if key in self._NAV_KEYS:
                self._focus = self._default_focus(pick)
                self._focus_moved()
                return True
            return False
        if key in (keys.Key_Return, keys.Key_Enter, keys.Key_Space):
            self.index_clicked.emit(self._focus)
            return True
        target = self._move(key, self._focus, pick)
        if target is None:
            return False
        self._focus = target
        self._focus_moved()
        text, where = self._tip_for(target)
        if text:  # what hovering would say, for someone who isn't hovering
            QToolTip.showText(self.mapToGlobal(where), plain_tip(text), self)
        return True

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        pick = self._selectable() if self.clickable else []
        if pick and self._focus not in pick:
            self._focus = self._default_focus(pick)
        self._focus_moved()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self.update()
        super().focusOutEvent(event)

    def _ring_pen(self) -> QPen:
        return QPen(QColor(theme.TEXT), 2)


class BarChart(_Clickable, QWidget):
    """Vertical bars with a few axis labels. Painted directly, no chart library.

    `value_labels` writes each bar's number above it (for short charts); `scale` draws
    faint lines at round numbers, labeled on the left (for long ones). `min_bar` keeps
    bars at least that wide by showing only the newest ones that fit, so a wider window
    shows more of a long history.
    """

    LABEL_H = 18  # axis labels under the bars
    VALUE_ROOM = 16  # numbers (or "so far") above the bars
    SCALE_ROOM = 34  # scale numbers left of the bars, at least; wider numbers get more
    GAP = 3
    LABEL_GAP = 12  # the least space between two axis labels
    SOFT = 0.42  # how strong the bars other than the lead one are (2.4)
    TRACK_MIN = 14  # bars narrower than this go without the faint track behind them

    index_clicked = Signal(int)  # a bar was clicked: its index in the whole series

    def __init__(
        self,
        color: str = theme.CORAL,
        parent: QWidget | None = None,
        empty_text: str = "No plays yet",
        *,
        value_labels: bool = False,
        scale: bool = False,
        min_bar: float = 0,
    ) -> None:
        super().__init__(parent)
        self.color = QColor(color)
        self.empty_text = empty_text
        self.value_labels = value_labels
        self.scale = scale
        self.min_bar = min_bar
        self.values: list[float] = []
        self.labels: list[str] = []
        self.tips: list[str] = []
        self.partial_last = False
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(
        self,
        values: Sequence[float],
        labels: Sequence[str],
        *,
        unit: str = "",
        partial_last: bool = False,
        tips: Sequence[str] | None = None,
    ) -> None:
        """`partial_last`: the last bar is still filling up (this month so far).

        Hovering a bar shows its own line: `tips` when given, else "label: value unit".
        """
        self.values = list(values)
        self.labels = list(labels)
        self.partial_last = partial_last and bool(self.values)
        suffix = f" {unit}" if unit else ""
        self.tips = list(tips) if tips is not None else [
            f"{lbl}: {v:,.0f}{suffix}" for lbl, v in zip(self.labels, self.values, strict=False)
        ]  # fmt: skip
        if self.partial_last and self.tips:
            self.tips[-1] += " so far"
        self.setAccessibleDescription(spoken(self.tips))
        self.update()

    def tip_at(self, x: float) -> str:
        """The hover text for the bar under `x` (its column, so short bars are easy to hit)."""
        tips = self.tips[self.first_shown() :]
        for rect, tip in zip(self.bar_rects(), tips, strict=False):
            if rect.left() - self.GAP / 2 <= x <= rect.right() + self.GAP / 2:
                return tip
        return ""

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tip_at(event.pos().x())
            if text:
                QToolTip.showText(event.globalPos(), plain_tip(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _hit(self, x: float) -> int:
        """The bar whose column holds `x`, as its index in the whole series, when it has
        something behind it (a bar of 0 doesn't)."""
        first = self.first_shown()
        for i, rect in enumerate(self.bar_rects()):
            if rect.left() - self.GAP / 2 <= x <= rect.right() + self.GAP / 2:
                return first + i if self.values[first + i] else -1
        return -1

    def _selectable(self) -> list[int]:
        first = self.first_shown()
        return [first + i for i, value in enumerate(self.shown()) if value]

    def _default_focus(self, pick: list[int]) -> int:
        lead = self.first_shown() + self.lead_bar()  # where the eye goes first
        return lead if self.lead_bar() >= 0 and lead in pick else pick[-1]

    def _tip_for(self, index: int) -> tuple[str, QPoint]:
        rects = self.bar_rects()
        i = index - self.first_shown()
        if not 0 <= i < len(rects) or index >= len(self.tips):
            return "", QPoint()
        return self.tips[index], QPoint(int(rects[i].center().x()), int(rects[i].top()))

    def scale_room(self) -> float:
        """Width left of the bars for the scale numbers: room for the widest one ("12,500")."""
        if not self.scale:
            return 0
        ticks = nice_ticks(max(self.values, default=0))
        widest = QFontMetrics(small_font(self)).horizontalAdvance(f"{ticks[-1]:,}") if ticks else 0
        return max(self.SCALE_ROOM, widest + 8)

    def _plot(self) -> QRectF:
        left = self.scale_room()
        top = 8 if self.scale else 0  # room for the top scale number
        if self.value_labels or self.partial_last:
            top = self.VALUE_ROOM
        height = self.height() - self.LABEL_H - 4 - top
        return QRectF(left, top, max(self.width() - left, 1), max(height, 0))

    def first_shown(self) -> int:
        """The oldest bar on screen: 0, unless `min_bar` leaves room for only the newest."""
        if not self.min_bar or not self.values:
            return 0
        fits = int((self._plot().width() + self.GAP) // (self.min_bar + self.GAP))
        return max(len(self.values) - max(fits, 1), 0)

    def shown(self) -> list[float]:
        return self.values[self.first_shown() :]

    def bar_rects(self) -> list[QRectF]:
        """One rect per bar on screen, oldest first."""
        plot = self._plot()
        values = self.shown()
        n = len(values)
        if n == 0 or plot.height() <= 0:
            return []
        top = max(values) or 1  # the bars on screen fill the height
        bar_w = max((plot.width() - self.GAP * (n - 1)) / n, 1)
        rects = []
        for i, value in enumerate(values):
            h = max(plot.height() * value / top, 1 if value else 0)
            rects.append(QRectF(plot.left() + i * (bar_w + self.GAP), plot.bottom() - h, bar_w, h))
        return rects

    def track_rects(self) -> list[QRectF]:
        """The faint full-height pill behind each bar, so a short bar still reads as a
        column of the chart. None under TRACK_MIN wide: thin tracks read as a picket fence."""
        plot = self._plot()
        rects = self.bar_rects()
        if not rects or rects[0].width() < self.TRACK_MIN:
            return []
        return [QRectF(r.left(), plot.top(), r.width(), plot.height()) for r in rects]

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rects = self.bar_rects()
        muted = QColor(theme.MUTED)
        if not rects:
            painter.setPen(muted)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        plot = self._plot()
        first = self.first_shown()
        values = self.values[first:]
        top = max(values) or 1
        painter.setFont(small_font(self))
        if self.scale:
            for tick in nice_ticks(top):
                y = plot.bottom() - plot.height() * tick / top
                painter.fillRect(QRectF(plot.left(), y, plot.width(), 1), QColor(theme.LINE))
                painter.setPen(muted)
                painter.drawText(
                    QRectF(0, y - 8, plot.left() - 6, 16),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"{tick:,}",
                )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.RAISED))
        for track in self.track_rects():
            radius = pill_radius(track)
            painter.drawRoundedRect(track, radius, radius)
        last = len(rects) - 1
        lead = self.lead_bar()
        soft = QColor(self.color)
        soft.setAlphaF(self.SOFT)
        for i, rect in enumerate(rects):
            if not rect.height():
                continue
            if self.partial_last and i == last:
                # Still filling up: a faint fill inside a dashed outline.
                faded = QColor(self.color)
                faded.setAlpha(60)
                painter.setPen(QPen(self.color, 1, Qt.PenStyle.DashLine))
                painter.setBrush(faded)
                rect = rect.adjusted(0.5, 0.5, -0.5, -0.5)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self.color if i == lead else soft)
            radius = pill_radius(rect)
            painter.drawRoundedRect(rect, radius, radius)
        if self.clickable and self.hasFocus() and self._focus >= first:
            at = self._focus - first
            if at < len(rects):
                left, width = rects[at].left() - 2, rects[at].width() + 4
                column = QRectF(left, plot.top(), width, plot.height())
                painter.setPen(self._ring_pen())
                painter.setBrush(Qt.BrushStyle.NoBrush)
                radius = pill_radius(column)
                painter.drawRoundedRect(column.adjusted(1, 1, -1, -1), radius, radius)
        for box, align, text in self.top_texts():
            partial = self.partial_last and text.endswith("so far")
            painter.setPen(muted if partial else QColor(theme.TEXT))
            painter.drawText(box, align, text)
        painter.setFont(self.font())
        painter.setPen(muted)
        for box, align, text in self.axis_labels():
            painter.drawText(box, align, text)

    def lead_bar(self) -> int:
        """The one bar drawn at full color (2.4): the highest finished one, the newest
        on a tie. The rest are a soft fill, so the chart isn't a solid wall of color."""
        values = self.shown()
        if self.partial_last:
            values = values[:-1]
        if not values or not max(values):
            return -1
        top = max(values)
        return max(i for i, v in enumerate(values) if v == top)

    def top_texts(self) -> list[tuple[QRectF, Qt.AlignmentFlag, str]]:
        """What goes above the bars: each count (value_labels) and "so far" over a bar
        still filling up. When whole counts would touch ("2,820" over a narrow bar), they
        shorten ("2.8k"); when even those would, only "so far" stays (hover shows each)."""
        for short in (False, True):
            texts = self._top_texts(short)
            boxes = [box.adjusted(-self.LABEL_GAP / 4, 0, self.LABEL_GAP / 4, 0)
                     for box, _, _ in texts]  # fmt: skip
            if not any(a.intersects(b) for a, b in zip(boxes, boxes[1:], strict=False)):
                return texts
        return [t for t in self._top_texts(True) if t[2] == "so far"]

    def _top_texts(self, short: bool) -> list[tuple[QRectF, Qt.AlignmentFlag, str]]:
        rects = self.bar_rects()
        values = self.shown()
        metrics = QFontMetrics(small_font(self))
        bottom = Qt.AlignmentFlag.AlignBottom
        center = Qt.AlignmentFlag.AlignHCenter | bottom
        right = Qt.AlignmentFlag.AlignRight | bottom

        def box(rect: QRectF, text: str, flush_right: bool = False) -> QRectF:
            width = metrics.horizontalAdvance(text) + 2
            x = rect.right() - width if flush_right else rect.center().x() - width / 2
            x = min(max(x, 0), self.width() - width)
            # Above every bar it reaches over, so a taller neighbor never hides it.
            top = min(r.top() for r in rects if r.right() >= x and r.left() <= x + width)
            return QRectF(x, min(top, rect.top()) - 16, width, 14)

        texts: list[tuple[QRectF, Qt.AlignmentFlag, str]] = []
        last = len(rects) - 1
        for i, (rect, value) in enumerate(zip(rects, values, strict=True)):
            partial = self.partial_last and i == last
            if self.value_labels and value:
                text = short_count(value) if short else f"{value:,.0f}"
                if partial:
                    # "12 so far" when it clears the bar before's number; else the
                    # number alone (the dashed bar and its hover text still say so).
                    joined = box(rect, f"{text} so far")
                    before = texts[-1][0] if texts else None
                    if before is None or joined.left() >= before.right() + self.LABEL_GAP / 2:
                        text += " so far"
                texts.append((box(rect, text), center, text))
            elif partial:
                texts.append((box(rect, "so far", flush_right=True), right, "so far"))
        return texts

    def axis_labels(self) -> list[tuple[QRectF, Qt.AlignmentFlag, str]]:
        """Where the labels under the bars go. Every bar gets one when they fit, centered;
        otherwise every second, third, ... bar, spaced by the widest label so none overlap.
        A label that would run past the right edge is left out rather than cut off.
        """
        rects = self.bar_rects()
        labels = self.labels[self.first_shown() :]
        if not rects or not labels:
            return []
        metrics = QFontMetrics(self.font())
        widths = [metrics.horizontalAdvance(text) for text in labels]
        pitch = rects[1].left() - rects[0].left() if len(rects) > 1 else rects[0].width()
        step = max(1, math.ceil((max(widths) + self.LABEL_GAP) / pitch))
        y = self._plot().bottom() + 4
        if step > 1 and not all(labels):
            # Sparse labels by design (whole stars over half-star bars): place each one
            # under its own bar wherever it fits, instead of every nth bar, which could
            # land only on the blanks.
            boxes, last_right = [], -math.inf
            for rect, text, width in zip(rects, labels, widths, strict=False):
                left = rect.center().x() - width / 2
                if not text or left < last_right + self.LABEL_GAP or left + width > self.width():
                    continue
                boxes.append((QRectF(left, y, width + 1, self.LABEL_H), Qt.AlignmentFlag.AlignLeft,
                              text))  # fmt: skip
                last_right = left + width
            return boxes
        if step == 1:
            center = Qt.AlignmentFlag.AlignHCenter
            return [
                (QRectF(rect.left(), y, rect.width(), self.LABEL_H), center, text)
                for rect, text in zip(rects, labels, strict=False)
            ]
        boxes = []
        for i in range(0, min(len(rects), len(labels)), step):
            left = rects[i].left()
            if left + widths[i] > self.width():
                break
            box = QRectF(left, y, widths[i] + 1, self.LABEL_H)
            boxes.append((box, Qt.AlignmentFlag.AlignLeft, labels[i]))
        return boxes


def monotone_tangents(ys: Sequence[float], step: float) -> list[float]:
    """Slopes for a smooth curve through evenly spaced points that never overshoots them
    (Fritsch and Butland): flat at every peak, valley, and level stretch, and the
    harmonic mean of the two neighboring slopes elsewhere, which keeps each piece
    between its two ends. So plays never dip below zero or bulge above the busiest one.
    """
    n = len(ys)
    if n < 2:
        return [0.0] * n
    slopes = [(ys[i + 1] - ys[i]) / step for i in range(n - 1)]
    tangents = [slopes[0]]
    for before, after in zip(slopes, slopes[1:], strict=False):
        tangents.append(0.0 if before * after <= 0 else 2 / (1 / before + 1 / after))
    tangents.append(slopes[-1])
    return tangents


class AreaChart(_Clickable, QWidget):
    """Counts per period as a smooth line over a fill that fades to the baseline (plays
    over time), with faint scale lines at round numbers. Painted directly, no chart
    library, and the same `set_data` as BarChart, so either can draw a series.

    `min_step` keeps points at least that far apart by showing only the newest ones that
    fit, so a wider window shows more of a long history. The curve is built once per
    series and size; hovering only moves a dot. `partial_last`: the last period is still
    filling up, so the line's last piece is dashed, its dot hollow, and it says so far.
    """

    LABEL_H = 18  # axis labels under the plot
    SCALE_ROOM = 34  # scale numbers left of the plot, at least; wider numbers get more
    TOP_ROOM = 10  # half a scale number above the top line
    PAD = 6  # the first and last points sit this far in, so their dots aren't cut off
    LABEL_GAP = 12  # the least space between two axis labels
    FILL = 0.55  # the fill's strength under the line, fading to nothing at the baseline
    LINE_W = 2.5
    SO_FAR = "so far"  # beside the last point while it is still filling up
    NOUN = "point"
    _always_tracks = True  # the hover dot follows the mouse

    index_clicked = Signal(int)  # a point was clicked: its index in the whole series

    def __init__(
        self,
        color: str = theme.CORAL,
        parent: QWidget | None = None,
        empty_text: str = "No plays yet",
        *,
        scale: bool = True,
        min_step: float = 0,
    ) -> None:
        super().__init__(parent)
        self.color = QColor(color)
        self.empty_text = empty_text
        self.scale = scale
        self.min_step = min_step
        self.values: list[float] = []
        self.labels: list[str] = []
        self.tips: list[str] = []
        self.partial_last = False
        self._hover = -1  # the point under the mouse, among those shown
        self._version = 0
        self._cache: tuple[tuple, dict] | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(
        self,
        values: Sequence[float],
        labels: Sequence[str],
        *,
        unit: str = "",
        partial_last: bool = False,
        tips: Sequence[str] | None = None,
    ) -> None:
        """Hovering a point shows its own line: `tips` when given, else "label: value unit"."""
        self.values = list(values)
        self.labels = list(labels)
        self.partial_last = partial_last and bool(self.values)
        suffix = f" {unit}" if unit else ""
        self.tips = list(tips) if tips is not None else [
            f"{lbl}: {v:,.0f}{suffix}" for lbl, v in zip(self.labels, self.values, strict=False)
        ]  # fmt: skip
        if self.partial_last and self.tips:
            self.tips[-1] += " so far"
        self.setAccessibleDescription(spoken(self.tips))
        self._hover = -1
        self._version += 1
        self.update()

    # Layout -------------------------------------------------------------------------

    def scale_room(self) -> float:
        """Width left of the plot for the scale numbers: room for the widest one."""
        if not self.scale:
            return 0
        ticks = axis_ticks(max(self.values, default=0))
        widest = QFontMetrics(small_font(self)).horizontalAdvance(f"{ticks[-1]:,}") if ticks else 0
        return max(self.SCALE_ROOM, widest + 8)

    def right_room(self) -> float:
        """Room right of the plot for half the newest label, so it sits centered under its
        point: pulled left to fit, it crowded out its neighbor and left an uneven gap."""
        if not self.labels:
            return 0
        half = (QFontMetrics(self.font()).horizontalAdvance(self.labels[-1]) + 1) / 2
        return max(half - self.PAD, 0)

    def _plot(self) -> QRectF:
        left = self.scale_room()
        height = self.height() - self.LABEL_H - 4 - self.TOP_ROOM
        width = self.width() - left - self.right_room()
        return QRectF(left, self.TOP_ROOM, max(width, 1), max(height, 0))

    def first_shown(self) -> int:
        """The oldest point on screen: 0, unless `min_step` leaves room for only the newest."""
        if not self.min_step or not self.values:
            return 0
        fits = int(max(self._plot().width() - 2 * self.PAD, 0) // self.min_step) + 1
        return max(len(self.values) - fits, 0)

    def shown(self) -> list[float]:
        return self.values[self.first_shown() :]

    def ticks(self) -> list[int]:
        """The scale lines for the points on screen, the top one at or above the highest."""
        return list(self._geometry()["ticks"])

    def y_for(self, value: float) -> float:
        geometry = self._geometry()
        plot = geometry["plot"]
        return plot.bottom() - plot.height() * value / geometry["top"]

    def points(self) -> list[QPointF]:
        """One point per period on screen, oldest first; a lone one sits in the middle."""
        return list(self._geometry()["points"])

    def line_path(self) -> QPainterPath:
        """The whole curve, solid and dashed pieces together."""
        return self._geometry()["line"]

    def _geometry(self) -> dict:
        """The points and paths, built once per series and size (hovering repaints often)."""
        key = (self.width(), self.height(), self._version)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, self._build())
        return self._cache[1]

    def _build(self) -> dict:
        plot = self._plot()
        values = self.shown()
        n = len(values)
        ticks = axis_ticks(max(values, default=0))
        top = ticks[-1] if ticks else (max(values, default=0) or 1)
        geometry: dict = {"plot": plot, "first": self.first_shown(), "ticks": ticks,
                          "top": top, "peak": max(values, default=0), "points": [],
                          "line": QPainterPath(), "solid": QPainterPath(),
                          "dashed": QPainterPath(), "area": QPainterPath()}  # fmt: skip

        def y_for(value: float) -> float:
            return plot.bottom() - plot.height() * value / top

        if n == 0 or plot.height() <= 0:
            return geometry
        if n == 1:
            geometry["points"] = [QPointF(plot.center().x(), y_for(values[0]))]
            return geometry
        left, width = plot.left() + self.PAD, plot.width() - 2 * self.PAD
        if width <= 0:  # narrower than its own margins, before a layout has its width
            return geometry
        step = width / (n - 1)
        points = [QPointF(left + i * step, y_for(v)) for i, v in enumerate(values)]
        tangents = monotone_tangents([p.y() for p in points], step)

        def piece(path: QPainterPath, i: int) -> None:
            a, b = points[i], points[i + 1]
            path.cubicTo(
                QPointF(a.x() + step / 3, a.y() + tangents[i] * step / 3),
                QPointF(b.x() - step / 3, b.y() - tangents[i + 1] * step / 3),
                b,
            )

        solid_end = n - 2 if self.partial_last else n - 1  # pieces drawn solid
        line, solid = QPainterPath(points[0]), QPainterPath(points[0])
        for i in range(n - 1):
            piece(line, i)
            if i < solid_end:
                piece(solid, i)
        geometry.update(points=points, line=line, solid=solid)
        # One fill under the whole curve: a fainter fill of its own under the period still
        # filling up left a hard seam where they met. Its dashed line says it instead.
        base = plot.bottom()
        area = QPainterPath(line)
        area.lineTo(points[-1].x(), base)
        area.lineTo(points[0].x(), base)
        area.closeSubpath()
        geometry["area"] = area
        if self.partial_last:
            dashed = QPainterPath(points[-2])
            piece(dashed, n - 2)
            geometry["dashed"] = dashed
            geometry["so_far"] = self._so_far_box(plot, points)
        return geometry

    def _so_far_box(self, plot: QRectF, points: list[QPointF]) -> QRectF | None:
        """Where "so far" goes: just left of the hollow end dot, on the side of it the
        dashed line doesn't come from (under it after a drop, over it after a rise), so
        the period still filling up never reads as a sudden fall."""
        metrics = QFontMetrics(small_font(self))
        width, height = metrics.horizontalAdvance(self.SO_FAR) + 2, metrics.height()
        end, before = points[-1], points[-2]
        right = end.x() - 7
        if right - width < plot.left() + 2:
            return None  # too narrow to say it; the dashes and the hover text still do
        if before.y() <= end.y():  # a drop (or level): the line arrives from above
            top = min(end.y() + 3, plot.bottom() - height - 1)
        else:  # a rise: the line arrives from below
            top = max(end.y() - 3 - height, plot.top() - self.TOP_ROOM)
        return QRectF(right - width, top, width, height)

    def so_far_box(self) -> QRectF | None:
        """The "so far" mark beside the last point, when it is still filling up."""
        return self._geometry().get("so_far")

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._cache = None  # the scale numbers' width moves the plot
        super().changeEvent(event)

    # Hover --------------------------------------------------------------------------

    def index_at(self, x: float) -> int:
        """The point nearest `x` among those shown, or -1 over the scale numbers."""
        points = self.points()
        if not points or x < self._geometry()["plot"].left():
            return -1
        return min(range(len(points)), key=lambda i: abs(points[i].x() - x))

    def tip_at(self, x: float) -> str:
        index = self.index_at(x)
        tips = self.tips[self._geometry()["first"] :]
        return tips[index] if 0 <= index < len(tips) else ""

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tip_at(event.pos().x())
            if text:
                QToolTip.showText(event.globalPos(), plain_tip(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _hit(self, x: float) -> int:
        """The point nearest `x`, as its index in the whole series, when it has something
        behind it (a period with no plays doesn't)."""
        shown = self.index_at(x)
        if shown < 0:
            return -1
        index = self._geometry()["first"] + shown
        return index if self.values[index] else -1

    def _selectable(self) -> list[int]:
        first = self._geometry()["first"]
        return [first + i for i, value in enumerate(self.shown()) if value]

    def _tip_for(self, index: int) -> tuple[str, QPoint]:
        points = self.points()
        i = index - self._geometry()["first"]
        if not 0 <= i < len(points) or index >= len(self.tips):
            return "", QPoint()
        return self.tips[index], QPoint(int(points[i].x()), int(points[i].y()))

    def _focus_moved(self) -> None:
        shown = self._focus - self._geometry()["first"]
        if self.clickable and self.hasFocus() and 0 <= shown < len(self.points()):
            self._hover = shown  # the dot and the guide line, as under the mouse
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        index = self.index_at(event.position().x())
        if index != self._hover:
            self._hover = index
            self.update()
            if QToolTip.isVisible():  # follow the dot instead of naming the last point
                text = self.tip_at(event.position().x())
                if text:
                    QToolTip.showText(event.globalPosition().toPoint(), plain_tip(text), self)
                else:
                    QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    # Drawing ------------------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        geometry = self._geometry()
        points = geometry["points"]
        muted = QColor(theme.MUTED)
        if not points:
            painter.setPen(muted)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        plot = geometry["plot"]
        painter.setFont(small_font(self))
        grid = QColor(theme.LINE)
        painter.fillRect(QRectF(plot.left(), plot.bottom(), plot.width(), 1), grid)
        for tick in geometry["ticks"]:
            y = plot.bottom() - plot.height() * tick / geometry["top"]
            painter.fillRect(QRectF(plot.left(), y, plot.width(), 1), grid)
            if self.scale:
                painter.setPen(muted)
                painter.drawText(
                    QRectF(0, y - 8, plot.left() - 6, 16),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"{tick:,}",
                )
        if len(points) > 1 and geometry["peak"]:
            peak = min(p.y() for p in points)
            fade = QLinearGradient(0, peak, 0, plot.bottom())
            strong, clear = QColor(self.color), QColor(self.color)
            strong.setAlphaF(self.FILL)
            clear.setAlphaF(0)
            fade.setColorAt(0, strong)
            fade.setColorAt(1, clear)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fade)
            painter.drawPath(geometry["area"])
        painter.setBrush(Qt.BrushStyle.NoBrush)
        line = QPen(self.color, self.LINE_W, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin)  # fmt: skip
        painter.setPen(line)
        painter.drawPath(geometry["solid"])
        if self.partial_last and len(points) > 1:
            line.setStyle(Qt.PenStyle.DashLine)
            line.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(line)
            painter.drawPath(geometry["dashed"])
        surface = QColor(theme.SURFACE)
        if len(points) == 1 or self.partial_last:
            # A lone period, or the one still filling up (hollow), gets a dot of its own.
            painter.setPen(QPen(self.color, 2))
            painter.setBrush(surface if self.partial_last else self.color)
            painter.drawEllipse(points[-1], 3.5, 3.5)
        so_far = geometry.get("so_far")
        if so_far is not None:
            painter.setPen(muted)
            painter.drawText(so_far, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             self.SO_FAR)  # fmt: skip
        if 0 <= self._hover < len(points):
            dot = points[self._hover]
            painter.fillRect(QRectF(dot.x() - 0.5, plot.top(), 1, plot.height()), grid)
            painter.setPen(QPen(surface, 2))
            painter.setBrush(self.color)
            painter.drawEllipse(dot, 5, 5)
        if self.clickable and self.hasFocus():
            shown = self._focus - geometry["first"]
            if 0 <= shown < len(points):  # the keyboard's choice, ringed
                painter.setPen(self._ring_pen())
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(points[shown], 8, 8)
        painter.setFont(self.font())
        painter.setPen(muted)
        for box, align, text in self.axis_labels():
            painter.drawText(box, align, text)

    def axis_labels(self) -> list[tuple[QRectF, Qt.AlignmentFlag, str]]:
        """Where the labels under the points go: every one when they fit, else every
        second, third, ... counted back from the newest, which is always named. Each is
        centered on its point but kept inside the widget, and one that would crowd its
        neighbor is left out."""
        geometry = self._geometry()
        points = geometry["points"]
        labels = self.labels[geometry["first"] :]
        if not points or not labels:
            return []
        metrics = QFontMetrics(self.font())
        widths = [metrics.horizontalAdvance(text) + 1 for text in labels]
        pitch = points[1].x() - points[0].x() if len(points) > 1 else self.width()
        step = max(1, math.ceil((max(widths) + self.LABEL_GAP) / max(pitch, 1)))
        y = geometry["plot"].bottom() + 4
        center = Qt.AlignmentFlag.AlignHCenter
        boxes: list[tuple[QRectF, Qt.AlignmentFlag, str]] = []
        limit = math.inf  # the left edge of the label placed before, to the right
        for i in range(min(len(points), len(labels)) - 1, -1, -step):
            text, width = labels[i], widths[i]
            left = min(max(points[i].x() - width / 2, 0), self.width() - width)
            if not text or left + width + self.LABEL_GAP > limit or left < 0:
                continue
            boxes.append((QRectF(left, y, width, self.LABEL_H), center, text))
            limit = left
        return boxes[::-1]


class Sparkline(QWidget):
    """A tiny line of a few values, oldest first, with a dot on the newest."""

    def __init__(self, color: str = theme.LILAC) -> None:
        super().__init__()
        self.color = QColor(color)
        self.values: list[float] = []
        # 84 px wide where there's room, down to 48 in a narrow tile (2.5).
        self.setMinimumSize(48, 30)
        self.setMaximumSize(84, 30)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(84, 30)

    def set_values(self, values: Sequence[float]) -> None:
        self.values = list(values)
        self.setVisible(len(self.values) > 1)
        self.update()

    def points(self) -> list[QPointF]:
        if len(self.values) < 2:
            return []
        low, high = min(self.values), max(self.values)
        span = (high - low) or 1.0
        width, height = self.width() - 6, self.height() - 6
        step = width / (len(self.values) - 1)
        return [
            QPointF(3 + i * step, 3 + height - (v - low) / span * height)
            for i, v in enumerate(self.values)
        ]

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if not self.points():
            return
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()  # also when drawing fails: an open painter outlived the widget

    def _paint(self, painter: QPainter) -> None:
        points = self.points()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self.color, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPolyline(QPolygonF(points))
        painter.setBrush(self.color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(points[-1], 3, 3)


class LeanBar(QWidget):
    """One horizontal bar from a zero line: negative goes left, positive right.

    Bars in a group share `low` and `high` (the group's range, including 0), so zero
    sits where the data needs it: at the right edge when every value is negative.
    `usual`, when given, is marked with a dashed line (my usual difference from MAL).
    """

    MARGIN = 2

    clicked = Signal()  # a click, once a page has said a row can be opened

    def __init__(
        self,
        value: float,
        low: float,
        high: float,
        color: str = theme.LILAC,
        usual: float | None = None,
    ) -> None:
        super().__init__()
        self._clickable = False
        self._pressed = False
        self.value = value
        self.usual = usual
        self.low = min(low, 0.0, usual if usual is not None else 0.0)
        self.high = max(high, 0.0, usual if usual is not None else 0.0)
        self.color = QColor(color)
        self.setMinimumWidth(60)
        self.setFixedHeight(16)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_clickable(self, on: bool = True) -> None:
        """A bar that opens what is behind its row (the name beside it takes the keyboard)."""
        self._clickable = on
        if on:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._pressed = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self._pressed and self._clickable and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        self._pressed = False
        super().mouseReleaseEvent(event)

    def _x(self, value: float) -> float:
        usable = self.width() - 2 * self.MARGIN
        return self.MARGIN + (value - self.low) / (self.high - self.low) * usable

    def bar_rect(self) -> QRectF:
        if self.high == self.low:
            return QRectF()
        zero, end = self._x(0.0), self._x(self.value)
        return QRectF(min(zero, end), 3, abs(end - zero), self.height() - 6)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)  # LeanAxis draws its own labels here instead
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.high == self.low:
            return
        edge = QColor(theme.EDGE)
        if type(self) is LeanBar:
            # A faint track the whole width, so a row reads across from its name to its
            # bar even when the bar sits at the far end (2.4).
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.RAISED))
            painter.drawRoundedRect(QRectF(0, 3, self.width(), self.height() - 6), 4, 4)
        painter.fillRect(QRectF(self._x(0.0) - 0.5, 0, 1, self.height()), edge)
        if self.usual is not None:
            painter.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
            x = self._x(self.usual)
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        rect = self.bar_rect()
        if rect.width() >= 1:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.color)
            painter.drawRoundedRect(rect, 4, 4)


class LeanAxis(LeanBar):
    """The labels over a column of LeanBars: "MAL" at zero and "usual" at the dashed line."""

    def __init__(self, low: float, high: float, usual: float | None = None) -> None:
        super().__init__(0.0, low, high, usual=usual)

    BOX = 60  # each label's box, in pixels

    def label_boxes(self) -> list[tuple[QRectF, Qt.AlignmentFlag, str]]:
        """Where "MAL" and "usual" go: on their lines, but never past either edge."""
        if self.high == self.low:
            return []
        labels = [(self._x(0.0), "MAL")]
        if self.usual is not None:
            labels.append((self._x(self.usual), "usual"))
        if len(labels) == 2 and abs(labels[0][0] - labels[1][0]) < 44:
            # Too close to center both: each label moves to the outer side of its line.
            (x0, t0), (x1, t1) = sorted(labels)
            labels = [(x0 - self.BOX / 2, t0), (x1 + self.BOX / 2, t1)]
        boxes = []
        for x, text in labels:
            left = min(max(x - self.BOX / 2, 0), self.width() - self.BOX)
            # Text keeps to the side of its box nearest its line (zero is often at an edge).
            offset = x - left
            if offset < self.BOX / 4:
                align = Qt.AlignmentFlag.AlignLeft
            elif offset > self.BOX * 3 / 4:
                align = Qt.AlignmentFlag.AlignRight
            else:
                align = Qt.AlignmentFlag.AlignHCenter
            boxes.append((QRectF(left, 0, self.BOX, 16), align, text))
        return boxes

    def _paint(self, painter: QPainter) -> None:  # LeanBar.paintEvent ends the painter
        painter.setFont(small_font(self))
        painter.setPen(QColor(theme.MUTED))
        for box, align, text in self.label_boxes():
            painter.drawText(box, align | Qt.AlignmentFlag.AlignVCenter, text)


def band_tip(
    band: charts.Band, crowd: str = "MAL", noun: str = "show", scores: str = "scores"
) -> str:
    count = f"1 {noun}" if band.shows == 1 else f"{band.shows} {noun}s"
    places = 1 if band.mal_to - band.mal_from >= 0.5 else 2
    text = (
        f"{crowd} {band.mal_from:.{places}f} to {band.mal_to:.{places}f}: {count}. "
        f"You average {band.average:.2f}"
    )
    if band.middle:
        low, high = band.middle
        return f"{text}, and the middle half of your {scores} is {low:g} to {high:g}."
    return text + "."


class BandChart(QWidget):
    """My average score for each band of the crowd's average, against the "same as" line:
    MAL scores out of 10 on Anime, Hardcover stars out of 5 on Books.

    The bar behind each dot covers the middle half of my scores in that band. Dots for
    bands with few titles are smaller. Hovering a band explains it in words.
    """

    LEFT, BOTTOM, TOP, RIGHT = 30, 40, 24, 10

    def __init__(
        self,
        color: str = theme.LILAC,
        empty_text: str = "No scores yet",
        *,
        crowd: str = "MAL",
        top: int = 10,
        noun: str = "show",
        scores: str = "scores",
    ) -> None:
        super().__init__()
        self.color = QColor(color)
        self.empty_text = empty_text
        self.crowd, self.noun, self.scores = crowd, noun, scores
        self.top = top
        room = top / 20  # so the lowest and highest score aren't cut off
        self.Y_LO, self.Y_HI = (1 if top == 10 else 0.5) - room, top + room
        self.bands: list[charts.Band] = []
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_bands(self, bands: Sequence[charts.Band]) -> None:
        self.bands = list(bands)
        self.update()

    def x_range(self) -> tuple[float, float]:
        return min(b.mal_from for b in self.bands), max(b.mal_to for b in self.bands)

    def y_ticks(self) -> list[int]:
        ticks = list(range(2, 11, 2)) if self.top == 10 else list(range(1, self.top + 1))
        # A short chart keeps every other one, so the numbers never touch.
        gap = (self.height() - self.BOTTOM - self.TOP) / max(len(ticks), 1)
        return ticks[::2] if 0 < gap < 22 else ticks

    def x_ticks(self) -> list[float]:
        lo, hi = self.x_range()
        step = 1.0 if hi - lo >= 2.5 else 0.5
        first = math.ceil(lo / step) * step
        return [first + i * step for i in range(int((hi - first) / step + 1e-9) + 1)]

    def point(self, mal: float, score: float) -> tuple[float, float]:
        """Widget coordinates for a MAL mean and a score."""
        lo, hi = self.x_range()
        width = max(self.width() - self.LEFT - self.RIGHT, 1)
        height = max(self.height() - self.BOTTOM - self.TOP, 1)
        x = self.LEFT + (mal - lo) / max(hi - lo, 1e-9) * width  # one zero-width band
        y = self.TOP + (self.Y_HI - score) / (self.Y_HI - self.Y_LO) * height
        return x, y

    def _center(self, band: charts.Band) -> tuple[float, float]:
        return self.point((band.mal_from + band.mal_to) / 2, band.average)

    def tip_at(self, x: float) -> str:
        if not self.bands:
            return ""
        band = min(self.bands, key=lambda b: abs(self._center(b)[0] - x))
        return band_tip(band, self.crowd, self.noun, self.scores)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tip_at(event.pos().x())
            if text:
                QToolTip.showText(event.globalPos(), plain_tip(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = QColor(theme.MUTED)
        if not self.bands:
            painter.setPen(muted)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        lo, hi = self.x_range()
        left, right = self.LEFT, self.width() - self.RIGHT
        top, bottom = self.point(lo, self.Y_HI)[1], self.point(lo, self.Y_LO)[1]
        grid = QColor(theme.LINE)
        painter.setFont(small_font(self, 12))
        for score in self.y_ticks():
            _, y = self.point(lo, score)
            painter.fillRect(QRectF(left, y, right - left, 1), grid)
            painter.setPen(muted)
            painter.drawText(
                QRectF(0, y - 8, left - 6, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(score),
            )
        for mark in self.x_ticks():
            x, _ = self.point(mark, self.Y_LO)
            painter.setPen(muted)
            painter.drawText(
                QRectF(x - 16, bottom + 4, 32, 16), Qt.AlignmentFlag.AlignHCenter, f"{mark:g}"
            )
        painter.drawText(
            QRectF(0, 0, 200, 16),
            Qt.AlignmentFlag.AlignLeft,
            "Your score" if self.scores == "scores" else f"Your {self.scores}",
        )
        painter.drawText(
            QRectF(left, self.height() - 16, right - left, 16),
            Qt.AlignmentFlag.AlignHCenter,
            "MAL mean" if self.crowd == "MAL" else f"{self.crowd} average",
        )
        # Where my score would equal MAL's, dashed so it reads as a guide, not data.
        edge = QColor(theme.EDGE)
        painter.setPen(QPen(edge, 1.5, Qt.PenStyle.DashLine))
        start, end = max(lo, self.Y_LO), min(hi, self.Y_HI)
        painter.drawLine(QPointF(*self.point(start, start)), QPointF(*self.point(end, end)))
        painter.setPen(muted)
        ex, ey = self.point(end, end)
        painter.drawText(
            QRectF(ex - 140, max(ey - 18, top - 20), 138, 16),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"same as {self.crowd}",
        )
        # The middle half of my scores per band, then my average as a line and dots.
        spread = QColor(self.color)
        spread.setAlpha(110)
        painter.setPen(QPen(spread, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for band in self.bands:
            if band.middle:
                x, _ = self._center(band)
                _, y_low = self.point(lo, band.middle[0])
                _, y_high = self.point(lo, band.middle[1])
                painter.drawLine(QPointF(x, y_low), QPointF(x, y_high))
        centers = [QPointF(*self._center(b)) for b in self.bands]
        painter.setPen(QPen(self.color, 2))
        painter.drawPolyline(QPolygonF(centers))
        painter.setPen(QPen(QColor(theme.SURFACE), 2))
        painter.setBrush(self.color)
        for band, center in zip(self.bands, centers, strict=True):
            radius = 4.5 if band.shows >= charts.MIDDLE_MIN_SHOWS else 3.0
            painter.drawEllipse(center, radius, radius)


class CalendarChart(_Clickable, QWidget):
    """A year of days: weeks as columns, the days of the week as rows, each day colored
    on the coral scale by its plays (taste.musicstats.Calendar), a month named over each
    month's first week, and a legend. A day with no plays is a faint track.

    A day you can click is one with plays; its index is the day's number in the year
    (0 for Jan 1). Hovering any day says its date and plays. The layout is built once per
    calendar and size.
    """

    NOUN = "day"
    _NAV_KEYS = (*_Clickable._NAV_KEYS, Qt.Key.Key_Up, Qt.Key.Key_Down)
    _always_tracks = True  # the outline of the day under the mouse

    LABEL_H = 18  # month names over the weeks
    DAY_ROOM = 34  # the day names left of them
    LEGEND_H = 24
    GAP = 3
    LEVEL_ALPHA = (0.0, 0.30, 0.52, 0.76, 1.0)  # coral's strength at each level
    MAX_TALL = 1.5  # a cell is never taller than this many times its width

    index_clicked = Signal(int)  # a day with plays was clicked: its number in the year

    def __init__(
        self,
        color: str = theme.CORAL,
        parent: QWidget | None = None,
        empty_text: str = "No plays yet",
    ) -> None:
        super().__init__(parent)
        self.color = QColor(color)
        self.empty_text = empty_text
        self.calendar: musicstats.Calendar | None = None
        self._hover = -1
        self._version = 0
        self._cache: tuple[tuple, dict] | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(self.LABEL_H + 2 + 7 * 14 + 6 * self.GAP + self.LEGEND_H + 6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_calendar(self, calendar: musicstats.Calendar | None) -> None:
        self.calendar = calendar
        self._hover = -1
        self._focus = -1
        self._version += 1
        if calendar is not None and calendar.year and calendar.days:
            busiest = max(calendar.days, key=lambda d: (calendar.days[d], d))
            self.setAccessibleDescription(
                f"Listening calendar for {calendar.year}: {calendar.total:,} plays on "
                f"{len(calendar.days):,} days. Busiest day: {musicstats.day_name(busiest)} "
                f"with {calendar.days[busiest]:,} plays."
            )
        else:
            self.setAccessibleDescription("")
        self.update()

    # Layout -------------------------------------------------------------------------

    def _has_days(self) -> bool:
        return self.calendar is not None and bool(self.calendar.days)

    def _geometry(self) -> dict:
        key = (self.width(), self.height(), self._version)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, self._build())
        return self._cache[1]

    def _build(self) -> dict:
        geometry: dict = {"cells": {}, "weeks": [], "plot": QRectF(), "size": (0.0, 0.0)}
        if not self._has_days() or self.calendar is None:
            return geometry
        grid = self.calendar.grid()
        plot = QRectF(
            self.DAY_ROOM,
            self.LABEL_H + 2,
            max(self.width() - self.DAY_ROOM, 1),
            max(self.height() - self.LABEL_H - 2 - self.LEGEND_H, 1),
        )
        width = max((plot.width() - self.GAP * (len(grid) - 1)) / len(grid), 1)
        height = max((plot.height() - self.GAP * 6) / 7, 1)
        height = min(height, width * self.MAX_TALL)
        first = date.fromisoformat(self.calendar.first_day)
        cells: dict[int, QRectF] = {}
        for column, week in enumerate(grid):
            for row, day in enumerate(week):
                if day:
                    n = (date.fromisoformat(day) - first).days
                    cells[n] = QRectF(
                        plot.left() + column * (width + self.GAP),
                        plot.top() + row * (height + self.GAP),
                        width,
                        height,
                    )
        geometry.update(cells=cells, weeks=grid, plot=plot, size=(width, height))
        return geometry

    def day_of(self, index: int) -> str:
        """The day at an index (its number in the year), as 'YYYY-MM-DD'."""
        if self.calendar is None or not self.calendar.year:
            return ""
        return (date.fromisoformat(self.calendar.first_day) + timedelta(index)).isoformat()

    def index_of(self, day: str) -> int:
        assert self.calendar is not None
        return (date.fromisoformat(day) - date.fromisoformat(self.calendar.first_day)).days

    def cell_rect(self, day: str) -> QRectF | None:
        """Where a day is drawn, or None when it isn't (outside the year, or not yet)."""
        if not self._has_days() or self.calendar is None:
            return None
        return self._geometry()["cells"].get(self.index_of(day))

    def _index_at(self, pos: QPointF) -> int:
        """The day under a point, whatever its plays (half a gap counts for the cell beside)."""
        found = self._geometry()
        if not found["cells"]:
            return -1
        plot, (width, height) = found["plot"], found["size"]
        weeks = found["weeks"]
        if pos.x() < plot.left() or pos.y() < plot.top():
            return -1
        column = int((pos.x() - plot.left()) // (width + self.GAP))
        row = int((pos.y() - plot.top()) // (height + self.GAP))
        if not (0 <= column < len(weeks) and 0 <= row < 7):
            return -1
        if pos.x() - plot.left() - column * (width + self.GAP) > width + self.GAP / 2:
            return -1
        if pos.y() - plot.top() - row * (height + self.GAP) > height + self.GAP / 2:
            return -1
        day = weeks[column][row]
        return self.index_of(day) if day else -1

    def month_labels(self) -> list[tuple[QRectF, str]]:
        """Each month's name over the week its first day is in, left out when it would run
        into the one before."""
        if not self._has_days() or self.calendar is None:
            return []
        metrics = QFontMetrics(small_font(self))
        labels: list[tuple[QRectF, str]] = []
        year = int(self.calendar.year)
        for month in range(1, 13):
            rect = self.cell_rect(f"{year}-{month:02d}-01")
            if rect is None:
                continue
            text = charts.MONTH_NAMES[month - 1]
            box = QRectF(rect.left(), 0, metrics.horizontalAdvance(text) + 2, self.LABEL_H)
            if labels and box.left() < labels[-1][0].right() + 4:
                continue
            labels.append((box, text))
        return labels

    def legend_swatches(self) -> list[tuple[QRectF, QColor]]:
        """The five colors from "no plays" to the busiest days, right-aligned at the bottom."""
        size, gap = 12.0, 3.0
        count = len(self.LEVEL_ALPHA)
        more = QFontMetrics(small_font(self)).horizontalAdvance("More")
        right = self.width() - 4 - more - 6
        left = right - count * size - (count - 1) * gap
        top = self.height() - self.LEGEND_H + (self.LEGEND_H - size) / 2
        return [
            (QRectF(left + i * (size + gap), top, size, size), self._level_color(i))
            for i in range(count)
        ]

    def _level_color(self, level: int) -> QColor:
        if level == 0:
            return QColor(theme.RAISED)
        color = QColor(self.color)
        color.setAlphaF(self.LEVEL_ALPHA[level])
        return color

    # Hover, click, keyboard ---------------------------------------------------------

    def tip_at(self, pos) -> str:
        index = self._index_at(QPointF(pos))
        if index < 0 or self.calendar is None:
            return ""
        day = self.day_of(index)
        return musicstats.day_tip(day, self.calendar.days.get(day, 0))

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tip_at(event.pos())
            if text:
                QToolTip.showText(event.globalPos(), plain_tip(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _has_plays(self, index: int) -> bool:
        return self.calendar is not None and self.calendar.days.get(self.day_of(index), 0) > 0

    def _hit_point(self, pos: QPointF) -> int:
        index = self._index_at(pos)
        return index if index >= 0 and self._has_plays(index) else -1

    def _hit(self, x: float) -> int:  # never used: _hit_point looks at both coordinates
        return -1

    def _selectable(self) -> list[int]:
        if not self._has_days() or self.calendar is None:
            return []
        return sorted(self.index_of(day) for day in self.calendar.days)

    def _tip_for(self, index: int) -> tuple[str, QPoint]:
        rect = self.cell_rect(self.day_of(index))
        if rect is None or self.calendar is None:
            return "", QPoint()
        day = self.day_of(index)
        return musicstats.day_tip(day, self.calendar.days.get(day, 0)), QPoint(
            int(rect.center().x()), int(rect.top())
        )

    def _move(self, key: int, here: int, pick: list[int]) -> int | None:
        """Up and Down: the day with plays before or after. Left and Right: a week or more
        back or on. Home and End: the first and last."""
        keys = Qt.Key
        if key == keys.Key_Up:
            return next((i for i in reversed(pick) if i < here), here)
        if key == keys.Key_Down:
            return next((i for i in pick if i > here), here)
        if key == keys.Key_Left:
            return next((i for i in reversed(pick) if i <= here - 7), here)
        if key == keys.Key_Right:
            return next((i for i in pick if i >= here + 7), here)
        if key == keys.Key_Home:
            return pick[0]
        if key == keys.Key_End:
            return pick[-1]
        return None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        index = self._index_at(event.position())
        if index != self._hover:
            self._hover = index
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    # Drawing ------------------------------------------------------------------------

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._cache = None
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = QColor(theme.MUTED)
        if not self._has_days() or self.calendar is None:
            painter.setPen(muted)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        found = self._geometry()
        width, height = found["size"]
        radius = min(width, height) * 0.22
        painter.setFont(small_font(self))
        painter.setPen(muted)
        for box, text in self.month_labels():
            painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        first_row = 0 if self.calendar.monday_first else 1  # Mon, Wed, and Fri sit on these rows
        for n, name in enumerate(("Mon", "Wed", "Fri")):
            top = found["plot"].top() + (first_row + 2 * n) * (height + self.GAP)
            painter.drawText(
                QRectF(0, top, self.DAY_ROOM - 6, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                name,
            )
        painter.setPen(Qt.PenStyle.NoPen)
        for index, rect in found["cells"].items():
            plays = self.calendar.days.get(self.day_of(index), 0)
            painter.setBrush(self._level_color(self.calendar.level(plays)))
            painter.drawRoundedRect(rect, radius, radius)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._hover in found["cells"]:
            outline = QColor(theme.TEXT)
            outline.setAlphaF(0.55)
            painter.setPen(QPen(outline, 1.5))
            painter.drawRoundedRect(found["cells"][self._hover], radius, radius)
        if self.clickable and self.hasFocus() and self._focus in found["cells"]:
            painter.setPen(self._ring_pen())
            ring = found["cells"][self._focus].adjusted(-1, -1, 1, 1)
            painter.drawRoundedRect(ring, radius, radius)
        self._paint_legend(painter, muted)

    def _paint_legend(self, painter: QPainter, muted: QColor) -> None:
        """ "Less", the five colors, "More": how to read a cell's color."""
        metrics = QFontMetrics(small_font(self))
        swatches = self.legend_swatches()
        baseline = swatches[0][0].center().y() + metrics.ascent() / 2 - 1
        painter.setPen(muted)
        painter.drawText(
            QPointF(swatches[0][0].left() - 6 - metrics.horizontalAdvance("Less"), baseline), "Less"
        )
        painter.drawText(QPointF(swatches[-1][0].right() + 6, baseline), "More")
        painter.setPen(Qt.PenStyle.NoPen)
        for rect, color in swatches:
            painter.setBrush(color)
            painter.drawRoundedRect(rect, 3, 3)


class TrendChart(_Clickable, QWidget):
    """My average score by year, one line per medium in its color, on the 1 to 10 scale
    (Taste over time, taste.overview.TrendLine). A year with no point (too few ratings)
    keeps its place on the axis, and a line crosses it dashed.

    Hovering a year names every line's average and count there; clicking a point opens
    the titles behind it. Points are numbered across the lines, in order: `point_key(i)`
    says which line and year, and `index_for` goes the other way.
    """

    NOUN = "point"
    _NAV_KEYS = (*_Clickable._NAV_KEYS, Qt.Key.Key_Up, Qt.Key.Key_Down)
    _always_tracks = True

    LEGEND_H = 22
    LABEL_H = 18
    SCALE_ROOM = 28
    PAD = 18  # the first and last year sit this far in, so their dots and labels aren't cut off
    TOP_ROOM = 8
    REACH = 16  # how close a click must be to a point
    LINE_W = 2.5

    index_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None, empty_text: str = "") -> None:
        super().__init__(parent)
        self.empty_text = empty_text or (
            f"A line needs {overview.MIN_RATINGS_PER_YEAR} or more ratings in a year. "
            "Rate a few more and it shows up here."
        )
        self.lines: list[overview.TrendLine] = []
        self._flat: list[tuple[int, overview.TrendPoint]] = []  # (line number, point)
        self._hover = ""  # the year under the mouse
        self._version = 0
        self._cache: tuple[tuple, dict] | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_lines(self, lines: Sequence[overview.TrendLine]) -> None:
        self.lines = list(lines)
        self._flat = [(n, p) for n, line in enumerate(self.lines) for p in line.points]
        self._hover = ""
        self._focus = -1
        self._version += 1
        self.setAccessibleDescription(
            "; ".join(
                f"{line.label}: " + ", ".join(f"{p.year} {p.average:g}" for p in line.points)
                for line in self.lines
            )
        )
        self.update()

    def color_of(self, line: overview.TrendLine) -> QColor:
        return QColor(ACCENTS.get(line.kind, theme.LILAC))

    def point_key(self, index: int) -> tuple[str, str]:
        n, point = self._flat[index]
        return self.lines[n].kind, point.year

    def index_for(self, kind: str, year: str) -> int:
        for i in range(len(self._flat)):
            if self.point_key(i) == (kind, year):
                return i
        return -1

    # Layout -------------------------------------------------------------------------

    def _years(self) -> list[int]:
        return sorted({int(p.year) for _, p in self._flat})

    def _range(self) -> tuple[int, int]:
        """The scores the axis covers: the data with half a point of air, always at least
        four points tall, kept inside 1 to 10, with whole-number ticks."""
        values = [p.average for _, p in self._flat]
        low, high = max(1, math.floor(min(values) - 0.5)), min(10, math.ceil(max(values) + 0.5))
        while high - low < 4:
            if low > 1:
                low -= 1
            if high - low < 4 and high < 10:
                high += 1
        return low, high

    def ticks(self) -> list[int]:
        if not self._flat:
            return []
        low, high = self._range()
        return list(range(low, high + 1, 1 if high - low <= 6 else 2))

    def _plot(self) -> QRectF:
        top = self.LEGEND_H + self.TOP_ROOM
        return QRectF(
            self.SCALE_ROOM,
            top,
            max(self.width() - self.SCALE_ROOM, 1),
            max(self.height() - top - self.LABEL_H - 4, 1),
        )

    def _geometry(self) -> dict:
        key = (self.width(), self.height(), self._version)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, self._build())
        return self._cache[1]

    def _x_for(self, year: int, plot: QRectF) -> float:
        years = self._years()
        if len(years) == 1:
            return plot.center().x()
        span = years[-1] - years[0]
        return plot.left() + self.PAD + (year - years[0]) / span * (plot.width() - 2 * self.PAD)

    def _build(self) -> dict:
        plot = self._plot()
        geometry: dict = {"plot": plot, "points": [], "ticks": []}
        if not self._flat:
            return geometry
        low, high = self._range()

        def y_for(score: float) -> float:
            return plot.bottom() - plot.height() * (score - low) / (high - low)

        geometry["points"] = [
            QPointF(self._x_for(int(p.year), plot), y_for(p.average)) for _, p in self._flat
        ]
        geometry["ticks"] = [(t, y_for(t)) for t in self.ticks()]
        return geometry

    def points(self) -> list[QPointF]:
        """One position per point, line by line, oldest year first."""
        return list(self._geometry()["points"])

    def year_labels(self) -> list[tuple[QRectF, str]]:
        """A label under every year when they fit, else every second, third, ... counted
        back from the newest."""
        years = self._years()
        if not years:
            return []
        plot = self._geometry()["plot"]
        width = QFontMetrics(self.font()).horizontalAdvance("2026") + 1
        every = list(range(years[0], years[-1] + 1))
        shown = every
        if len(every) > 1:
            pitch = (self._x_for(years[-1], plot) - self._x_for(years[0], plot)) / (len(every) - 1)
            step = max(1, math.ceil((width + 12) / max(pitch, 1)))
            shown = every[::-1][::step][::-1]
        y = plot.bottom() + 4
        return [
            (QRectF(self._x_for(year, plot) - width / 2, y, width, self.LABEL_H), str(year))
            for year in shown
        ]

    # Hover, click, keyboard ---------------------------------------------------------

    def _nearest_year(self, x: float) -> str:
        plot = self._geometry()["plot"]
        years = self._years()
        if not years or x < plot.left():
            return ""
        return str(min(years, key=lambda y: abs(self._x_for(y, plot) - x)))

    def tip_for_year(self, year: str) -> str:
        found = [
            f"{line.label} {p.average:g} · {p.count:,} rated"
            for line in self.lines
            for p in line.points
            if p.year == year
        ]
        return "\n".join([year, *found]) if found else ""

    def tip_at(self, x: float) -> str:
        year = self._nearest_year(x)
        return self.tip_for_year(year) if year else ""

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tip_at(event.pos().x())
            if text:
                QToolTip.showText(event.globalPos(), plain_tip(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _hit_point(self, pos: QPointF) -> int:
        points = self.points()
        if not points:
            return -1
        best = min(range(len(points)), key=lambda i: math.hypot(*_delta(points[i], pos)))
        return best if math.hypot(*_delta(points[best], pos)) <= self.REACH else -1

    def _hit(self, x: float) -> int:  # never used: _hit_point looks at both coordinates
        return -1

    def _selectable(self) -> list[int]:
        return list(range(len(self._flat)))

    def _default_focus(self, pick: list[int]) -> int:
        first = [i for i, (n, _) in enumerate(self._flat) if n == 0]
        return first[-1] if first else pick[-1]

    def _tip_for(self, index: int) -> tuple[str, QPoint]:
        points = self.points()
        if not 0 <= index < len(points):
            return "", QPoint()
        year = self._flat[index][1].year
        return self.tip_for_year(year), QPoint(int(points[index].x()), int(points[index].y()))

    def _move(self, key: int, here: int, pick: list[int]) -> int | None:
        """Left and Right: along the line. Up and Down: to the line above or below, at the
        nearest year. Home and End: the line's first and last point."""
        keys = Qt.Key
        line, point = self._flat[here]
        same = [i for i, (n, _) in enumerate(self._flat) if n == line]
        if key == keys.Key_Left:
            return next((i for i in reversed(same) if i < here), here)
        if key == keys.Key_Right:
            return next((i for i in same if i > here), here)
        if key == keys.Key_Home:
            return same[0]
        if key == keys.Key_End:
            return same[-1]
        if key in (keys.Key_Up, keys.Key_Down):
            other = line + (-1 if key == keys.Key_Up else 1)
            options = [i for i, (n, _) in enumerate(self._flat) if n == other]
            if not options:
                return here
            year = int(point.year)

            def away(i: int) -> tuple[int, int]:  # the nearest year, the earlier on a tie
                found = int(self._flat[i][1].year)
                return abs(found - year), found

            return min(options, key=away)
        return None

    def _focus_moved(self) -> None:
        if self.clickable and self.hasFocus() and 0 <= self._focus < len(self._flat):
            self._hover = self._flat[self._focus][1].year  # the guide line, as under the mouse
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        year = self._nearest_year(event.position().x())
        if year != self._hover:
            self._hover = year
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self._hover:
            self._hover = ""
            self.update()
        super().leaveEvent(event)

    # Drawing ------------------------------------------------------------------------

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._cache = None
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = QColor(theme.MUTED)
        if not self._flat:
            painter.setPen(muted)
            painter.drawText(
                self.rect().adjusted(8, 0, -8, 0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.empty_text,
            )
            return
        found = self._geometry()
        plot, points = found["plot"], found["points"]
        grid = QColor(theme.LINE)
        painter.setFont(small_font(self))
        for tick, y in found["ticks"]:
            painter.fillRect(QRectF(plot.left(), y, plot.width(), 1), grid)
            painter.setPen(muted)
            painter.drawText(
                QRectF(0, y - 8, plot.left() - 6, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(tick),
            )
        if self._hover:
            hover_x = self._x_for(int(self._hover), plot)
            painter.fillRect(QRectF(hover_x - 0.5, plot.top(), 1, plot.height()), grid)
        self._paint_lines(painter, points)
        self._paint_legend(painter)
        painter.setFont(self.font())
        painter.setPen(muted)
        for box, text in self.year_labels():
            painter.drawText(box, Qt.AlignmentFlag.AlignHCenter, text)

    def _paint_lines(self, painter: QPainter, points: list[QPointF]) -> None:
        surface = QColor(theme.SURFACE)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for n, line in enumerate(self.lines):
            color = self.color_of(line)
            ids = [i for i, (m, _) in enumerate(self._flat) if m == n]
            pen = QPen(color, self.LINE_W, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)  # fmt: skip
            for a, b in zip(ids, ids[1:], strict=False):
                gap = int(self._flat[b][1].year) - int(self._flat[a][1].year) > 1
                pen.setStyle(Qt.PenStyle.DashLine if gap else Qt.PenStyle.SolidLine)
                painter.setPen(pen)
                painter.drawLine(points[a], points[b])
            painter.setPen(QPen(surface, 2))
            painter.setBrush(color)
            for i in ids:
                radius = 5.5 if self._flat[i][1].year == self._hover else 4.0
                painter.drawEllipse(points[i], radius, radius)
        if self.clickable and self.hasFocus() and 0 <= self._focus < len(points):
            painter.setPen(self._ring_pen())
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(points[self._focus], 9, 9)

    def _paint_legend(self, painter: QPainter) -> None:
        """A dot and a name for each line, along the top."""
        metrics = QFontMetrics(small_font(self))
        painter.setFont(small_font(self))
        x = float(self.SCALE_ROOM)
        for line in self.lines:
            need = 14 + metrics.horizontalAdvance(line.label)
            if x + need > self.width():
                break  # a narrow card names what fits; the colors are in the hover text too
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.color_of(line))
            painter.drawEllipse(QPointF(x + 4, self.LEGEND_H / 2), 4, 4)
            painter.setPen(QColor(theme.MUTED))
            baseline = self.LEGEND_H / 2 + metrics.ascent() / 2 - 1
            painter.drawText(QPointF(x + 14, baseline), line.label)
            x += 14 + metrics.horizontalAdvance(line.label) + 16


def _delta(a: QPointF, b: QPointF) -> tuple[float, float]:
    return a.x() - b.x(), a.y() - b.y()
