"""Search at the top of the sidebar: a field, and a list that drops down under it as you type.

The field lives in the sidebar under the profile switcher; collapsed to the icon rail it is
a search icon, and the window opens the sidebar for it. The list is not a window: it is a
child of the main window's central widget, raised over the page, so it never takes focus
from the field (the field keeps every keystroke), never flashes up as a stray window, and
grabs like everything else. Typing is debounced (a search runs once typing pauses), reads
only the in-memory index (taste/search.py, built on a worker thread), and the rows are
plain text. Up and Down move through the results; Enter in the field opens the full
results page (taste.desktop.search_page), but Enter on a row the arrow keys moved to opens
that result (the highlighted first row is only a default, not a choice). Esc clears the
field and gives focus back to where it was.

The list stays open for as long as the field has text and updates in place. Backspacing to
nothing waits a moment before closing it, so a retype in that moment finds it still there
(it used to vanish and fade back in).

A medium shows its best few matches; "Show more" under them reveals 15 more at a time (up
to the best 60, kept from the one search), and is a stop for Up and Down and Enter like any
result. The list fades in when it opens, and its rows are made ahead of the first search
(one per tick, from the moment the field is entered), so the first keystroke binds rows
that exist.
"""

from __future__ import annotations

import contextlib
import weakref
from functools import partial

import shiboken6
from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste.desktop import motion, theme
from taste.desktop.art import ArtTile
from taste.desktop.context import AppContext
from taste.desktop.nav import nav_button
from taste.desktop.widgets import ACCENTS, ElidedLabel, label
from taste.search import (
    GROUP_FETCH,
    GROUP_LIMIT,
    GROUP_PAGE,
    MEDIA,
    UNTITLED,
    Group,
    Hit,
    Index,
)

POPUP_WIDTH = 380
FADE_MS = 140  # the drop-down fading in
EMPTY_CLOSE_MS = 220  # an empty field closes the list after this long, not at once
PREWARM_ROWS = 20  # result rows made ahead of the first search
MORE_HEIGHT = 34
POPUP_MAX_HEIGHT = 560
POSTER = QSize(30, 44)
SQUARE = QSize(40, 40)
ROW_HEIGHT = 56
# Which accent each medium's pictures use (a placeholder is lettered in it).
ACCENT_NAME = {
    "anime": "anime",
    "film": "screen",
    "tv": "screen",
    "book": "books",
    "artist": "music",
    "track": "music",
}


class SearchField(QLineEdit):
    """The line edit, passing the list's keys on instead of acting on them: Up and Down,
    Enter, and Esc. (Handled here, in the widget itself, and not by an event filter on
    it: Qt could call a filter while a closing window is torn down.)"""

    step = Signal(int)
    submitted = Signal()
    escaped = Signal()
    entered = Signal()
    left = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step.emit(-1 if key == Qt.Key.Key_Up else 1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submitted.emit()
        elif key == Qt.Key.Key_Escape:
            self.escaped.emit()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusInEvent(event)
        self.entered.emit()

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self.left.emit()


class ResultRow(QWidget):
    """A small picture, the name, and a line under it. Clicking picks it. Rows are reused
    from one keystroke to the next (`bind` gives one a new result): making thirty widgets
    on every keystroke took more time than the search."""

    clicked = Signal(object)

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.hit: Hit | None = None
        self.setProperty("role", "search-row")
        self.setProperty("current", False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(ROW_HEIGHT)
        box = QHBoxLayout(self)
        box.setContentsMargins(8, 6, 8, 6)
        box.setSpacing(10)
        self.art = ArtTile(ctx.art, POSTER, radius=5)
        box.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.title = ElidedLabel("", min_width=40)
        self.line = ElidedLabel("", role="muted", min_width=40)
        words.addStretch(1)
        words.addWidget(self.title)
        words.addWidget(self.line)
        words.addStretch(1)
        box.addLayout(words, 1)

    def bind(self, hit: Hit) -> None:
        if hit == self.hit:  # the same result as the last keystroke's: nothing to redo
            return
        self.hit = hit
        self.art.set_size(SQUARE if hit.medium in ("artist", "track") else POSTER)
        self.art.accent = QColor(ACCENTS.get(ACCENT_NAME.get(hit.medium, "anime"), theme.LILAC))
        title = hit.title.strip() or UNTITLED  # a row is never blank
        self.title.setText(title)
        self.line.setText(hit.line)
        self.art.set_art(hit.art, title)
        # The two labels are elided pieces; a screen reader gets the row as one thing.
        self.setAccessibleName(f"{title}. {hit.line}" if hit.line else title)

    def set_current(self, current: bool) -> None:
        if self.property("current") == current:
            return
        self.setProperty("current", current)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()  # so the release comes here, not to the window behind

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if (
            self.hit is not None
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit(self.hit)


class MoreRow(QWidget):
    """A "Show 15 more anime" line under a medium's results. It is a stop for Up and Down
    like a result, and Enter or a click opens the next 15."""

    clicked = Signal(str)  # the medium to reveal more of

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.medium = ""
        self.setProperty("role", "search-row")
        self.setProperty("current", False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(MORE_HEIGHT)
        box = QHBoxLayout(self)
        box.setContentsMargins(52, 0, 8, 0)
        self.text = ElidedLabel("", role="search-more", min_width=40)
        box.addWidget(self.text)

    def bind(self, medium: str, text: str) -> None:
        self.medium = medium
        self.text.setText(text)
        self.setAccessibleName(f"{text}. Press Enter.")

    def set_current(self, current: bool) -> None:
        if self.property("current") == current:
            return
        self.setProperty("current", current)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit(self.medium)


class SearchResults(QFrame):
    """The drop-down: group headings, rows, and notes in a scroll area. The widgets are
    pooled: a keystroke relabels the ones it needs and hides the rest."""

    chosen = Signal(object)  # a Hit
    highlighted = Signal(str)  # what the field should describe: the current row, or ""

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("SearchResults")
        self.rows: list[ResultRow] = []  # the results showing, in order
        self.stops: list[QWidget] = []  # the results and "Show more" lines, in order
        self.headings: list[QLabel] = []
        self.notes: list[QLabel] = []
        self.mores: list[MoreRow] = []
        self._row_pool: list[ResultRow] = []
        self._heading_pool: list[QLabel] = []
        self._note_pool: list[QLabel] = []
        self._more_pool: list[MoreRow] = []
        self._groups: list[Group] = []  # what the last search found
        self._shown: dict[str, int] = {}  # how many of each medium's matches show
        self._fade = None  # the running fade-in, if any
        self.current = -1  # a place in `stops`
        self.navigated = False  # the arrow keys moved the highlight (so Enter opens that row)
        self._prewarm_timer = QTimer(self)  # a timer of its own: it goes when this does
        self._prewarm_timer.setSingleShot(True)
        self._prewarm_timer.timeout.connect(self.prewarm)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("SearchScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(self.scroll)
        self.body = QWidget()
        self.body.setObjectName("SearchList")
        self.list = QVBoxLayout(self.body)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(0)
        self.scroll.setWidget(self.body)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.hide()  # with its parent already set

    # -- filling it --------------------------------------------------------------------

    def clear(self) -> None:
        """Nothing showing. The widgets stay in their pools."""
        self._groups = []
        self._arrange([])
        self.rows, self.stops, self.mores = [], [], []
        self.current = -1
        self.navigated = False
        self.highlighted.emit("")

    def _arrange(self, widgets: list[QWidget]) -> None:
        """Lay out exactly these, in order; every other pooled widget is hidden."""
        while self.list.count():
            self.list.takeAt(0)
        keep = {id(w) for w in widgets}
        pools = (*self._row_pool, *self._heading_pool, *self._note_pool, *self._more_pool)
        for pooled in pools:
            if id(pooled) not in keep and not pooled.isHidden():
                pooled.hide()
        for widget in widgets:
            self.list.addWidget(widget)
            if not widget.isVisible():  # not isHidden(): a new child isn't "hidden" yet
                widget.show()
        self.list.addStretch(1)

    def _from(self, pool: list, at: int, make):
        while len(pool) <= at:
            pool.append(make())
        return pool[at]

    # Headings and notes belong to the body from the start, like rows: made without a
    # parent, each prewarmed one was a hidden window of its own until a search placed it.
    def _make_note(self) -> QLabel:
        note = label("", role="search-note", wrap=True)
        note.setParent(self.body)
        return note

    def _make_heading(self) -> QLabel:
        heading = label("", role="search-heading")
        heading.setParent(self.body)
        font = heading.font()
        font.setCapitalization(QFont.Capitalization.AllUppercase)  # the text stays as written
        heading.setFont(font)
        return heading

    def _make_row(self) -> ResultRow:
        row = ResultRow(self.ctx, self.body)
        row.clicked.connect(self._row_clicked)
        return row

    def _make_more(self) -> MoreRow:
        more = MoreRow(self.body)
        more.clicked.connect(self.expand)
        return more

    def prewarm(self) -> None:
        """Make the rows the first search will need, one per tick of the event loop, so
        no single frame pays for them (a hidden row costs nothing to keep)."""
        if len(self._row_pool) < PREWARM_ROWS:
            self._from(self._row_pool, len(self._row_pool), self._make_row)
            self._prewarm_timer.start(0)
        elif len(self._heading_pool) < len(MEDIA):
            self._from(self._heading_pool, len(self._heading_pool), self._make_heading)
            self._prewarm_timer.start(0)

    def show_note(self, text: str) -> None:
        note = self._from(self._note_pool, 0, self._make_note)
        note.setText(text)
        self._groups = []
        self.rows, self.headings, self.notes, self.mores = [], [], [note], []
        self.stops = []
        self._arrange([note])
        self.current = -1
        self.navigated = False
        self.highlighted.emit("")

    def show_groups(self, groups: list[Group]) -> None:
        """A new search: each medium starts with its best few."""
        self._groups = groups
        self._shown = {g.medium: min(GROUP_LIMIT, len(g.hits)) for g in groups}
        self._render()
        self.current = -1
        self.navigated = False
        self.set_current(0 if self.stops else -1)

    def expand(self, medium: str) -> None:
        """ "Show more": the next GROUP_PAGE of one medium. The highlight moves to the first
        new result, so Down goes on from where the list was."""
        group = next((g for g in self._groups if g.medium == medium), None)
        if group is None:
            return
        first_new = self._shown.get(medium, 0)
        self._shown[medium] = min(first_new + GROUP_PAGE, len(group.hits))
        self._render()
        target = group.hits[first_new] if first_new < len(group.hits) else None
        at = next((i for i, w in enumerate(self.stops) if getattr(w, "hit", None) == target), -1)
        self.current = -1
        self.set_current(at if at >= 0 else (0 if self.stops else -1))

    def _render(self) -> None:
        shown: list[QWidget] = []
        self.rows, self.headings, self.notes, self.mores, self.stops = [], [], [], [], []
        for group in self._groups:
            heading = self._from(self._heading_pool, len(self.headings), self._make_heading)
            heading.setText(group.label)
            self.headings.append(heading)
            shown.append(heading)
            count = self._shown.get(group.medium, 0)
            for hit in group.hits[:count]:
                row = self._from(self._row_pool, len(self.rows), self._make_row)
                row.bind(hit)
                row.set_current(False)
                self.rows.append(row)
                self.stops.append(row)
                shown.append(row)
            hidden = len(group.hits) - count
            if hidden > 0:
                more = self._from(self._more_pool, len(self.mores), self._make_more)
                step = min(GROUP_PAGE, hidden)
                more.bind(group.medium, f"Show {step} more {group.label.lower()}")
                more.set_current(False)
                self.mores.append(more)
                self.stops.append(more)
                shown.append(more)
            elif group.total > count:
                left = group.total - count
                note = self._from(self._note_pool, len(self.notes), self._make_note)
                note.setText(f"and {left:,} more {group.label.lower()}: type more to narrow it")
                self.notes.append(note)
                shown.append(note)
        self._arrange(shown)

    # -- the selection -----------------------------------------------------------------

    @property
    def current_row(self) -> ResultRow | None:
        """The highlighted result, or None when "Show more" (or nothing) is highlighted."""
        if 0 <= self.current < len(self.stops):
            stop = self.stops[self.current]
            return stop if isinstance(stop, ResultRow) else None
        return None

    def set_current(self, index: int) -> None:
        if self.stops and 0 <= self.current < len(self.stops):
            self.stops[self.current].set_current(False)
        self.current = index if self.stops and 0 <= index < len(self.stops) else -1
        if self.current >= 0:
            stop = self.stops[self.current]
            stop.set_current(True)
            self.scroll.ensureWidgetVisible(stop, 0, 24)
            if isinstance(stop, ResultRow):
                number = self.rows.index(stop) + 1
                self.highlighted.emit(
                    f"{stop.accessibleName()}. Result {number} of {len(self.rows)}."
                )
            else:
                self.highlighted.emit(stop.accessibleName())
        else:
            self.highlighted.emit("")

    def move(self, delta: int) -> None:
        """Up or Down: one stop, stopping at either end."""
        if self.stops:
            self.navigated = True
            self.set_current(min(max(self.current + delta, 0), len(self.stops) - 1))

    def choose(self, index: int | None = None) -> bool:
        """Pick a result (`index` counts results only; the highlighted one by default).
        On "Show more" it reveals more instead. Returns whether there was anything to pick."""
        if index is None:
            if not 0 <= self.current < len(self.stops):
                return False
            stop = self.stops[self.current]
            if isinstance(stop, MoreRow):
                self.expand(stop.medium)
            else:
                self.chosen.emit(stop.hit)
            return True
        if not 0 <= index < len(self.rows):
            return False
        self.chosen.emit(self.rows[index].hit)
        return True

    def _row_clicked(self, hit: Hit) -> None:
        self.chosen.emit(hit)

    # -- opening -----------------------------------------------------------------------

    def fade_open(self) -> None:
        """A short fade as the list first appears (not on every keystroke). Nothing at Off."""
        if self._fade is not None:
            self._fade.stop()
            self._fade = None
        ms = motion.duration(FADE_MS)
        if not ms:
            self.setGraphicsEffect(None)
            return
        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(0.0)
        self.setGraphicsEffect(effect)
        self._fade = motion.tween(0.0, 1.0, partial(self._fade_step, effect), ms, owner=self)
        if self._fade is not None:
            self._fade.finished.connect(self._fade_done)

    def _fade_step(self, effect: QGraphicsOpacityEffect, value: float) -> None:
        with contextlib.suppress(RuntimeError):  # the effect was dropped between two frames
            effect.setOpacity(value)

    def _fade_done(self) -> None:
        self._fade = None
        self.setGraphicsEffect(None)  # an effect slows painting: gone once the fade is over

    # -- where it is -------------------------------------------------------------------

    def place(self, anchor: QWidget) -> None:
        """Under `anchor`, over the page, never past the window's edges."""
        root = self.parentWidget()
        if root is None:
            return
        origin = anchor.mapTo(root, QPoint(0, anchor.height() + 4))
        width = max(min(POPUP_WIDTH, root.width() - origin.x() - 12), 200)
        room = max(root.height() - origin.y() - 16, 120)
        self.list.activate()
        wanted = self.body.sizeHint().height() + 14
        height = min(wanted, POPUP_MAX_HEIGHT, room)
        self.setGeometry(origin.x(), origin.y(), width, height)
        self.raise_()


class SearchBox(QWidget):
    """The field (or, collapsed, an icon) and the list under it."""

    DELAY_MS = 40  # long enough that fast typing is one search, short enough to feel instant

    picked = Signal(object)  # a Hit: open it
    search_requested = Signal(str)  # Enter in the field: show every match on the results page
    rail_clicked = Signal()  # the icon in the collapsed rail
    left = Signal()  # focus went elsewhere, a result was picked, or Esc: done searching
    nowhere_to_go = Signal()  # Esc, with nothing to hand focus back to

    def __init__(self, ctx: AppContext, popup_parent: QWidget) -> None:
        super().__init__()
        self.ctx = ctx
        self.index: Index | None = None
        self.include_nsfw = False
        self.shown_for = ""  # the text the list last answered
        self.searches = 0
        self._before: weakref.ref | None = None  # what had focus before Ctrl+K
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.field = SearchField()
        self.field.setObjectName("SearchField")
        self.field.setPlaceholderText("Search")
        self.field.setClearButtonEnabled(False)
        self.field.setAccessibleName("Search your library")
        self.field.setToolTip("Search your library (Ctrl+K)")
        self.field.addAction(
            QIcon(theme.icon("search", color=theme.MUTED, size=16)),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        box.addWidget(self.field)
        self.rail = nav_button("search")
        self.rail.setToolTip("Search (Ctrl+K)")
        self.rail.setAccessibleName("Search")
        self.rail.clicked.connect(self.rail_clicked)
        box.addWidget(self.rail)
        self.rail.setVisible(False)  # the field shows until the sidebar collapses
        self.results = SearchResults(ctx, popup_parent)
        self.results.chosen.connect(self._chosen)
        self.results.highlighted.connect(self._describe)  # bound method: dropped with the box
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(self.DELAY_MS)
        self.timer.timeout.connect(self._search_now)
        self.empty_timer = QTimer(self)  # closes the list once the field has stayed empty
        self.empty_timer.setSingleShot(True)
        self.empty_timer.setInterval(EMPTY_CLOSE_MS)
        self.empty_timer.timeout.connect(self._close_if_empty)
        self.field.textChanged.connect(self._typed)
        self.field.step.connect(self._step)
        self.field.submitted.connect(self._submit)
        self.field.escaped.connect(self._escape)
        self.field.entered.connect(self._entered)
        self.field.left.connect(self._left)

    def _describe(self, text: str) -> None:
        """Arrow keys move a highlight the field keeps focus through, so a screen reader
        hears the highlighted result from the field's description."""
        self.field.setAccessibleDescription(text)

    # -- the index -----------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self.index is not None

    def set_index(self, index: Index, include_nsfw: bool) -> None:
        self.index = index
        self.include_nsfw = include_nsfw
        self._refresh_open_list()

    def clear_index(self) -> None:
        """Forget the library (a profile switch, a changed setting): nothing is listed
        from an index that may show what it shouldn't until a new one arrives."""
        self.index = None
        self._refresh_open_list()

    def _refresh_open_list(self) -> None:
        if self.results.isVisible() or self.timer.isActive():
            self.timer.stop()
            self.show_results(self.field.text())

    # -- typing --------------------------------------------------------------------------

    def _typed(self, text: str) -> None:
        if text.strip():
            self.empty_timer.stop()
            self.timer.start()
        elif text:
            self.timer.stop()  # only spaces: the list stays as it is
        else:
            self.timer.stop()
            self.shown_for = ""
            if self.results.isVisible():
                self.empty_timer.start()  # a retype in this moment finds the list still there
            else:
                self.close_results()

    def _close_if_empty(self) -> None:
        if not self.field.text():
            self.close_results()

    def _search_now(self) -> None:
        self.show_results(self.field.text())

    def show_results(self, text: str) -> None:
        """Answer `text` now: the groups from the index, or a note. Nothing is read from
        the database."""
        self.timer.stop()
        self.empty_timer.stop()
        self.searches += 1
        self.shown_for = text
        query = text.strip()
        if not query:
            self.close_results()
            return
        if self.index is None:
            self.results.show_note("Still reading your library. Try again in a moment.")
        else:
            groups = self.index.search(query, include_nsfw=self.include_nsfw, limit=GROUP_FETCH)
            if groups:
                self.results.show_groups(groups)
            else:
                self.results.show_note(f"Nothing found for “{query}”")
        if not self.results.isVisible():
            self.results.fade_open()
        self.results.show()
        self.reposition()

    def reposition(self) -> None:
        if self.results.isVisible():
            self.results.place(self.field if not self.field.isHidden() else self.rail)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self.reposition()  # the sidebar slides open: the list follows its width

    def close_results(self) -> None:
        self.timer.stop()
        self.empty_timer.stop()
        self.results.hide()
        self.results.clear()

    # -- keys ----------------------------------------------------------------------------

    def _step(self, delta: int) -> None:
        if self.timer.isActive():  # a keystroke's search is still pending: run it first
            self.show_results(self.field.text())
        self.results.move(delta)

    def _submit(self) -> None:
        """Enter. On a row the arrow keys moved to, it opens that result (or "Show more");
        otherwise it asks for the results page with everything the field found."""
        if self.timer.isActive():
            self.show_results(self.field.text())
        if self.results.isVisible() and self.results.navigated:
            self.results.choose()
            return
        query = self.field.text().strip()
        if query:
            self.field.clear()
            self.close_results()  # first: the page opens after the list has gone
            self.search_requested.emit(query)

    def _chosen(self, hit: Hit) -> None:
        self.field.clear()  # and with it the list
        self.close_results()  # first; the window opens the result after this
        self.picked.emit(hit)

    def _escape(self) -> None:
        self.field.clear()
        self.close_results()
        target = self._before() if self._before is not None else None
        self._before = None
        if (
            target is not None
            and shiboken6.isValid(target)
            and target.isVisible()
            and target.isEnabled()
        ):
            target.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.field.clearFocus()
            self.nowhere_to_go.emit()
        self.left.emit()

    def _entered(self) -> None:
        self.results.prewarm()  # the rows the first keystroke will want, one per tick
        if self.field.text().strip() and not self.results.isVisible():
            self.timer.start()  # back from another window: show the list again

    def _left(self) -> None:
        self.timer.stop()
        self.results.hide()  # the text stays, so coming back finds it
        self.left.emit()

    # -- from the window -----------------------------------------------------------------

    def focus_field(self) -> None:
        """Ctrl+K and the rail icon: put the cursor in the field, remembering where it was."""
        current = QApplication.focusWidget()
        if current is not None and current is not self.field:
            self._before = weakref.ref(current)
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.field.selectAll()

    def set_collapsed(self, collapsed: bool) -> None:
        """The icon alone in the rail, or the field."""
        self.field.setHidden(collapsed)
        self.rail.setHidden(not collapsed)
        if collapsed:
            self.close_results()
        else:
            self.reposition()
