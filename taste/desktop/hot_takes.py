"""The Hot takes card on the Anime, Books, and Films and TV pages.

Two columns side by side: the titles I rate furthest above the crowd, and furthest
below it (taste.hottakes, Qt-free). Each row is the same card a chart's list shows
(details_dialog.DetailRow) and opens the details sheet a search result opens. The rows
exist from the start and are relabeled on every refresh, so a span switch builds no
widgets.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from taste import hottakes
from taste.desktop import theme
from taste.desktop.context import AppContext
from taste.desktop.details_dialog import DetailRow
from taste.desktop.item_dialog import open_item
from taste.desktop.widgets import Card, card_title, label, section
from taste.details import Row
from taste.hottakes import HotTakes
from taste.search import Hit

ROW_GAP = 8


class TakeColumn(QWidget):
    """A small heading over as many rows as the hot_takes_count setting asks for, or a
    quiet line when there are none."""

    picked = Signal(object)  # the Row

    def __init__(self, ctx: AppContext, kind: str, heading: str) -> None:
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(ROW_GAP)
        self.heading = section(heading)
        box.addWidget(self.heading)
        self.empty = label("", role="muted", wrap=True)
        box.addWidget(self.empty)
        self.rows: list[DetailRow] = []
        for _ in range(hottakes.MOST):  # as many as the setting can ask for
            row = DetailRow(ctx, kind)
            row.picked.connect(self.picked)
            box.addWidget(row)
            row.setVisible(False)  # after it has a parent: no stray window
            self.rows.append(row)
        box.addStretch(1)
        self.empty.setVisible(False)

    def set_rows(self, rows: tuple[Row, ...], empty_text: str) -> None:
        for widget, row in zip(self.rows, rows, strict=False):
            widget.bind(row)
        for at, widget in enumerate(self.rows):
            widget.setVisible(at < len(rows))
        self.empty.setText(empty_text)
        self.empty.setVisible(not rows)

    def shown(self) -> list[Row]:
        """The rows on screen, for tests."""
        return [w.row for w in self.rows if not w.isHidden() and w.row is not None]


class HotTakesCard(Card):
    """ "Hot takes": where my score and the crowd's are furthest apart, both ways."""

    picked = Signal(object)  # a Row to open

    def __init__(self, ctx: AppContext, kind: str) -> None:
        super().__init__()
        self.title = card_title("Hot takes")
        self.body.addWidget(self.title)
        self.note = label("", role="muted", wrap=True)
        self.body.addWidget(self.note)
        columns = QHBoxLayout()
        columns.setSpacing(theme.GAP)
        self.higher = TakeColumn(ctx, kind, "You rate higher")
        self.lower = TakeColumn(ctx, kind, "You rate lower")
        for column in (self.higher, self.lower):
            column.picked.connect(self.picked)
            columns.addWidget(column, 1)
        self.body.addLayout(columns, 1)

    def set_takes(self, hot: HotTakes, span: str) -> None:
        crowd = hot.crowd
        when = "" if span == "all" else f" in {span}"
        self.higher.set_rows(hot.higher, f"Nothing{when} you rate above {crowd}.")
        self.lower.set_rows(hot.lower, f"Nothing{when} you rate below {crowd}.")
        if hot.considered:
            self.note.setText(
                f"Where you and {crowd} disagree most. A title counts once "
                f"{hot.minimum:,} people have rated it there."
            )
        else:
            self.note.setText(
                f"Nothing{when} has {hot.minimum:,} or more {crowd} ratings yet, so there's "
                "nothing to compare."
            )


def open_take(ctx: AppContext, parent: QWidget, profile_id: str | None, row: Row):
    """A take's details sheet, the one its search result opens."""
    if not row.medium or row.key is None:
        return None
    hit = Hit(row.medium, row.key, row.title, row.subtitle, row.art)
    return open_item(ctx, parent, profile_id, hit)
