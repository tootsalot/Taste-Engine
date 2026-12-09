"""The sheet a chart click opens: what is behind the bar, as a list.

One sheet for every chart (taste.desktop.sheets: a panel that slides up over the dimmed
page inside the main window, with an x, Esc, and a click on the dimmed page to close it).
A page hands it a query (a taste.details function with its arguments filled in); the
query runs on a worker thread with its own database connection, so the window never waits
for it. Until the rows arrive the sheet already shows its final shape (a color strip, a
header and a few shimmering placeholder rows), so it never sits as an empty panel with
"Loading…". It is about 60% of the main window's width and 70% of its height, centered.

Rows are cards: a small poster or cover (through ctx.art, which loads and fades in off
the UI thread), a name, a line under it, and the number for that row, in one column when
the window is narrow and two when it is wide. A long list shows PAGE_SIZE rows at a time
with Previous, page numbers and Next (the arrow keys too). Only the rows of the page on
screen exist as widgets (the same few are relabeled on every page), so a list of a
thousand tracks costs what one of fifteen does. Everything is plain text.

A row for a title, book, or track opens its details (the sheet a search result opens,
taste.desktop.item_dialog) over the list: a click, or Enter or Space on a row Tab reached.
Closing that sheet brings the list back on the same page.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QShortcut,
)
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste import db, profiles
from taste.desktop import motion, theme
from taste.desktop.art import ArtTile
from taste.desktop.context import AppContext
from taste.desktop.sheets import CLOSE_ROOM, Sheet
from taste.desktop.widgets import (
    ACCENTS,
    ElidedLabel,
    ScrollArea,
    heading,
    label,
    plain_tip,
    set_role,
)
from taste.desktop.workers import CallWorker
from taste.details import Details, Row

PAGE_SIZE = 15
SKELETONS = 8  # placeholder rows while the list loads
SQUARE = QSize(56, 56)  # album covers
POSTER = QSize(44, 62)  # posters and book covers
ROW_HEIGHT = 78
TWO_COLUMNS = 760  # the list's width from which rows go two across
SHIMMER_MS = 1500
SHARE_WIDE, SHARE_TALL = 0.60, 0.70  # of the main window
MIN_SIZE, MAX_SIZE = QSize(520, 440), QSize(1240, 960)
# What a page of a chart calls its medium, to the accent name the theme knows.
ACCENT_NAME = {"anime": "anime", "music": "music", "books": "books", "screen": "screen"}
KIND_ALIAS = {"film": "screen", "tv": "screen", "book": "books"}


def accent_name(kind: str) -> str:
    kind = KIND_ALIAS.get(kind, kind)
    return ACCENT_NAME.get(kind, "anime")


def _read(path: Path, query: Callable) -> Details:
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise profiles.ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        return query(conn)
    finally:
        conn.close()


def page_slots(page: int, pages: int) -> list[int | None]:
    """The page numbers the pager shows, as zero-based pages, with None for a gap ("…"):
    all of them up to seven, else the first and last with the ones around this one."""
    if pages <= 7:
        return list(range(pages))
    last = pages - 1
    if page <= 3:
        return [*range(5), None, last]
    if page >= last - 3:
        return [0, None, *range(last - 4, pages)]
    return [0, None, page - 1, page, page + 1, None, last]


def window_size(host: QWidget | QSize | None) -> QSize:
    """About 60% of the main window's width and 70% of its height, within limits. `host`
    is the room it opens in: a size, or the widget that has it."""
    if host is None:
        area = QSize(1280, 800)
    elif isinstance(host, QSize):
        area = host
    else:
        area = host.size()
    wide = min(max(round(area.width() * SHARE_WIDE), MIN_SIZE.width()), MAX_SIZE.width())
    tall = min(max(round(area.height() * SHARE_TALL), MIN_SIZE.height()), MAX_SIZE.height())
    return QSize(wide, tall)


class DetailRow(QWidget):
    """A card: a picture, a name with a line under it, and the number for this row.
    Rows are reused from page to page (`bind` gives one a new row). A row that has details
    to open (`Row.medium`) takes clicks and the keyboard and says so with `picked`."""

    picked = Signal(object)  # the Row

    def __init__(self, ctx: AppContext, kind: str, row: Row | None = None) -> None:
        super().__init__()
        self.row = row
        self.kind = kind
        self.opens = False  # this row opens a details sheet
        accent = accent_name(kind)
        self.setProperty("role", "detail-row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(ROW_HEIGHT)
        box = QHBoxLayout(self)
        box.setContentsMargins(10, 8, 16, 8)
        box.setSpacing(12)
        size = SQUARE if accent == "music" else POSTER
        self.art = ArtTile(ctx.art, size, radius=8, accent=ACCENTS.get(accent, theme.LILAC))
        box.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addStretch(1)
        self.title = ElidedLabel("", min_width=80)
        words.addWidget(self.title)
        self.subtitle = ElidedLabel("", role="muted", min_width=80)
        words.addWidget(self.subtitle)
        words.addStretch(1)
        box.addLayout(words, 1)
        self.value = label("", role="detail-value")
        self.value.setProperty("accent", accent)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        box.addWidget(self.value)
        if row is not None:
            self.bind(row)  # after the art has a parent: no stray window

    def bind(self, row: Row) -> None:
        self.row = row
        self.title.setText(row.title.strip() or "Untitled")  # never a blank row
        self.subtitle.setText(row.subtitle)
        self.subtitle.setVisible(bool(row.subtitle))
        self.value.setText(row.value)
        self.art.set_art(row.art, row.title)
        self.setToolTip(plain_tip("\n".join(t for t in (row.title, row.subtitle) if t)))
        self.setAccessibleName(". ".join(t for t in (row.title, row.subtitle, row.value) if t))
        self.opens = bool(row.medium) and row.key is not None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self.opens else Qt.FocusPolicy.NoFocus)
        if self.opens:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setAccessibleDescription("Opens its details")
        else:
            self.unsetCursor()
            self.setAccessibleDescription("")

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.opens and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.picked.emit(self.row)
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()  # so the release comes here

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if (
            self.opens
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.picked.emit(self.row)


class Skeleton(QWidget):
    """A placeholder for a row ("row") or a line of text ("bar"): flat shapes in the card
    tones, with a soft highlight sweeping across them while `phase` runs from 0 to 1. One
    animation in the dialog sets every phase; a placeholder only paints."""

    def __init__(self, shape: str = "row", width: int = 0, height: int = ROW_HEIGHT) -> None:
        super().__init__()
        self.shape = shape
        self.phase = -1.0  # below zero: no highlight (still, or finished)
        self._ink = QPainterPath()
        if width:
            self.setFixedWidth(width)
        self.setFixedHeight(height)
        if shape == "bar":
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_phase(self, phase: float) -> None:
        self.phase = phase
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        w, h = float(self.width()), float(self.height())
        ink = QPainterPath()
        if self.shape == "bar":
            ink.addRoundedRect(QRectF(0, 0, w, h), h / 2, h / 2)
        else:
            art = h - 16
            ink.addRoundedRect(QRectF(10, 8, art * 0.8, art), 8, 8)
            left = 10 + art * 0.8 + 12
            ink.addRoundedRect(QRectF(left, h / 2 - 15, min(w * 0.32, 260), 11), 5.5, 5.5)
            ink.addRoundedRect(QRectF(left, h / 2 + 4, min(w * 0.2, 160), 9), 4.5, 4.5)
            ink.addRoundedRect(QRectF(w - 16 - 64, h / 2 - 5, 64, 10), 5, 5)
        self._ink = ink

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            if self.shape == "row":
                painter.setBrush(QColor(theme.SURFACE))
                painter.drawRoundedRect(QRectF(self.rect()), 14, 14)
            painter.setBrush(QColor(theme.RAISED))
            painter.drawPath(self._ink)
            if self.phase >= 0:
                band = max(self.width() * 0.35, 80.0)
                x = -band + self.phase * (self.width() + band)
                glow = QLinearGradient(x, 0, x + band, 0)
                clear = QColor(255, 255, 255, 0)
                soft = QColor(255, 255, 255, 26)
                glow.setColorAt(0.0, clear)
                glow.setColorAt(0.5, soft)
                glow.setColorAt(1.0, clear)
                painter.setClipPath(self._ink)
                painter.fillRect(self.rect(), glow)
        finally:
            painter.end()


class AccentStrip(QWidget):
    """The thin strip along the sheet's top edge, in the medium's color. Its ends curve
    with the sheet's rounded corners."""

    HEIGHT = 4

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = QColor(color)
        self.radius = theme.CARD_RADIUS
        self.setFixedHeight(self.HEIGHT)

    def set_color(self, color: str) -> None:
        self.color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            outline = QPainterPath()  # the sheet's own outline, seen from the strip
            outline.addRoundedRect(
                QRectF(0.5, 0.5, self.width() - 1.0, self.radius * 4.0), self.radius, self.radius
            )
            painter.setClipPath(outline)
            painter.fillRect(self.rect(), self.color)
        finally:
            painter.end()


class Pager(QWidget):
    """Previous, the page numbers, and Next. `changed` carries the page asked for."""

    changed = Signal(int)

    def __init__(self, accent: str) -> None:
        super().__init__()
        self.accent = accent
        self.page = 0
        self.pages = 1
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self.previous = QPushButton("Previous")
        self.previous.setProperty("compact", True)
        self.previous.setAccessibleName("Previous page")
        self.previous.clicked.connect(self._previous)
        box.addWidget(self.previous)
        self.numbers: list[QPushButton] = []
        self._targets: list[int | None] = []
        for slot in range(7):
            button = QPushButton("")
            button.setProperty("role", "page")
            button.setProperty("accent", accent)
            button.clicked.connect(partial(self._number, slot))
            box.addWidget(button)
            self.numbers.append(button)
        self.next = QPushButton("Next")
        self.next.setProperty("compact", True)
        self.next.setAccessibleName("Next page")
        self.next.clicked.connect(self._next)
        box.addWidget(self.next)

    def set_accent(self, accent: str) -> None:
        self.accent = accent
        for button in self.numbers:
            button.setProperty("accent", accent)
            set_role(button, "page")

    def set_pages(self, page: int, pages: int) -> None:
        self.page, self.pages = page, max(pages, 1)
        self._targets = page_slots(page, self.pages)
        for slot, button in enumerate(self.numbers):
            target = self._targets[slot] if slot < len(self._targets) else None
            if slot >= len(self._targets):
                button.setVisible(False)
                continue
            button.setVisible(True)
            current = target == page
            button.setProperty("current", current)
            if target is None:
                button.setText("…")
                button.setEnabled(False)
                button.setAccessibleName("More pages")
            else:
                button.setText(str(target + 1))
                button.setEnabled(True)
                button.setAccessibleName(f"Page {target + 1}")
            set_role(button, "page")
        self.previous.setEnabled(page > 0)
        self.next.setEnabled(page < self.pages - 1)

    def _number(self, slot: int) -> None:
        target = self._targets[slot] if slot < len(self._targets) else None
        if target is not None and target != self.page:
            self.changed.emit(target)

    def _previous(self) -> None:
        if self.page > 0:
            self.changed.emit(self.page - 1)

    def _next(self) -> None:
        if self.page < self.pages - 1:
            self.changed.emit(self.page + 1)


class DetailsDialog(Sheet):
    """A sheet over the dimmed page: Esc, the x, or a click outside closes it."""

    def __init__(
        self,
        ctx: AppContext,
        profile_id: str,
        query: Callable,
        kind: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.kind = kind
        self.profile_id = profile_id
        self.opened = None  # the details sheet a row opened last (tests look at it)
        self.loaded = False  # the rows (or the failure) are in
        self.items: list[Row] = []  # every row of the list
        self.rows: list[DetailRow] = []  # the rows on screen: this page's
        self.page = 0
        self.pages = 1
        self._pool: list[DetailRow] = []  # the row widgets, made as a page needs them
        self._columns = 0
        self._accent = accent_name(kind)
        accent_color = ACCENTS.get(self._accent, theme.LILAC)
        self.setWindowTitle("Details")
        self.setAccessibleName("Loading the list")
        self.setMinimumSize(MIN_SIZE)
        self.resize(window_size(None))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.strip = AccentStrip(accent_color)
        outer.addWidget(self.strip)
        body = QVBoxLayout()
        body.setContentsMargins(*theme.DIALOG_MARGINS)
        body.setSpacing(12)
        outer.addLayout(body, 1)

        # Header: a title and a count line. Placeholders stand in until the rows arrive.
        self.heading = heading("", theme.DIALOG_TITLE_PX)
        self.heading.setWordWrap(True)
        self.heading.setContentsMargins(0, 0, CLOSE_ROOM - 16, 0)  # the x is up there
        self.heading.setVisible(False)
        body.addWidget(self.heading)
        count_line = QHBoxLayout()  # the count line, and which rows of it are on screen
        count_line.setSpacing(12)
        self.summary = label("", role="muted", wrap=True)
        self.summary.setVisible(False)
        count_line.addWidget(self.summary, 1)
        self.showing = label("", role="caption")
        self.showing.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        count_line.addWidget(self.showing)
        body.addLayout(count_line)
        self.title_skeleton = Skeleton("bar", 280, 26)
        self.summary_skeleton = Skeleton("bar", 190, 14)
        body.addWidget(self.title_skeleton)
        body.addWidget(self.summary_skeleton)

        # The list: placeholders, then the page's rows, in a grid of one or two columns.
        self.scroll = ScrollArea()
        self.scroll.setObjectName("DetailsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        body.addWidget(self.scroll, 1)
        holder = QWidget()
        holder.setObjectName("DetailsList")
        held = QVBoxLayout(holder)
        held.setContentsMargins(0, 0, 8, 0)
        held.setSpacing(10)
        self.scroll.setWidget(holder)
        self.skeleton_box = QWidget()
        self.skeleton_grid = QGridLayout(self.skeleton_box)
        self.skeleton_grid.setContentsMargins(0, 0, 0, 0)
        self.skeleton_grid.setSpacing(10)
        held.addWidget(self.skeleton_box)
        self.skeletons = [Skeleton("row") for _ in range(SKELETONS)]
        self.rows_box = QWidget()
        self.rows_grid = QGridLayout(self.rows_box)
        self.rows_grid.setContentsMargins(0, 0, 0, 0)
        self.rows_grid.setSpacing(10)
        held.addWidget(self.rows_box)
        self.rows_box.setVisible(False)
        self.empty = label("Nothing to list", role="muted")
        held.addWidget(self.empty)
        self.empty.setVisible(False)
        self.more = label("", role="muted")
        held.addWidget(self.more)
        self.more.setVisible(False)
        held.addStretch(1)
        self.scroll.viewport_resized.connect(self._on_width)

        self.note = label("", role="caption", wrap=True)
        body.addWidget(self.note)
        self.note.setVisible(False)

        # The bottom bar: the pager (closing is the x at the top right).
        bar = QHBoxLayout()
        bar.setSpacing(12)
        bar.addStretch(1)
        self.pager = Pager(self._accent)
        self.pager.changed.connect(self.go_to)
        self.pager.setVisible(False)
        bar.addWidget(self.pager)
        body.addLayout(bar)

        # The keyboard walks the pages while focus is in this sheet (not in the window).
        for key, step in (
            (Qt.Key.Key_Left, self.previous_page),
            (Qt.Key.Key_Right, self.next_page),
        ):
            shortcut = QShortcut(QKeySequence(key), self, step)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.set_preferred(window_size(None))

        self._arrange(1)  # the placeholders' places; the real width sets the columns
        self._shimmer = QVariantAnimation(self)  # one animation for every placeholder
        self._shimmer.setDuration(SHIMMER_MS)
        self._shimmer.setStartValue(0.0)
        self._shimmer.setEndValue(1.0)
        self._shimmer.setLoopCount(-1)
        self._shimmer.valueChanged.connect(self._shimmer_step)  # a bound method

        # Resolved here, on the UI thread: a data folder that changes under the worker
        # (a test ending) can't send it to another file.
        worker = CallWorker(partial(_read, profiles.db_path(profile_id), query))
        worker.done.connect(self._on_loaded)  # a bound method: Qt drops it with the dialog
        worker.profile_id = profile_id  # deleting the profile waits for it (it holds the file)
        ctx.track(worker)  # so closing the app waits for it, even if this dialog is gone
        worker.start()

    # -- how it opens -------------------------------------------------------------------

    def preferred_size(self, area: QSize) -> QSize:
        """About 60% by 70% of the window it opens in, with the room a sheet keeps."""
        wanted = window_size(area)
        return QSize(
            min(wanted.width(), area.width() - 48), min(wanted.height(), area.height() - 48)
        )

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        if not self.loaded:
            self._start_shimmer()

    def _start_shimmer(self) -> None:
        if motion.level() == "full" and self._shimmer.state() != QVariantAnimation.State.Running:
            self._shimmer.start()

    def _shimmer_step(self, value) -> None:
        for piece in (self.title_skeleton, self.summary_skeleton, *self.skeletons):
            if piece.isVisible():
                piece.set_phase(float(value))

    def _stop_loading(self) -> None:
        self._shimmer.stop()
        for piece in (self.title_skeleton, self.summary_skeleton):
            piece.setVisible(False)
        self.skeleton_box.setVisible(False)

    # -- the rows -----------------------------------------------------------------------

    def _on_loaded(self, found: Details | None, error: str) -> None:
        self.loaded = True
        self._stop_loading()
        if error or found is None:
            self.heading.setText("Couldn't load this list")
            self.heading.setVisible(True)
            self.summary.setText("Close this and try again in a moment.")
            self.summary.setVisible(True)
            self.setAccessibleName("Couldn't load this list")
            return
        self.show_details(found)

    def show_details(self, found: Details) -> None:
        self.setWindowTitle(found.title)
        self.heading.setText(found.title)
        self.heading.setVisible(True)
        self.summary.setText(found.summary)
        self.summary.setVisible(True)
        self.kind = found.kind
        self._accent = accent_name(found.kind)
        self.strip.set_color(ACCENTS.get(self._accent, theme.LILAC))
        self.pager.set_accent(self._accent)
        self.items = list(found.rows)
        self.pages = max(1, -(-len(self.items) // PAGE_SIZE))
        self.empty.setVisible(not found.rows)
        self.more.setText(f"and {found.more:,} more")
        self.more.setVisible(found.more > 0)
        self.note.setText(found.note)
        self.note.setVisible(bool(found.note))
        self.setAccessibleName(f"{found.title}. {found.summary}")
        self._show_page(0, fade=True)

    def _row(self, at: int) -> DetailRow:
        """The widget for the at-th row of a page, made the first time a page needs it."""
        while len(self._pool) <= at:
            widget = DetailRow(self.ctx, self.kind)
            widget.picked.connect(self.open_row)  # a bound method: Qt drops it with the sheet
            self.rows_grid.addWidget(
                widget,
                len(self._pool) // max(self._columns, 1),
                len(self._pool) % max(self._columns, 1),
            )
            widget.show()
            self._pool.append(widget)
        return self._pool[at]

    def _show_page(self, page: int, fade: bool = False) -> None:
        self.page = min(max(page, 0), self.pages - 1)
        start = self.page * PAGE_SIZE
        chunk = self.items[start : start + PAGE_SIZE]
        self.rows = []
        for at, row in enumerate(chunk):
            widget = self._row(at)
            widget.bind(row)
            widget.setVisible(True)
            self.rows.append(widget)
        for widget in self._pool[len(chunk) :]:
            widget.setVisible(False)
        self.rows_box.setVisible(bool(chunk))
        self.pager.setVisible(self.pages > 1)
        self.pager.set_pages(self.page, self.pages)
        if chunk:
            self.showing.setText(f"{start + 1:,} to {start + len(chunk):,} of {len(self.items):,}")
        else:
            self.showing.setText("")
        self.scroll.verticalScrollBar().setValue(0)
        if fade and chunk:
            motion.fade_in([self.rows_box], stagger=False)

    def open_row(self, row: Row):
        """Open a row's details over this list; closing them brings the list back."""
        from taste.desktop.item_dialog import open_row_details  # it imports this module

        self.opened = open_row_details(self.ctx, self, self.profile_id, row)
        return self.opened

    def go_to(self, page: int) -> None:
        if self.loaded and self.items and 0 <= page < self.pages and page != self.page:
            self._show_page(page, fade=True)

    def next_page(self) -> None:
        self.go_to(self.page + 1)

    def previous_page(self) -> None:
        self.go_to(self.page - 1)

    # -- one column or two --------------------------------------------------------------

    def _on_width(self, width: int) -> None:
        columns = 2 if width >= TWO_COLUMNS else 1
        if columns != self._columns:
            self._arrange(columns)

    def _arrange(self, columns: int) -> None:
        """Put the placeholders and the row widgets in a grid `columns` across."""
        self._columns = columns
        for grid, widgets in (
            (self.skeleton_grid, self.skeletons),
            (self.rows_grid, self._pool),
        ):
            for widget in widgets:
                grid.removeWidget(widget)
            for at, widget in enumerate(widgets):
                grid.addWidget(widget, at // columns, at % columns)
                if grid is self.skeleton_grid:
                    widget.show()
            for column in range(2):
                grid.setColumnStretch(column, 1 if column < columns else 0)


def open_details(
    ctx: AppContext, parent: QWidget, profile_id: str | None, query: Callable, kind: str
) -> DetailsDialog | None:
    """Show what is behind a bar. None while the app is closing or the profile is gone."""
    if not profile_id or not ctx.may_start_job(profile_id):
        return None
    dialog = DetailsDialog(ctx, profile_id, query, kind, parent)
    dialog.open()
    return dialog
