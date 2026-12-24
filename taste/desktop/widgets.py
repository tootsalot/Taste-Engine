"""Basic Qt widgets, plain-text labels, and shared layout helpers."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste.desktop import motion, theme

# The app's own progress lines: "page 3 of 40" or "details for candidates, 10 of 200".
# Anchored on those words, so a title like "Book 1 of 2" in a message never moves a bar,
# and at most nine digits, so a count always fits Qt's int.
_PROGRESS = re.compile(r"(?:\bpage |, )(\d{1,9}) of (\d{1,9})\b")


def progress_counts(message: str) -> tuple[int, int] | None:
    """(done, total) from a sync or refresh message, or None when it has no usable count.
    A total of 0 gives None, so the bar stays busy instead of reading as finished."""
    match = _PROGRESS.search(message)
    if match is None:
        return None
    done, total = int(match.group(1)), int(match.group(2))
    if total < 1:
        return None
    return min(done, total), total


def plain_tip(text: str) -> str:
    """Tooltip text shown exactly as written. Qt guesses whether a tooltip is rich text,
    so a title from an API that looks like markup would be drawn as markup; escaping it
    inside <qt> makes the guess irrelevant (the tooltip twin of label()'s plain text)."""
    if not text:
        return ""
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    # Never parse text as HTML: titles and artist names come from the internet
    # ("I <3 My Choppa" would otherwise turn into markup).
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def heading(text: str, size: int = 26) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)  # profile names are user input
    widget.setFont(theme.heading_font(size))
    return widget


def page_title(text: str) -> QLabel:
    """A page's title at the top left: Space Grotesk, the same size on every page."""
    return heading(text, theme.PAGE_TITLE_PX)


def card_title(text: str) -> QLabel:
    """A card's title: sentence case, semibold Inter, the first thing read in the card.
    Every card uses this one style, Settings included (the overhaul's mockups)."""
    widget = label(text, role="card-title")
    widget.setFont(theme.card_title_font())
    return widget


def section(text: str) -> QLabel:
    """A small spaced-out label inside a card or panel ("About", "Save"). Shown in
    capitals; the text itself stays as written. Card titles use card_title."""
    widget = label(text, role="section")
    font = QFont(theme.BODY_FAMILY)
    font.setPixelSize(12)
    font.setWeight(QFont.Weight.Bold)
    font.setCapitalization(QFont.Capitalization.AllUppercase)
    widget.setFont(font)
    return widget


class ClickLabel(QLabel):
    """Plain text that opens something when clicked (a genre's name on a chart): a pointing
    hand over it, and, when asked, a stop for Tab with Enter or Space to open it and a
    lilac outline while it has focus. Never markup."""

    clicked = Signal()

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._pressed = False
        self._clickable = False

    def set_clickable(self, on: bool = True, focus: bool = True) -> None:
        """`focus`: whether Tab stops here (the name does; a number beside it needn't)."""
        self._clickable = on
        if on:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        stop = Qt.FocusPolicy.TabFocus if on and focus else Qt.FocusPolicy.NoFocus
        self.setFocusPolicy(stop)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._pressed = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        inside = self.rect().contains(event.position().toPoint())
        if self._pressed and inside and self._clickable:
            self.clicked.emit()
        self._pressed = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        keys = (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        if event.key() in keys and self._clickable and self.focusPolicy() != Qt.FocusPolicy.NoFocus:
            self.clicked.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().paintEvent(event)
        if self.hasFocus() and self.focusPolicy() != Qt.FocusPolicy.NoFocus:
            painter = QPainter(self)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor(theme.LILAC), 2))
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 4, 4)
            finally:
                painter.end()


def elided(text: str, font: QFont, width: int) -> str:
    """`text` on one line of `width` pixels, ending in an ellipsis if it had to be cut."""
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, width)


class ElidedLabel(QLabel):
    """One line of plain text that gives up width when the row is tight, ending in "…"
    with the whole text in its tooltip, instead of pushing its row (and the page) wider.
    `text()` is always the whole text."""

    MIN_WIDTH = 60

    def __init__(
        self, text: str = "", role: str | None = None, min_width: int = MIN_WIDTH, lines: int = 1
    ) -> None:
        """`min_width`: what it keeps however tight the row gets (a short notice keeps
        its whole sentence while a longer one beside it shortens). `lines`: how many
        lines it may wrap to before the last one ends in "…" (a small tile's caption)."""
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            self.setProperty("role", role)
        self.lines = lines
        self.min_width = min_width
        self.setMinimumWidth(min_width)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.full = ""
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self.full = text
        self.updateGeometry()
        self._fit()

    def text(self) -> str:
        return self.full

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        hint = super().sizeHint()
        return QSize(self.fontMetrics().horizontalAdvance(self.full) + 4, hint.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(self.min_width, super().minimumSizeHint().height())

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt naming)
        return self.lines > 1

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt naming)
        if self.lines == 1:
            return -1
        shown = wrapped_lines(self.full, self.font(), max(width, 1), self.lines)
        return (shown.count("\n") + 1) * self.fontMetrics().lineSpacing()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._fit()

    def setToolTip(self, tip: str) -> None:  # noqa: N802 (Qt naming)
        """A tooltip set from outside (the status line's per-source times) wins; without
        one, the whole text shows on hover while it's shortened."""
        self.own_tip = tip
        self._fit()

    def _fit(self) -> None:
        width = max(self.width(), 1)
        if self.lines == 1:
            shown = elided(self.full, self.font(), width)
        else:
            shown = wrapped_lines(self.full, self.font(), width, self.lines)
        QLabel.setText(self, shown)
        cut = shown.split() != self.full.split()  # a line break alone isn't a cut
        tip = getattr(self, "own_tip", "")
        QLabel.setToolTip(self, tip or (plain_tip(self.full) if cut else ""))


def elided_lines(text: str, font: QFont, width: int, lines: int) -> str:
    """`text` if it fits in `lines` word-wrapped lines of `width`; otherwise cut to fit,
    with the last line ending in an ellipsis and lines joined by newlines (so a
    word-wrapping label shows exactly these).
    """
    metrics = QFontMetrics(font)
    room = lines * metrics.lineSpacing()
    # Whether it fits is asked the way a word-wrapping QLabel asks it. Measuring words one
    # by one in whole pixels said "two lines" for titles Linux then drew on three at 125%
    # and up (its glyph advances are fractional), and the third line was cut off.
    if _label_height(metrics, text, width) <= room:
        return text
    shown = wrapped_lines(text, font, width, lines)
    narrower = width
    while _label_height(metrics, shown, width) > room and narrower > max(width - 8, 1):
        narrower -= 1  # a line a pixel too wide for the label's own wrapping: shorten it
        shown = wrapped_lines(text, font, narrower, lines)
    return shown


def _label_height(metrics: QFontMetrics, text: str, width: int) -> int:
    """How tall a word-wrapping QLabel `width` wide draws `text` (what QLabel itself asks)."""
    bounds = QRect(0, 0, max(width, 1), 1_000_000)
    return metrics.boundingRect(bounds, Qt.TextFlag.TextWordWrap, text).height()


def _wrap(text: str, metrics: QFontMetrics, width: int) -> list[str]:
    wrapped: list[str] = []
    for word in text.split():
        trial = f"{wrapped[-1]} {word}" if wrapped else word
        if wrapped and metrics.horizontalAdvance(trial) <= width:
            wrapped[-1] = trial
        else:
            wrapped.append(word)
    return wrapped


def wrapped_lines(text: str, font: QFont, width: int, lines: int) -> str:
    """`text` broken into at most `lines` lines of `width` with newlines, the last one
    ending in an ellipsis when cut (for a label that doesn't wrap by itself)."""
    metrics = QFontMetrics(font)
    if metrics.horizontalAdvance(text) <= width:
        return text
    wrapped = _wrap(text, metrics, width)
    if len(wrapped) > lines:
        wrapped = wrapped[: lines - 1] + [" ".join(wrapped[lines - 1 :])]
    return "\n".join(elided(line, font, width) for line in wrapped)


def small_font(widget: QWidget, size: int = 11) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(size)
    return font


ACCENTS = {
    "anime": theme.LILAC,
    "music": theme.CORAL,
    "books": theme.AMBER,
    "screen": theme.TEAL,
}


class _Pill(QWidget):
    """The lit shape behind the chosen segment: a fully rounded bar in the accent color."""

    def __init__(self, parent: QWidget, accent: str) -> None:
        super().__init__(parent)
        self.color = QColor(ACCENTS.get(accent, theme.LILAC))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.color)
            radius = self.height() / 2
            painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        finally:
            painter.end()


class Segmented(QFrame):
    """A row of pill buttons where exactly one is on, like Simple | Advanced.

    The lit pill is a separate shape behind the buttons, so it can slide from one
    to the next instead of jumping.
    """

    changed = Signal(str)
    MARGIN = 3  # around the buttons, inside the track

    def __init__(
        self,
        options: Sequence[tuple[str, str]],
        accent: str = "anime",
        accents: dict[str, str] | None = None,
    ) -> None:
        """`options` are (key, text). `accent` lights the chosen one: "anime" lilac,
        "music" coral, "books" amber, "screen" teal. `accents` gives some keys their own
        (For You: each list in its medium's color)."""
        super().__init__()
        self.accents = accents or {}
        self.setProperty("role", "segmented")
        self.pill = _Pill(self, accent)
        self.pill.hide()
        self._pill_anim = None  # the slide under way
        self._lit: QPushButton | None = (
            None  # the segment whose label is dark (the pill is under it)
        )
        self._was_on = False  # the pressed segment was already the chosen one
        row = QHBoxLayout(self)
        row.setContentsMargins(self.MARGIN, self.MARGIN, self.MARGIN, self.MARGIN)
        row.setSpacing(0)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QPushButton] = {}
        for key, text in options:
            button = QPushButton(text)
            button.setProperty("role", "segment")
            button.setProperty("accent", accent)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            # Tab reaches it (with its focus ring); a click doesn't leave a ring around
            # the lit pill (2.4).
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            # A click on the segment that is already on changes nothing: no signal, so
            # nothing redraws or fades for it.
            button.pressed.connect(lambda b=button: self._remember(b))
            button.clicked.connect(lambda _=False, k=key: self._clicked(k))
            self._fit(button, text)
            self.group.addButton(button)
            row.addWidget(button)
            self.buttons[key] = button

        self.group.buttonToggled.connect(lambda button, on: on and self._move_pill(True))

    def _remember(self, button: QPushButton) -> None:
        self._was_on = button.isChecked()

    def _clicked(self, key: str) -> None:
        was_on, self._was_on = self._was_on, False
        if not was_on:
            self.changed.emit(key)

    def set_value(self, key: str) -> None:
        self.buttons[key].setChecked(True)
        self._move_pill(animate=False)

    def set_text(self, key: str, text: str) -> None:
        """Change one segment's words ("Anime · 30"); the lit pill follows its new width."""
        button = self.buttons[key]
        button.setText(text)
        self._fit(button, text)
        self._move_pill(animate=False)

    @staticmethod
    def _fit(button: QPushButton, text: str) -> None:
        # The chosen one is bold; leave room for that, or its first letter is cut off.
        bold = QFont(button.font())
        bold.setBold(True)
        button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(text) + 32)

    def value(self) -> str:
        return next((k for k, b in self.buttons.items() if b.isChecked()), "")

    def _light(self, button: QPushButton | None) -> None:
        """Dark label on the segment the pill is under, light on every other. The label
        used to turn dark when its segment was checked, which is before the pill gets
        there: dark on dark for the length of the slide."""
        if button is self._lit:
            return
        self._lit = button
        for other in self.buttons.values():
            lit = other is button
            if other.property("lit") != lit:
                other.setProperty("lit", lit)
                other.style().unpolish(other)
                other.style().polish(other)

    def _under_pill(self) -> QPushButton | None:
        """The segment under the middle of the pill right now."""
        middle = self.pill.geometry().center()
        return next((b for b in self.buttons.values() if b.geometry().contains(middle)), None)

    def _target(self):
        button = self.group.checkedButton()
        return button.geometry() if button is not None else None

    def _stop_pill(self) -> None:
        if self._pill_anim is not None:
            self._pill_anim.stop()
            self._pill_anim = None

    def clear(self) -> None:
        """No segment chosen: the pill goes, and every label is light again (the one it was
        on kept its dark label, unreadable on the dark track)."""
        self.group.setExclusive(False)  # or the group keeps the lit one on
        for button in self.buttons.values():
            button.setChecked(False)
        self.group.setExclusive(True)
        self._stop_pill()
        self.pill.hide()
        self._light(None)

    def _move_pill(self, animate: bool) -> None:
        self._stop_pill()  # an earlier slide would go on moving it to the old segment
        accent = self.accents.get(self.value())
        if accent is not None:
            self.pill.color = QColor(ACCENTS.get(accent, theme.LILAC))
            self.pill.update()
        target = self._target()
        if target is None or target.width() <= 0:
            return
        start = self.pill.geometry()
        self.pill.show()
        self.pill.lower()
        if not animate or not self.isVisible() or start.width() <= 0:
            self.pill.setGeometry(target)
            self._light(self.group.checkedButton())
            return

        def step(t: float) -> None:
            self.pill.setGeometry(
                round(start.x() + (target.x() - start.x()) * t),
                target.y(),
                round(start.width() + (target.width() - start.width()) * t),
                target.height(),
            )
            self._light(self._under_pill())

        self._pill_anim = motion.tween(0.0, 1.0, step, motion.duration(220), owner=self)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._move_pill(animate=False)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self._move_pill(animate=False)


class LazyPage:
    """For a page: refresh now if it's the page in front, else when it's next shown.

    A sync used to redraw every page whether anyone was looking (2.1). The page calls
    `refresh_later()` instead of its refresh; `lazy_refresh()` names what to run, and
    `while_hidden()` what to do at once anyway (the Dashboard's status line).
    """

    stale = False

    def lazy_refresh(self) -> None:
        raise NotImplementedError

    def refresh_in_front(self) -> None:
        """What the page in front does when a sync (or a setting) changed its numbers: by
        default the same as lazy_refresh. A page that can read off the UI thread overrides
        it, so the page keeps what it drew and updates when the numbers arrive (the
        Dashboard's read held the window for 175 ms at the end of every sync)."""
        self.lazy_refresh()

    def refresh_on_show(self) -> None:
        """What a stale page does when it is shown: by default the same as refresh_in_front."""
        self.refresh_in_front()

    def while_hidden(self) -> None:
        pass

    def refresh_later(self) -> None:
        if self.isVisibleTo(self.window()):  # the page in front, window shown or not
            self.stale = False
            self.refresh_in_front()
        else:
            self.stale = True
            self.while_hidden()

    def refresh_if_stale(self) -> None:
        """Catch up after syncs that ran while the page was off screen."""
        if self.stale:
            self.stale = False
            self.refresh_on_show()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self.refresh_if_stale()


def set_role(widget: QWidget, role: str) -> None:
    """Change a widget's style role and re-apply the stylesheet."""
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class ScrollArea(QScrollArea):
    """A scroll area that says when the width its content really gets changes (the
    viewport, which also narrows when a scroll bar appears).

    Pages used an event filter on the viewport for this, but Qt could still call a
    filter while a closing window was being torn down, after its Python side was gone.
    A signal is dropped as soon as either end is deleted.
    """

    viewport_resized = Signal(int)  # the viewport's new width
    viewport_size = Signal(QSize)  # and its new size, for content that fits the height too

    def viewportEvent(self, event) -> bool:  # noqa: N802 (Qt naming)
        if event.type() == QEvent.Type.Resize:
            self.viewport_resized.emit(event.size().width())
            self.viewport_size.emit(event.size())
        return super().viewportEvent(event)


class Card(QFrame):
    """A rounded surface panel, set apart from the page by tone (no border, no shadow)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.body = QVBoxLayout(self)
        across, down = theme.CARD_PADDING
        self.body.setContentsMargins(across, down, across, down)
        self.body.setSpacing(10)
