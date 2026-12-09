"""Dashboard cards, sync notices, shelves, and their display helpers."""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste import (
    activity,
    airing,
    overview,
)
from taste.desktop import motion, theme
from taste.desktop.art import ArtTile
from taste.desktop.cards import BoldTile, HeaderRow
from taste.desktop.context import AppContext
from taste.desktop.widgets import (
    ACCENTS,
    Card,
    ElidedLabel,
    card_title,
    elided_lines,
    heading,
    label,
    plain_tip,
    progress_counts,
)
from taste.search import Hit

ART_GROWTH = 3.2  # pictures grow with the room they get, up to this many times the base
SHELF_GAP = 14  # the least space between two pictures on a shelf
ART_STEP = 8  # sizes move in steps, so resizing the window doesn't decode every pixel
RECAP_NAME = "Rev"  # the recap page's name in the sidebar
NOTICE_HEIGHT = 32  # compact buttons, padding, and border on the single sync line
NO_HEIGHT_LIMIT = 16777215  # Qt's QWIDGETSIZE_MAX


def polish(widget: QWidget) -> None:
    """Re-apply the stylesheet after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class NoticeBox(QWidget):
    """The status line's notices (the recap-ready banner, the past recaps offer). It
    tells the strip when one shows, hides, or changes size, so the strip can decide
    whether they still fit beside the status (its own LayoutRequest, not an event filter
    on a child: see CLAUDE.md)."""

    def __init__(self, changed) -> None:
        super().__init__()
        self.changed = changed
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(10)

    def shown(self) -> list[QWidget]:
        found = (self.box.itemAt(i).widget() for i in range(self.box.count()))
        return [w for w in found if w is not None and not w.isHidden()]

    def event(self, event) -> bool:
        handled = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            self.changed()
        return handled


class SyncStrip(QFrame):
    """One line: when everything last synced or, during a sync, the current step and a
    progress bar. The log stays folded until Show log, so a sync never moves the cards
    (the user's choice, 2026-10-16). A sync with problems turns the line red.

    The recap notices share the line while there's room for them and a readable status
    (STATUS_ROOM). In a narrower window they wrap to a line of their own under the
    status, and one above the other when even that is too tight, instead of squeezing
    the status to a few letters and pushing Show log off the page (piece 4)."""

    LOG_HEIGHT = 170
    PROGRESS_WIDTH = 260
    STATUS_ROOM = 220  # the status keeps this much on a shared line, or the notices wrap
    STATUS_MIN = 80
    SPACING = 10

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "strip")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 0, 0, 0)  # no box since 2.4: lined up with the title
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.addStrut(NOTICE_HEIGHT)
        row.setSpacing(self.SPACING)
        self.row = row
        self.dot = QFrame()
        self.dot.setObjectName("StatusDot")
        self.dot.setFixedSize(8, 8)
        self.dot.setProperty("state", "idle")
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        # The Dashboard's notices (add_notice), here on the line or on the one below.
        self.notices = NoticeBox(self._reflow)
        row.addWidget(self.notices)
        # One line, shortened with "..." when the notices beside it need the room (2.5:
        # wrapped, it stood four lines tall in an 1180 px window). The whole text is in
        # its tooltip then.
        self.text = ElidedLabel(role="muted", min_width=self.STATUS_MIN)
        row.addWidget(self.text, 1)
        # On the status line rather than a row of its own, so it costs the cards nothing.
        self.progress = QProgressBar()
        self.progress.setFixedWidth(self.PROGRESS_WIDTH)
        self.progress.setVisible(False)
        row.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.toggle = QPushButton("Show log")
        self.toggle.setProperty("compact", True)
        self.toggle.setProperty("role", "link")
        self.toggle.clicked.connect(lambda: self.show_log(self.log.isHidden()))
        self.toggle.setVisible(False)
        row.addWidget(self.toggle)
        layout.addLayout(row)
        # The notices' own line, under the status text, when they don't fit beside it.
        self.second = QHBoxLayout()
        self.second.setContentsMargins(8 + self.SPACING, 0, 0, 0)  # lined up with the text
        self.second.addStretch()  # the notices sit at its left
        layout.addLayout(self.second)
        self.wrapped = False
        self.stacked = False  # wrapped, and one notice above the other
        self._reflowing = False
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFixedHeight(self.LOG_HEIGHT)
        self.log.setVisible(False)
        # Not in the layout: an overlay under the status line (attach_log gives it the page's
        # body to float over). In the flow it pushed every card down and cut the bottom row.
        self.log.setParent(self)
        self.overlay: QWidget | None = None  # what the log floats in, once attached
        # Its width comes from the page, never from what's on it: the notices wrap to fit
        # the width it gets (_reflow) rather than widening the page (a sideways scroll).
        self.setMinimumWidth(1)
        self._reflow()

    def attach_log(self, parent: QWidget) -> None:
        """Let the log float over `parent` (the page's body) under this strip."""
        visible = not self.log.isHidden()
        self.overlay = parent
        self.log.setParent(parent)
        self.log.setVisible(visible)
        self._place_log()

    def _place_log(self) -> None:
        """Right under the status line, as wide as it, over whatever is below."""
        if self.overlay is None:
            return
        corner = self.mapTo(self.overlay, QPoint(0, self.height() + 4))
        self.log.move(corner)
        self.log.setFixedWidth(max(self.width(), 200))
        self.log.raise_()

    def moveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().moveEvent(event)
        self._place_log()

    def add_notice(self, widget: QWidget) -> None:
        """A notice for the status line, hidden until it has something to say."""
        self.notices.box.addWidget(widget)
        widget.setVisible(False)  # in its layout first, so it never opens as a window

    def _line_need(self) -> int:
        """The width the status line needs for everything on it but the notices, with
        the status text at its readable minimum."""
        need = self.dot.width() + self.STATUS_ROOM
        for widget in (self.progress, self.toggle):
            if not widget.isHidden():
                need += self.SPACING + widget.sizeHint().width()
        return need

    def _reflow(self) -> None:
        """Notices beside the status when they fit at their minimum widths, else on the
        line below, else one above the other. Only moves them when that changes."""
        if self._reflowing:
            return
        self._reflowing = True
        try:
            shown = self.notices.shown()
            mins = [w.minimumSizeHint().width() for w in shown]
            room = self.contentsRect().width()
            together = sum(mins) + self.SPACING * max(len(mins) - 1, 0)
            wrapped = bool(shown) and self._line_need() + self.SPACING + together > room
            stacked = wrapped and together > room - self.second.contentsMargins().left()
            if self.notices.isHidden() == bool(shown):
                self.notices.setVisible(bool(shown))
            # Sharing the line with a notice, the status keeps enough to read; on its
            # own it needs only a short minimum.
            least = self.STATUS_ROOM if shown and not wrapped else self.STATUS_MIN
            if self.text.min_width != least:
                self.text.min_width = least
                self.text.setMinimumWidth(least)
            if (wrapped, stacked) == (self.wrapped, self.stacked):
                return
            self.wrapped, self.stacked = wrapped, stacked
            self.notices.box.setDirection(
                QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
            )
            # Out of one layout before into the other (Qt warns otherwise).
            self.row.removeWidget(self.notices)
            self.second.removeWidget(self.notices)
            if wrapped:
                self.second.insertWidget(0, self.notices)
            else:
                self.row.insertWidget(1, self.notices)
        finally:
            self._reflowing = False

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._reflow()
        self._place_log()

    def set_state(self, state: str) -> None:
        self.dot.setProperty("state", state)
        polish(self.dot)
        self.text.setProperty("role", "error" if state == "error" else "muted")
        polish(self.text)

    def show_log(self, shown: bool) -> None:
        if shown != motion.is_open(self.log):
            self._place_log()
            motion.reveal(self.log, shown)
        self.toggle.setText("Hide log" if shown else "Show log")

    def start(self) -> None:
        self.log.clear()
        self.progress.setRange(0, 0)  # busy until a page count arrives
        self.progress.setVisible(True)
        self.toggle.setVisible(True)
        self.set_state("running")
        # The last sync's per-source times don't describe a sync step: while it runs, the
        # tooltip is the whole step when it's shortened. The status puts them back after.
        self.text.setToolTip("")
        self.text.setText("Starting the sync.")
        self._reflow()  # the progress bar and Show log take room on the line

    def message(self, message: str) -> None:
        self.log.appendPlainText(message)
        self.text.setText(message)
        counts = progress_counts(message)
        if counts:
            done, total = counts
            self.progress.setRange(0, total)
            self.progress.setValue(done)

    def finish(self, ok: bool, summary: list[str] | None = None) -> None:
        """End the log with the sync's summary (`sync_report.Report.summary`), or a line
        saying how it went when there is none."""
        self.progress.setVisible(False)
        for line in summary or ["Done." if ok else "Finished with problems. See above."]:
            self.log.appendPlainText(line)
        self.set_state("ok" if ok else "error")
        self._reflow()

    def clear(self) -> None:
        self.log.clear()
        self.show_log(False)
        self.toggle.setVisible(False)
        self.set_state("idle")
        self._reflow()


class ShelfItem(QWidget):
    """A picture with a title (up to two lines) and a caption under it.

    The picture loads the first time the item is shown, so items a narrow window
    leaves hidden never download theirs.
    """

    def __init__(self, ctx: AppContext, size: QSize, accent: str) -> None:
        super().__init__()
        self.setFixedWidth(size.width())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.art = ArtTile(ctx.art, size, accent=accent)
        layout.addWidget(self.art)
        self.title = label("", wrap=True)
        font = QFont(theme.BODY_FAMILY)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        self.title.setFont(font)
        self.title.setMaximumHeight(self.title.fontMetrics().lineSpacing() * 2)
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.title)
        self.caption = label("", role="caption", wrap=True)
        layout.addWidget(self.caption)
        layout.addStretch()
        self.full_title = ""
        self.pending: tuple[str | None, str] | None = None  # picture to load when shown

    def set(self, url: str | None, title: str, caption: str, tip: str = "") -> None:
        self.art.set_art(None, title)  # the lettered placeholder until it's on screen
        self.pending = (url, title)
        self.full_title = title
        if self.isVisible():
            self._load()
        self._elide()
        self.caption.setText(caption)
        self.setToolTip(plain_tip(tip or f"{title}\n{caption}"))

    def set_art_size(self, size: QSize) -> None:
        self.setFixedWidth(size.width())
        self.art.set_size(size)
        self._elide()

    def _elide(self) -> None:
        # Two lines at most, ending in "…" when cut; the tooltip has the whole title.
        self.title.setText(elided_lines(self.full_title, self.title.font(), self.width(), 2))

    def _load(self) -> None:
        if self.pending is not None:
            url, title = self.pending
            self.pending = None
            self.art.set_art(url, title)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self._load()


class Shelf(Card):
    """A titled row of pictures. Shows as many as fit the width, and the pictures grow
    with the height the card gets (up to ART_GROWTH times their base size)."""

    def __init__(
        self, ctx: AppContext, title: str, size: QSize, accent: str, caption_lines: int = 1
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self.base_size = QSize(size)
        self.art_size = QSize(size)
        self.accent = accent
        self.caption_lines = caption_lines
        self.items: list[ShelfItem] = []
        self.entries: list[tuple] = []
        self.body.setSpacing(10)
        self.title_label = card_title(title)
        self.body.addWidget(self.title_label)
        # The row mustn't size the card from its pictures, or the card could never get
        # narrow enough for _fit to hide any, nor short enough for them to shrink back.
        self.holder = QWidget()
        self.holder.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.row = QHBoxLayout(self.holder)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(SHELF_GAP)
        self.row.addStretch()
        self.body.addWidget(self.holder, 1)
        self.empty = label("", role="muted", wrap=True)
        self.body.addWidget(self.empty)
        self.setMinimumHeight(self._height_for(self.base_size.height()))

    def _text_height(self) -> int:
        """Room under each picture: two title lines and the caption."""
        title = QFont(theme.BODY_FAMILY)
        title.setPixelSize(13)
        caption = QFont(theme.BODY_FAMILY)
        caption.setPixelSize(12)
        return (
            8
            + 2 * QFontMetrics(title).lineSpacing()
            + self.caption_lines * QFontMetrics(caption).lineSpacing()
            + 6
        )

    def _height_for(self, art_height: int) -> int:
        margins = self.body.contentsMargins()
        return (
            margins.top()
            + margins.bottom()
            + self.title_label.sizeHint().height()
            + self.body.spacing()
            + art_height
            + self._text_height()
        )

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(super().sizeHint().width(), self.minimumHeight())

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt naming)
        # Otherwise the page asks the wrapped titles how tall the shelf wants to be at
        # its current art size, and the art could grow but never shrink back.
        return False

    def set_items(self, entries: list[tuple[str | None, str, str, str]], empty_text: str) -> None:
        """entries: (picture url, title, caption, tooltip; '' means title and caption)."""
        if entries == self.entries and self.items:
            return  # unchanged: rebuilding 30 pictures a shelf took most of a refresh
        self.entries = list(entries)
        for item in self.items:
            self.row.removeWidget(item)
            item.deleteLater()
        self.items = []
        for url, title, caption, tip in entries:
            item = ShelfItem(self.ctx, self.art_size, self.accent)
            item.set(url, title, caption, tip)
            self.row.insertWidget(len(self.items), item, 0, Qt.AlignmentFlag.AlignTop)
            self.items.append(item)
        self.empty.setText(empty_text)
        self.empty.setVisible(not entries)
        self._fit()  # first, so showing the row doesn't show (and load) items that don't fit
        self.holder.setVisible(bool(entries))

    def _grow(self) -> None:
        """Size the pictures to the height the card has."""
        room = self.height() - self._height_for(0)
        base = self.base_size
        height = min(max(room, base.height()), int(base.height() * ART_GROWTH))
        height = max(base.height(), height // ART_STEP * ART_STEP)
        size = QSize(round(base.width() * height / base.height()), height)
        if size != self.art_size:
            self.art_size = size
            for item in self.items:
                item.set_art_size(size)

    def _fit(self) -> None:
        """Show as many pictures as fit. A full row spreads its pictures with equal gaps,
        so it ends at the card's right edge instead of leaving the left-over as a band
        (up to a whole picture wide). A row with fewer pictures than room stays
        left-aligned: spreading three of them across 2560 px would only make holes."""
        margins = self.body.contentsMargins()
        room = self.width() - margins.left() - margins.right()
        step = self.art_size.width() + SHELF_GAP
        fits = max(1, (room + SHELF_GAP) // step) if room > 0 else len(self.items)
        shown = min(fits, len(self.items))
        for i, item in enumerate(self.items):
            item.setVisible(i < shown)
        gap = SHELF_GAP
        if room > 0 and shown > 1 and len(self.items) >= fits:
            gap = max(SHELF_GAP, (room - shown * self.art_size.width()) // (shown - 1))
        if gap != self.row.spacing():
            self.row.setSpacing(gap)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._grow()
        self._fit()


# MAL's poster shape, big enough to recognize, and short enough that two whole rows fit
# the card beside this month's tiles (the rows there leave it about 129 px).
AIRING_POSTER = QSize(40, 56)


class AiringRow(QWidget):
    """A poster, the title, when it airs (in lilac), and my next episode, all plain text,
    drawn with the shared background art loader. Each line stays one line, ending in "…"
    when the card is narrow, so every row is the poster's height and none is cut."""

    def __init__(self, ctx: AppContext, show: airing.AiringShow) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.art = ArtTile(ctx.art, AIRING_POSTER, accent=theme.LILAC)
        row.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addStretch()
        self.title = ElidedLabel(show.title, role="strong", min_width=40)
        self.when = ElidedLabel(show.when, role="airing-time", min_width=40)
        self.caption = ElidedLabel(show.progress, role="caption", min_width=40)
        for widget in (self.title, self.when, self.caption):
            text.addWidget(widget)
        text.addStretch()
        row.addLayout(text, 1)
        self.setToolTip(plain_tip(f"{show.title}\n{show.caption}"))
        self.art.set_art(show.poster_url, show.title)


class AiringCard(Card):
    """Weekly broadcast slots. The list scrolls inside the card when it has many shows."""

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.shows: list[airing.AiringShow] = []
        self.items: list[AiringRow] = []
        self.title = card_title("Airing now")
        self.body.addWidget(self.title)
        self.setToolTip(
            plain_tip(
                "MAL's weekly broadcast time, in your profile's time zone. "
                "Episode numbers are next for you, not a claim about which episode airs."
            )
        )
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # No bar either: it showed as a stray handle beside two rows. The wheel still moves
        # the list, a row at a time.
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self.rows = QVBoxLayout(holder)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(10)
        self.rows.addStretch()
        self.scroll.setWidget(holder)
        # Both would fill with the window background, a dark box inside the card.
        self.scroll.viewport().setAutoFillBackground(False)
        holder.setAutoFillBackground(False)
        self.body.addWidget(self.scroll, 1)
        # What a list cut to whole rows leaves goes under it, not around the title.
        self.body.addStretch(0)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        # The scroll area's contents may be long. They must not make the whole
        # Dashboard taller; the other cards in this row decide its height. Nor wider: a
        # whole title's width took grid room the month's four tiles need beside it.
        return self.minimumSizeHint()

    def set_shows(self, shows: list[airing.AiringShow]) -> None:
        if shows == self.shows:
            return
        self.shows = shows
        for item in self.items:
            self.rows.removeWidget(item)
            item.hide()
            item.deleteLater()
        self.items = []
        for show in shows:
            item = AiringRow(self.ctx, show)
            self.rows.insertWidget(len(self.items), item)
            self.items.append(item)
        self._whole_rows()

    def whole_rows(self) -> int:
        """How many rows the card shows whole; the rest scroll."""
        if not self.items:
            return 0
        margins = self.body.contentsMargins()
        room = (self.height() - margins.top() - margins.bottom()
                - self.title.sizeHint().height() - self.body.spacing())  # fmt: skip
        step = self.items[0].sizeHint().height() + self.rows.spacing()
        return max(1, (room + self.rows.spacing()) // step)

    def _whole_rows(self) -> None:
        """The list ends under a whole row rather than halfway through one, and the wheel
        moves it a row at a time."""
        fits = self.whole_rows()
        if not fits:
            return
        row = self.items[0].sizeHint().height()
        self.scroll.verticalScrollBar().setSingleStep(row + self.rows.spacing())
        if len(self.items) > fits:
            self.scroll.setMaximumHeight(fits * row + (fits - 1) * self.rows.spacing())
        else:
            self.scroll.setMaximumHeight(NO_HEIGHT_LIMIT)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._whole_rows()


def tinted(color: str, share: float = 0.5) -> QColor:
    """The text color moved toward a medium's color: a name that reads as that medium's
    but stays as readable as plain text on a card (checked in the tests)."""
    base, tint = QColor(theme.TEXT), QColor(color)
    mixed = (
        round(b + (t - b) * share)
        for b, t in zip(base.getRgb()[:3], tint.getRgb()[:3], strict=True)
    )
    return QColor(*mixed)


class TopPick(QWidget):
    """The month's top artist or top show: a small picture, a muted label, the name in
    its medium's tint, and the count or score under it. Clicking opens the details.

    It hugs its words, so the slot around it can center it under its tile."""

    clicked = Signal()
    ART_HEIGHT = 48
    PAD = (8, 4, 8, 4)  # left, top, right, bottom: room for the hover shape, even both sides

    def __init__(self, ctx: AppContext, kind: str, caption: str, color: str, square: bool) -> None:
        super().__init__()
        self.caption_text = caption
        self.hit: Hit | None = None
        self.hovered = False
        self.pressed = False
        self.sentence = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(*self.PAD)
        row.setSpacing(10)
        size = QSize(self.ART_HEIGHT, self.ART_HEIGHT) if square else QSize(32, self.ART_HEIGHT)
        self.art = ArtTile(ctx.art, size, radius=8, accent=ACCENTS.get(kind, theme.LILAC))
        row.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(1)
        row.addLayout(words, 1)
        small = QFont(theme.BODY_FAMILY)
        small.setPixelSize(11)
        self.caption = ElidedLabel(caption, role="muted", min_width=30)
        self.caption.setFont(small)
        words.addWidget(self.caption)
        bold = QFont(theme.BODY_FAMILY)
        bold.setPixelSize(14)
        bold.setWeight(QFont.Weight.DemiBold)
        self.name = ElidedLabel(min_width=40, lines=2)  # a long title wraps before it ends in "…"
        self.name.setFont(bold)
        self.name.setStyleSheet(f"color: {tinted(color).name()};")
        words.addWidget(self.name)
        self.detail = ElidedLabel(role="muted", min_width=30)
        self.detail.setFont(small)
        words.addWidget(self.detail)

    def text(self) -> str:
        """All of it as one sentence: "Top artist: Name, 10 plays"."""
        return self.sentence

    def set_pick(self, name: str, detail: str, art: str | None, hit: Hit | None) -> None:
        self.hit = hit
        self.name.setText(name)
        self.detail.setText(detail)
        self.art.set_art(art, name)  # after it has a parent: no stray window
        self.sentence = f"{self.caption_text}: {name}, {detail}"
        tip = plain_tip(self.sentence)  # the whole sentence wherever the pointer rests on it
        for part in (self.name, self.detail, self.caption):
            part.setToolTip(tip)
        self.art.setToolTip(tip)
        self.setAccessibleName(self.sentence)
        self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if hit else Qt.FocusPolicy.NoFocus)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self.pressed = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        inside = self.rect().contains(event.position().toPoint())
        if self.pressed and inside and self.hit is not None:
            self.clicked.emit()
        self.pressed = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        keys = (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        if event.key() in keys and self.hit is not None:
            self.clicked.emit()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self.hovered = self.hit is not None
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self.hovered = False
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            if self.hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.RAISED))
                painter.drawRoundedRect(shape, 12, 12)
            if self.hasFocus() and self.focusPolicy() != Qt.FocusPolicy.NoFocus:
                painter.setPen(QPen(QColor(theme.LILAC), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(shape, 12, 12)
        finally:
            painter.end()


class TopSlot(QWidget):
    """The cell under one month tile. It takes the tile's width and no more (its own size
    hint is ignored), so the pick in it, between two stretches, sits in the middle of that
    tile whatever else is in the row. With no pick it holds one muted line instead."""

    def __init__(self, pick: TopPick, empty_text: str) -> None:
        super().__init__()
        self.pick = pick
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.empty = ElidedLabel(empty_text, role="muted", min_width=30)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        row.addWidget(pick)
        row.addWidget(self.empty, 100)  # hidden while there is a pick
        row.addStretch(1)
        self.show_pick(False)

    def show_pick(self, on: bool) -> None:
        self.pick.setVisible(on)
        self.empty.setVisible(not on)

    def text(self) -> str:
        return self.empty.text() if self.pick.isHidden() else self.pick.text()


class MonthCard(Card):
    """This month so far: plays (with the hours of music), shows finished, books read,
    and films rated on bold tiles in their medium's colors. The top artist sits under the
    plays tile and the top show under the shows tile, each centered on its tile.

    A live preview of the month's recap, with a link to it.
    """

    open_recap = Signal()
    picked = Signal(object)  # a top pick was clicked: the Hit the details window opens
    TILE_GAP = 10
    HOURS_TIP = (
        "Estimated from Last.fm track lengths. Tracks with no known length count as the "
        "typical one."
    )

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.body.setSpacing(8)
        self.title = card_title("This month so far")
        self.link = QPushButton(f"See the month in {RECAP_NAME}")
        self.link.setProperty("role", "link")
        self.link.clicked.connect(self.open_recap)
        self.body.addWidget(HeaderRow(self.title, self.link, self))
        self.tile_grid = QGridLayout()
        self.tile_grid.setSpacing(self.TILE_GAP)
        self.tiles: dict[str, BoldTile] = {}
        for key, color in (
            ("plays", theme.CORAL),
            ("shows", theme.LILAC),
            ("books", theme.AMBER),
            ("films", theme.TEAL),
        ):
            tile = BoldTile(color, px=34, caption_px=12, centered=True)
            tile.layout().setContentsMargins(14, 12, 14, 12)
            self.tile_grid.addWidget(tile, 0, len(self.tiles))
            self.tiles[key] = tile
        # Every tile is a number and one line of words, so each sits in the middle of its
        # tile and the numbers in a row share a line (the owner saw a two-line plays tile
        # next to a one-line tile as off center). The hours go on the plays line.
        for tile in self.tiles.values():
            tile.head.detail.setVisible(False)
        self.plays_word = "plays"
        self.tiles["plays"].head.caption.setToolTip(plain_tip(self.HOURS_TIP))
        self.shown = list(self.tiles)
        self.music: tuple[str, ...] = ("",)  # the hours line, then a shorter one (set_glance)
        self.columns = 0  # none placed by _place yet
        self.placed: list[str] = []  # the tiles (in order) the grid was last laid out for
        # The tiles take the card's spare height, so a tall row has no empty card under them.
        self.body.addLayout(self.tile_grid, 1)
        # The top artist sits under the plays tile and the top show under the shows tile,
        # in the grid's row below theirs, so each is centered on its own tile's column
        # in one row and in two rows of two alike (the owner, 2026-11-28).
        self.top_artist = TopPick(ctx, "music", "Top artist", theme.CORAL, square=True)
        self.top_show = TopPick(ctx, "anime", "Top show", theme.LILAC, square=False)
        self.top_artist.clicked.connect(partial(self._pick, self.top_artist))
        self.top_show.clicked.connect(partial(self._pick, self.top_show))
        self.slots = {
            "plays": TopSlot(self.top_artist, "No plays yet"),
            "shows": TopSlot(self.top_show, "No scored shows yet"),
        }
        for column, slot in enumerate(self.slots.values()):
            self.tile_grid.addWidget(slot, 1, column)
        for key in ("books", "films"):
            self.tiles[key].setVisible(False)

    def _place(self) -> None:
        """Four across when each tile has room for all its words, else two rows of two (a
        narrow window, where the page scrolls anyway). Zeros are left out and the rest
        widen."""
        room = self.contentsRect().width() - sum(self.body.getContentsMargins()[::2])
        shown = [t for k, t in self.tiles.items() if k in self.shown]
        # Columns without stretch: each tile gets the width its words need, then an
        # even share of what's left (a long hours line widens the plays tile only).
        # The hours line drops "of music" before the tiles give up their one row: the
        # coral plays tile already says what the hours are (1920 had 2 px to spare).
        music = next((m for m in self.music if self.one_row_width(m) <= room), None)
        fits = music is not None
        caption = self.tiles["plays"].head.caption
        line = music if fits else self.music[0]  # two rows of two have room for all of it
        words = self.plays_line(line)
        if caption.text() != words:
            caption.setText(words)
        self.tiles["plays"].name_it()
        columns = len(shown) if fits or len(shown) < 3 else 2
        one_row = columns == len(shown)
        if columns == self.columns and self.placed == self.shown:
            return
        self.columns = columns
        self.placed = list(self.shown)
        for widget in [*self.tiles.values(), *self.slots.values()]:
            self.tile_grid.removeWidget(widget)
        for column in range(4):
            self.tile_grid.setColumnStretch(column, 0)
        for row in range(4):
            self.tile_grid.setRowStretch(row, 0)
        for i, key in enumerate(self.shown):
            row, column = 2 * (i // columns), i % columns
            self.tile_grid.addWidget(self.tiles[key], row, column)
            self.tile_grid.setRowStretch(row, 1)  # the tiles take the spare height
            if key in self.slots:
                self.tile_grid.addWidget(self.slots[key], row + 1, column)
        for column in range(columns):
            self.tile_grid.setColumnStretch(column, 0 if one_row else 1)
        for key, tile in self.tiles.items():
            tile.setVisible(key in self.shown)
        for key, slot in self.slots.items():
            slot.setVisible(key in self.shown)

    def _pick(self, pick: TopPick) -> None:
        if pick.hit is not None:
            self.picked.emit(pick.hit)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        """As wide as the tiles need in one row (the grid shares its columns out by what
        the cards ask for), so a narrow window still gets them in one row when it can."""
        hint = super().sizeHint()
        margins = self.body.contentsMargins()
        # With the shorter hours line whichever one shows, so the hint never changes with
        # the line _place picks (that could swing back and forth).
        need = self.one_row_width(self.music[-1]) + margins.left() + margins.right()
        return QSize(max(hint.width(), need), hint.height())

    def one_row_width(self, music: str) -> int:
        """The width the shown tiles take side by side with `music` as the hours line,
        measured from their words (a tile's own size hint lags behind a new line)."""
        need = (len(self.shown) - 1) * self.TILE_GAP
        for key in self.shown:
            head = self.tiles[key].head
            line = self.plays_line(music) if key == "plays" else head.caption.text()
            words = max(head.value.sizeHint().width(),
                        head.caption.fontMetrics().horizontalAdvance(line) + 4)  # fmt: skip
            left, _, right, _ = self.tiles[key].layout().getContentsMargins()
            need += words + left + right
        return need

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._place()

    def plays_line(self, music: str) -> str:
        """The plays tile's one line of words: "plays · ~195 hours of music"."""
        return f"{self.plays_word} · {music}" if music else self.plays_word

    def set_glance(self, glance: activity.Glance) -> None:
        self.title.setText(f"This month so far · {glance.period.label}")
        hours = glance.hours.hours
        if hours is not None and glance.plays:
            if hours < 1:
                amount = "under an hour"
            else:
                amount = f"~{hours:,.0f} {'hour' if round(hours) == 1 else 'hours'}"
        elif glance.hours.known >= 1:
            amount = f"{glance.hours.known:,.0f}+ hours"
        else:
            amount = ""
        # The whole line, and the shorter one _place falls back to when four tiles are tight.
        self.music = (f"{amount} of music", amount) if amount else ("",)
        self.plays_word = "plays" if glance.plays != 1 else "play"
        self.tiles["plays"].head.set_text(f"{glance.plays:,}", self.plays_line(self.music[0]))
        self.tiles["plays"].name_it()
        # Zeros are left out ("0 books read" says nothing), plays always stay.
        self.shown = ["plays"]
        for key, count, one, many in (
            ("shows", glance.shows_finished, "show finished", "shows finished"),
            ("books", glance.books, "book read", "books read"),
            ("films", glance.films, "film rated", "films rated"),
        ):
            if count:
                self.tiles[key].head.set_text(f"{count}", one if count == 1 else many)
                self.tiles[key].name_it()
                self.shown.append(key)
        if glance.top_artist:
            name, plays = glance.top_artist
            hit = Hit("artist", name, name, f"{plays:,} plays", glance.top_artist_art)
            count = f"{plays:,} {'play' if plays == 1 else 'plays'}"
            self.top_artist.set_pick(name, count, glance.top_artist_art, hit)
        self.slots["plays"].show_pick(bool(glance.top_artist))
        show = glance.top_show  # never an adult show while those are hidden (activity.glance)
        if show:
            # Without MAL's id (an old row) there is nothing to open: just the words.
            hit = Hit("anime", show.mal_id, show.title, f"You {show.my_score:g}", show.poster_url)
            self.top_show.set_pick(
                show.title, f"You gave it {show.my_score:g}", show.poster_url,
                hit if show.mal_id is not None else None,
            )  # fmt: skip
        self.slots["shows"].show_pick(show is not None)
        self._place()  # after every text: the words decide the layout


class GettingStarted(Card):
    """What a new profile sees instead of a page of empty cards."""

    open_settings = Signal()
    sync_all = Signal()

    def __init__(self) -> None:
        super().__init__()
        across, down = theme.EMPTY_PADDING
        self.body.setContentsMargins(across, down, across, down)
        self.body.setSpacing(18)
        self.body.addWidget(heading("Let's fill this page", theme.EMPTY_TITLE_PX))
        self.body.addWidget(
            label(
                "Taste Engine reads your anime list and your listening history, then shows how "
                "your taste compares with everyone else's and what to try next. Three steps:",
                role="muted",
                wrap=True,
            )
        )
        steps = QHBoxLayout()
        steps.setSpacing(24)
        texts = (
            (
                "1. Add your accounts",
                "On Settings, enter your MyAnimeList and Last.fm usernames and API keys. Each "
                "key has a Test connection button. Links to get keys are on the page.",
                "Open Settings",
                self.open_settings,
            ),
            (
                "2. Sync",
                "Sync everything pulls your list and plays. The first time it also fetches what "
                "suggestions need, which takes a few minutes for a big list.",
                "Sync everything",
                self.sync_all,
            ),
            (
                "3. Look around",
                "This page shows what you finished and played lately and how you score against "
                "the crowd. For You has suggestions, Reports has charts, and "
                f"{RECAP_NAME} makes a recap of every month and year.",
                None,
                None,
            ),
        )
        self.buttons: dict[str, QPushButton] = {}
        for title, text, button_text, signal in texts:
            step = Card()
            step.setProperty("role", "step")
            step.body.setContentsMargins(22, 20, 22, 20)
            step.body.addWidget(card_title(title))
            step.body.addWidget(label(text, wrap=True))
            step.body.addStretch()
            if button_text:
                button = QPushButton(button_text)
                if signal is self.sync_all:
                    button.setProperty("role", "primary")
                button.clicked.connect(signal)
                step.body.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
                self.buttons[button_text] = button
            steps.addWidget(step, 1)
        self.body.addLayout(steps, 1)


TRAIT_COLORS = {
    "anime": theme.LILAC,
    "music": theme.CORAL,
    "books": theme.AMBER,
    "screen": theme.TEAL,
    "critic": theme.TEXT,  # across media, so no one medium's color
}


class TasteCard(Card):
    """Your taste: a one-line description from all the data, then the traits behind it,
    each with its number (taste.persona)."""

    def __init__(self) -> None:
        super().__init__()
        self.body.setContentsMargins(theme.CARD_PADDING[0], 12, theme.CARD_PADDING[0], 12)
        self.body.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(card_title("Your taste"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.headline = label("", wrap=True)
        self.headline.setFont(theme.title_font(theme.ITEM_TITLE_PX))
        top.addWidget(self.headline, 1)
        self.based_on = label("", role="muted")
        top.addWidget(self.based_on, 0, Qt.AlignmentFlag.AlignBottom)
        self.body.addLayout(top)
        # One horizontal row per line of traits, every chip stretching equally: a last
        # line with fewer traits shares the whole width instead of leaving empty slots.
        self.lines = QVBoxLayout()
        self.lines.setSpacing(8)
        self.body.addLayout(self.lines)
        self.body.addStretch(1)
        self.traits: list[tuple[str, str]] = []  # (title, evidence) as shown, for tests
        self.chips: list[QFrame] = []
        self.columns = 3  # the most traits to a line at this width
        self.per_line: list[int] = []

    def set_columns(self, columns: int) -> None:
        """Re-flow the traits: up to `columns` to a line, split evenly over the lines."""
        if columns == self.columns:
            return
        self.columns = columns
        self._place()

    @staticmethod
    def split(count: int, columns: int) -> list[int]:
        """How many traits go on each line: as few lines as `columns` allows, then the
        traits shared out evenly (seven at four across is 4 and 3, not 4 and 1 alone)."""
        if count <= 0:
            return []
        lines = -(-count // max(columns, 1))
        base, extra = divmod(count, lines)
        return [base + (1 if i < extra else 0) for i in range(lines)]

    def _place(self) -> None:
        # Take the chips out of their lines (they are reused), then drop the lines.
        while self.lines.count():
            item = self.lines.takeAt(0)
            row = item.layout()
            if row is not None:
                while row.count():
                    row.takeAt(0)
                row.deleteLater()
        self.per_line = self.split(len(self.chips), self.columns)
        start = 0
        for size in self.per_line:
            row = QHBoxLayout()
            row.setSpacing(8)
            for chip in self.chips[start : start + size]:
                row.addWidget(chip, 1)
            start += size
            self.lines.addLayout(row)

    def set_persona(self, persona, columns: int) -> None:
        for chip in self.chips:
            chip.deleteLater()
        self.traits = []
        self.chips = []
        self.columns = columns
        if persona is None:
            self._place()  # empties the lines of the old chips
            return
        self.headline.setText(persona.headline)
        self.based_on.setText(persona.based_on)
        for trait in persona.traits:
            chip = QFrame()
            chip.setProperty("role", "trait")
            box = QVBoxLayout(chip)
            box.setContentsMargins(12, 6, 12, 6)
            box.setSpacing(1)
            title = label(trait.title)
            title.setStyleSheet(
                f"color: {TRAIT_COLORS.get(trait.kind, theme.LILAC)}; font-weight: 700;"
            )
            box.addWidget(title)
            box.addWidget(label(trait.evidence, role="caption", wrap=True))
            box.addStretch(1)  # top-aligned, so a chip beside a two-line one starts level
            self.chips.append(chip)
            self.traits.append((trait.title, trait.evidence))
        self._place()


class CrowdCard(Card):
    """You vs the crowd: a number per source, side by side (approved 2026-10-16). A
    source with nothing synced drops out and the rest share the row."""

    COLORS = {"anime": theme.LILAC, "screen": theme.TEAL, "books": theme.AMBER,
              "music": theme.CORAL}  # fmt: skip

    def __init__(self) -> None:
        super().__init__()
        self.body.addWidget(card_title("You vs the crowd"))
        # One row when every caption fits on one line, else two by two (the mockup), so
        # no caption wraps unevenly under its number.
        self.row = QGridLayout()
        self.row.setHorizontalSpacing(18)
        self.row.setVerticalSpacing(12)
        self.columns = 0
        self.body.addLayout(self.row)
        self.empty = label(
            "Sync a source to see how your scores compare with its crowd.", role="muted", wrap=True
        )
        self.body.addWidget(self.empty)
        self.body.addStretch()
        self.cells: dict[str, QWidget] = {}
        self.numbers: list[overview.CrowdNumber] = []

    def set_numbers(self, numbers: list[overview.CrowdNumber]) -> None:
        self.numbers = numbers
        for cell in self.cells.values():
            self.row.removeWidget(cell)
            cell.deleteLater()
        self.cells = {}
        for number in numbers:
            cell = QWidget()
            box = QVBoxLayout(cell)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)
            value = label(number.value)
            value.setFont(theme.number_font(theme.NUMBER_PX))
            value.setStyleSheet(f"color: {self.COLORS[number.kind]};")
            box.addWidget(value)
            cell.caption = label(number.caption, role="caption", wrap=True)
            box.addWidget(cell.caption)
            box.addStretch(1)  # top-aligned: every caption starts under its number
            cell.setToolTip(plain_tip(number.tip))
            self.cells[number.kind] = cell
        self.columns = 0
        self._place()  # in its layout before it's ever shown
        self.empty.setVisible(not numbers)

    def one_row_fits(self) -> bool:
        """Whether every number and its caption fit side by side, each caption on one line."""
        cells = list(self.cells.values())
        if len(cells) <= 2:
            return True
        margins = self.body.contentsMargins()
        room = self.width() - margins.left() - margins.right()
        room -= self.row.horizontalSpacing() * (len(cells) - 1)
        widest = max(
            max(c.caption.fontMetrics().horizontalAdvance(c.caption.text()),
                c.layout().itemAt(0).widget().sizeHint().width())
            for c in cells
        )  # fmt: skip
        return widest * len(cells) <= room

    def _place(self) -> None:
        cells = list(self.cells.values())
        columns = len(cells) if self.one_row_fits() else 2
        if columns == self.columns:
            return
        self.columns = columns
        for cell in cells:
            self.row.removeWidget(cell)
        for column in range(4):
            self.row.setColumnStretch(column, 1 if column < columns else 0)
        for i, cell in enumerate(cells):
            self.row.addWidget(cell, i // columns, i % columns, Qt.AlignmentFlag.AlignTop)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._place()

    def shown(self) -> dict[str, tuple[str, str]]:
        """{kind: (number, caption)} as on screen, for tests."""
        return {n.kind: (n.value, n.caption) for n in self.numbers}


class Banner(QFrame):
    """A one-line notice on the status line, like "Your October recap is ready. Open"."""

    opened = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(NOTICE_HEIGHT)
        self.setProperty("role", "banner")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 2, 6, 2)
        row.setSpacing(4)
        # Keeps its short sentence whole; the longer past-recaps offer shortens first.
        self.text = ElidedLabel(min_width=210)
        row.addWidget(self.text)
        self.open_button = QPushButton("Open")
        self.open_button.setProperty("role", "link")
        self.open_button.setProperty("compact", True)
        self.open_button.clicked.connect(self._open)
        row.addWidget(self.open_button)
        close = QPushButton("Dismiss")
        close.setProperty("compact", True)
        close.setProperty("role", "link")
        close.clicked.connect(self.hide_banner)
        row.addWidget(close)

    def show_text(self, text: str) -> None:
        self.text.setText(text)
        if self.isHidden():
            self.setVisible(True)  # already in the strip's layout
            motion.fade_in([self], stagger=False)

    def hide_banner(self) -> None:
        self.setVisible(False)

    def _open(self) -> None:
        self.hide_banner()
        self.opened.emit()


class PastRecaps(QFrame):
    """The offer to make recaps for past months, then their progress, then done: all on
    the status line, so it never moves the cards (2.3, mockup A approved 2026-10-19)."""

    accepted = Signal()
    declined = Signal()
    opened = Signal()
    PROGRESS_WIDTH = 140

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(NOTICE_HEIGHT)
        self.setProperty("role", "banner")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 2, 6, 2)
        row.setSpacing(8)
        self.text = ElidedLabel()  # gives up width before the page scrolls sideways
        row.addWidget(self.text)
        self.progress = QProgressBar()
        self.progress.setObjectName("RecapProgress")
        self.progress.setFixedWidth(self.PROGRESS_WIDTH)
        self.progress.setTextVisible(False)
        row.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.make_button = QPushButton("Make them")
        self.make_button.setProperty("role", "primary")
        self.make_button.clicked.connect(self._accept)
        row.addWidget(self.make_button)
        self.later_button = QPushButton("Not now")
        self.later_button.clicked.connect(self._decline)
        row.addWidget(self.later_button)
        for button in (self.make_button, self.later_button):
            button.setProperty("compact", True)  # no taller than the status line
        self.open_button = QPushButton("Open Rev")
        self.open_button.setProperty("role", "link")
        self.open_button.setProperty("compact", True)
        self.open_button.clicked.connect(self._open)
        row.addWidget(self.open_button)
        self.dismiss_button = QPushButton("Dismiss")
        self.dismiss_button.setProperty("compact", True)
        self.dismiss_button.setProperty("role", "link")
        self.dismiss_button.clicked.connect(self.hide_notice)
        row.addWidget(self.dismiss_button)

    def _show(self, text: str, *visible: QWidget) -> None:
        self.text.setText(text)
        parts = (
            self.progress, self.make_button, self.later_button, self.open_button,
            self.dismiss_button,
        )  # fmt: skip
        for widget in parts:
            widget.setVisible(widget in visible)  # each is in this row's layout already
        if self.isHidden():
            self.setVisible(True)  # already in the strip's layout
            motion.fade_in([self], stagger=False)

    def offer(self, text: str) -> None:
        self._show(text, self.make_button, self.later_button)

    def making(self, done: int, total: int, name: str = "") -> None:
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(done)
        where = f" ({name})" if name else ""
        self._show(f"Making recaps: {done} of {total}{where}", self.progress)

    def finished(self, made: int) -> None:
        if made:
            text = f"Made {made} past {'recap' if made == 1 else 'recaps'}."
            self._show(text, self.open_button, self.dismiss_button)
        else:
            self._show("Your past months had nothing to recap.", self.dismiss_button)

    def hide_notice(self) -> None:
        self.setVisible(False)

    def _accept(self) -> None:
        self.accepted.emit()

    def _decline(self) -> None:
        self.hide_notice()
        self.declined.emit()

    def _open(self) -> None:
        self.hide_notice()
        self.opened.emit()


def book_caption(book: activity.Book) -> str:
    """Like "You 4.5★ · Hardcover 3.8" (one decimal, like TMDB's, so it fits one line)."""
    mine = f"You {book.my_rating:g}★" if book.my_rating else "Not rated"
    return f"{mine} · Hardcover {book.average:.1f}" if book.average else mine


def rated_caption(item: activity.Rated) -> str:
    """Like "You 8.5 · TMDB 7.2"."""
    mine = f"You {item.my_rating:g}"
    return f"{mine} · TMDB {item.average:.1f}" if item.average else mine


def finished_tip(show: overview.FinishedShow) -> str:
    """The tooltip adds MAL's main title when the card shows the English one."""
    if show.main_title == show.title:
        return ""
    return f"{show.title}\n{show.main_title}\n{finished_caption(show)}"


def finished_caption(show: overview.FinishedShow) -> str:
    """Like "You 8 · MAL 7.60": short enough for one line under a poster."""
    if show.my_score is None:
        return "Not scored"
    mine = f"You {show.my_score:g}"
    return f"{mine} · MAL {show.community_mean:.2f}" if show.community_mean is not None else mine
