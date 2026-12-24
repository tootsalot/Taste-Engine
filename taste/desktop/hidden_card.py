"""Settings' Hidden picks card: every title "Not interested" hid, newest first, each
with an Undo, PAGE_SIZE to a page (the pager of the details pop-up). Undo brings the
title back once the lists are recomputed from the cache (the main window starts that, as
it does after a recommendation setting changes)."""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPushButton, QWidget

from taste import local_time, recommend, settings
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.details_dialog import PAGE_SIZE, Pager
from taste.desktop.widgets import Card, ElidedLabel, card_title, label
from taste.recommend import Hidden

EMPTY_TEXT = "Nothing hidden. Not interested on a pick hides it here."
TITLE_MAX = 560  # a title is cut here, so the kind, date, and Undo stay close beside it
SEASONS_NOTE = (
    "Hiding an anime also hides its other seasons, so Undo on one season can leave it "
    "hidden while another hidden season still covers it."
)


class HiddenRow:
    """One hidden title: its data always, and its widgets (in the card's grid, so the
    columns line up) once its page is first shown. A long list makes widgets for only the
    page in front: 500 hidden titles took 0.4 s to build every time Settings reloaded."""

    def __init__(self, item: Hidden, when: str) -> None:
        self.item = item
        self.when_text = when
        self.built = False
        self.title: ElidedLabel | None = None
        self.medium = self.when = self.undo = None

    def build(self) -> None:
        item = self.item
        self.title = ElidedLabel(item.title)
        self.title.setMaximumWidth(TITLE_MAX)
        self.medium = label(item.medium, role="muted")
        self.when = label(self.when_text, role="muted")
        self.undo = QPushButton("Undo")
        self.undo.setProperty("compact", True)
        self.undo.setToolTip("Let it be suggested again.")
        self.built = True

    def widgets(self) -> tuple[QWidget, ...]:
        if not self.built:
            return ()
        return (self.title, self.medium, self.when, self.undo)

    def set_visible(self, visible: bool) -> None:
        for widget in self.widgets():
            widget.setVisible(visible)


class HiddenPicksCard(Card):
    undone = Signal(str)  # the title that can be suggested again
    PAGE_SIZE = PAGE_SIZE  # rows to a page, so a long list never takes over the page

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.rows: list[HiddenRow] = []
        self.page = 0
        self.body.addWidget(card_title("Hidden picks"))
        self.empty = label(EMPTY_TEXT, role="muted", wrap=True)
        self.body.addWidget(self.empty)
        self.list_box = QWidget()
        self.grid = QGridLayout(self.list_box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(6)
        # Title, kind, date, Undo, then a spare column that takes the rest of a wide row, so
        # the kind and date stay right after the title (the title shortens first when tight).
        self.grid.setColumnStretch(4, 1)
        self.body.addWidget(self.list_box)
        pager_row = QHBoxLayout()
        self.pager = Pager("anime")
        self.pager.changed.connect(self.go_to)
        pager_row.addWidget(self.pager)
        pager_row.addStretch()
        self.body.addLayout(pager_row)
        self.left_out = label("", role="muted", wrap=True)
        self.body.addWidget(self.left_out)
        self.note = label(SEASONS_NOTE, role="caption", wrap=True)
        self.body.addWidget(self.note)
        self._show_state()

    def set_profile(self, profile_id: str | None) -> None:
        """The Settings page's refresh, which follows this, reads the rows."""
        self.profile_id = profile_id
        self.page = 0

    @profile_guard
    def refresh(self) -> None:
        """Read the hidden titles again and redraw the rows."""
        found: list[Hidden] = []
        left_out = 0
        tz_name = "UTC"
        if self.profile_id:
            conn = self.ctx.connect(self.profile_id)
            try:
                include = bool(settings.get(conn, "include_nsfw"))
                found, left_out = recommend.hidden_titles(conn, include_nsfw=include)
                tz_name = settings.get(conn, "timezone")
            finally:
                conn.close()
        for row in self.rows:
            for widget in row.widgets():
                self.grid.removeWidget(widget)
                widget.deleteLater()
        now = self.ctx.now()
        self.rows = [
            HiddenRow(item, local_time.describe(item.dismissed_at, tz_name, now)) for item in found
        ]
        title = "title" if left_out == 1 else "titles"
        self.left_out.setText(
            f"{left_out} hidden {title} not shown (Include NSFW anime is off)" if left_out else ""
        )
        self._show_state()

    def _show_state(self) -> None:
        count = len(self.rows)
        self.empty.setVisible(count == 0 and not self.left_out.text())
        self.list_box.setVisible(count > 0)
        pages = max(1, -(-count // self.PAGE_SIZE))
        self.page = min(self.page, pages - 1)  # an Undo on the last row of the last page
        first = self.page * self.PAGE_SIZE
        for i, row in enumerate(self.rows):
            on_page = first <= i < first + self.PAGE_SIZE
            if on_page and not row.built:
                row.build()
                # Into the grid first, so no widget is ever shown without a parent.
                for column, widget in enumerate(row.widgets()):
                    self.grid.addWidget(widget, i, column)
                row.undo.clicked.connect(self._undo_clicked)
            row.set_visible(on_page)
        self.pager.setVisible(pages > 1)
        self.pager.set_pages(self.page, pages)
        self.left_out.setVisible(bool(self.left_out.text()))
        self.note.setVisible(any(row.item.kind == "anime" for row in self.rows))

    def visible_rows(self) -> list[HiddenRow]:
        """The rows on the page in front (the only ones with widgets on show)."""
        return [row for row in self.rows if row.built and not row.title.isHidden()]

    def go_to(self, page: int) -> None:
        self.page = page
        self._show_state()

    def _undo_clicked(self) -> None:
        button = self.sender()
        row = next((r for r in self.rows if r.built and r.undo is button), None)
        if row is not None:
            self.undo(row.item.kind, row.item.item_key)

    def undo(self, kind: str, item_key: str) -> None:
        """Forget a "Not interested" off the UI thread (a sync may hold the database).
        Once it's saved, redraw and say which title can come back; if it fails, the row
        stays and its Undo works again."""
        if not self.profile_id:
            return
        row = next(
            (r for r in self.rows if (r.item.kind, r.item.item_key) == (kind, item_key)), None
        )
        title = row.item.title if row is not None else ""
        if row is not None and row.built:
            row.undo.setEnabled(False)  # one click is enough; it comes back if this fails
        self.ctx.writes.submit(
            self.profile_id,
            partial(recommend.undismiss, kind=kind, item_key=item_key),
            partial(self._undone, self.profile_id, kind, item_key, title),
            owner=self,
            failure=f"Couldn't undo hiding {title or 'that pick'}.",
        )

    def _undone(self, profile_id: str, kind: str, item_key: str, title: str, _result, error):
        if profile_id != self.profile_id:
            return  # another profile is showing now; its rows are its own
        if error:
            for row in self.rows:
                if row.built and (row.item.kind, row.item.item_key) == (kind, item_key):
                    row.undo.setEnabled(True)
            return
        self.refresh()
        self.undone.emit(title)
