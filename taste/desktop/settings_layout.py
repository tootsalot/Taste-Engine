"""The Settings page's building blocks: the tab bar of sections, one setting's tile, and a
card of tiles in an even grid.

The page (settings_page.py) shows one section at a time. Its tabs run across the top, as
pills like the main sidebar's, and wrap onto a second line in a narrow window. Every
setting is a tile built the same way: its name and sentence on the left, its control on
the right in a column of one width, so it is always plain which control belongs to which
setting.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from taste.desktop import theme
from taste.desktop.nav import NavButton
from taste.desktop.widgets import Card, card_title

CONTROL_WIDTH = 280  # the column every tile's control sits in (right-aligned)
SPIN_WIDTH = 160  # a number field is narrower than a text field or a list
WIDE_CONTROL = 600  # a row of checkboxes sits under its text, and stops here
CONTENT_MAX = 1800  # the page's cards never run wider than this, however wide the window
TWO_COLUMNS_AT = 1450  # tile area at least this wide: two tiles to a row, else one
TILE_GAP = 14
TILE_PADDING = (18, 14)  # left and right, top and bottom
TEXT_MIN = 120  # a tile's text column never gets narrower
TAB_GAP = 4
TAB_PAD = 24  # a tab's width: its (bold) text and this much around it (10 px padding left)


class FlowLayout(QLayout):
    """Items side by side, wrapping onto new lines when the width runs out (the tab bar
    in a narrow window)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 (Qt naming)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 (Qt naming)
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 (Qt naming)
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt naming)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt naming)
        return self._place(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 (Qt naming)
        super().setGeometry(rect)
        self._place(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 (Qt naming)
        shown = [i for i in self._items if not i.isEmpty()]
        if not shown:
            return QSize(0, 0)
        return QSize(
            max(i.sizeHint().width() for i in shown), max(i.sizeHint().height() for i in shown)
        )

    def _place(self, rect: QRect, apply: bool) -> int:
        x, y, row_height = rect.x(), rect.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, row_height = rect.x(), y + row_height + TAB_GAP, 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + TAB_GAP
            row_height = max(row_height, size.height())
        return y - rect.y() + row_height


class TabButton(NavButton):
    """A tab: Left and Right (and Up and Down) pass on as `step`, like the sidebar's rows."""

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        delta = {
            Qt.Key.Key_Left: -1,
            Qt.Key.Key_Up: -1,
            Qt.Key.Key_Right: 1,
            Qt.Key.Key_Down: 1,
        }.get(event.key())
        if delta:
            self.step.emit(delta)
        else:
            super().keyPressEvent(event)


class SectionTabs(QWidget):
    """A row of pills across the top, one per section, one of them on, wrapping onto a
    second line when the window is narrow. A note (the count of Advanced settings) can
    follow the last tab.

    Left and Right (also Up and Down) move through the visible ones and choose as they go,
    like the sidebar. Only the chosen tab is in the Tab order (Tab moves on into the page;
    the arrows move within the tabs), the way a tab strip behaves.
    """

    chosen = Signal(str)  # a section was picked by click or key (not by set_current)

    def __init__(self, sections: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self.flow = FlowLayout(self)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, TabButton] = {}
        for key, text in sections:
            button = TabButton(text)
            button.setProperty("role", "nav")
            button.setProperty("accent", "lilac")
            button.setCheckable(True)
            # The width follows the bold text in the font the stylesheet gives it (the chosen
            # tab is bold), so every tab has the same room around its words.
            button.ensurePolished()
            bold = QFont(button.font())
            bold.setWeight(QFont.Weight.Bold)
            button.setFixedSize(QFontMetrics(bold).horizontalAdvance(text) + TAB_PAD, theme.NAV_ROW)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setAccessibleName(text)
            button.step.connect(self._step)
            button.clicked.connect(lambda _checked=False, k=key: self._pick(k))
            self.group.addButton(button)
            self.flow.addWidget(button)
            self.buttons[key] = button

    def add_note(self, note: QLabel) -> None:
        """A line of small text after the last tab, level with the tabs' words."""
        note.setFixedHeight(theme.NAV_ROW)
        note.setContentsMargins(12, 0, 0, 0)
        note.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.flow.addWidget(note)

    def current(self) -> str:
        return next((k for k, b in self.buttons.items() if b.isChecked()), "")

    def shown(self) -> list[str]:
        """The sections in the bar now, in order."""
        return [k for k, b in self.buttons.items() if not b.isHidden()]

    def set_shown(self, keys) -> None:
        for key, button in self.buttons.items():
            button.setVisible(key in keys)
        self.flow.invalidate()

    def set_current(self, key: str) -> None:
        """Turn a tab on without telling anyone (the page already knows)."""
        for name, button in self.buttons.items():
            button.setFocusPolicy(
                Qt.FocusPolicy.StrongFocus if name == key else Qt.FocusPolicy.NoFocus
            )
        self.buttons[key].setChecked(True)

    def _pick(self, key: str) -> None:
        self.chosen.emit(key)

    def _step(self, delta: int) -> None:
        """An arrow key: the next visible section, wrapping round."""
        shown = self.shown()
        sender = self.sender()
        here = next((k for k, b in self.buttons.items() if b is sender), None)
        if here not in shown:
            return
        target = shown[(shown.index(here) + delta) % len(shown)]
        self.chosen.emit(target)
        self.buttons[target].setFocus()  # the page has set it to take focus by now


class WrapLabel(QLabel):
    """Plain wrapped text that always has the height its lines need. A wrapped label
    inside several nested layouts was given one line's height (its second line cut off)
    when the layout above it didn't pass its height-for-width up, so this one asks for
    its own minimum height each time its width changes."""

    def __init__(self, text: str = "", role: str | None = None) -> None:
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            self.setProperty("role", role)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt naming)
        return False  # the layouts above cached it badly; the label sets its own height

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        hint = super().sizeHint()
        width = self.width() if self.width() > 60 else hint.width()
        need = QLabel.heightForWidth(self, width)
        return QSize(hint.width(), need if need > 0 else hint.height())

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        super().setText(text)
        self._fit_height()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self) -> None:
        # QLabel's answer never goes below the label's own minimum height, so a height set
        # for a narrow moment (a hidden section laid out at its minimum width) would stay
        # for good: ask with no minimum.
        before = self.minimumHeight()
        self.setMinimumHeight(0)
        need = QLabel.heightForWidth(self, self.width())
        if need <= 0:
            self.setMinimumHeight(before)
            return
        self.setMinimumHeight(need)
        if need != before:
            self.updateGeometry()


def help_text(text: str) -> WrapLabel:
    """A setting's sentence: quiet (small, muted), wrapped in full, never cut."""
    widget = WrapLabel(text, role="caption")
    widget.setAccessibleDescription(text)
    widget.setMinimumWidth(TEXT_MIN)
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return widget


class SettingTile(QFrame):
    """A setting: its name with a plain sentence under it on the left, and its control
    on the right, vertically centered, in a column `CONTROL_WIDTH` wide (a field fills
    it, a number field is `SPIN_WIDTH`, a checkbox, switch, or button sits at its right
    edge). Every setting looks like this. The one exception is a row of checkboxes, which
    sits under the sentence, inside the same tile. `advanced` tiles show only in Advanced.
    """

    def __init__(
        self,
        name: str,
        help_label: QLabel,
        control: QWidget,
        advanced: bool = False,
    ) -> None:
        super().__init__()
        self.setProperty("role", "setting-tile")
        # Tiles in a grid share the width evenly, whatever their words need.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.advanced = advanced
        self.active = True  # part of the page's mode (a tile not in a layout yet is no window)
        self.control = control
        self.name = WrapLabel(name)
        bold = QFont(self.name.font())
        bold.setWeight(QFont.Weight.DemiBold)
        self.name.setFont(bold)
        self.name.setMinimumWidth(TEXT_MIN)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.help = help_label
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(3)
        text.addWidget(self.name)
        text.addWidget(self.help)
        text.addStretch(1)
        across, down = TILE_PADDING
        if hasattr(control, "boxes"):  # a row of checkboxes (settings_page.ChoiceBoxes)
            control.setMaximumWidth(WIDE_CONTROL)
            column = QVBoxLayout(self)
            column.setContentsMargins(across, down, across, down)
            column.setSpacing(10)
            column.addLayout(text)
            column.addWidget(control)
            return
        row = QHBoxLayout(self)
        row.setContentsMargins(across, down, across, down)
        row.setSpacing(20)
        row.addLayout(text, 1)
        row.addWidget(self._slot(control), 0, Qt.AlignmentFlag.AlignVCenter)

    def set_active(self, active: bool) -> None:
        """Show or hide the tile for the page's mode (the card places the tiles again)."""
        self.active = active
        self.setVisible(active)

    @staticmethod
    def _slot(control: QWidget) -> QWidget:
        """The column a control sits in, always CONTROL_WIDTH wide and always at the
        tile's right edge."""
        slot = QWidget()
        slot.setFixedWidth(CONTROL_WIDTH)
        inside = QHBoxLayout(slot)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.addStretch(1)
        if isinstance(control, (QSpinBox, QDoubleSpinBox)):
            control.setFixedWidth(SPIN_WIDTH)
        elif isinstance(control, (QLineEdit, QComboBox)):
            control.setFixedWidth(CONTROL_WIDTH)
        inside.addWidget(control)
        return slot


class FormCard(Card):
    """A card of setting tiles in an even grid: one tile to a row when narrow, two when
    the card is wide. Tiles in a row are as tall as the tallest, and tiles hidden by the
    page's mode leave no gap. The card is only as tall as its tiles."""

    def __init__(self, title: str, rows: Sequence[SettingTile]) -> None:
        super().__init__()
        self.rows = list(rows)
        self.body.addWidget(card_title(title))
        self.tiles = QWidget()
        self.grid = QGridLayout(self.tiles)
        self.grid.setContentsMargins(0, 4, 0, 0)
        self.grid.setHorizontalSpacing(TILE_GAP)
        self.grid.setVerticalSpacing(TILE_GAP)
        self.body.addWidget(self.tiles)
        # Fills the empty cell of a last row, so a lone tile is as wide as its neighbors.
        self.filler = QWidget(self.tiles)
        self.filler.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.filler.setFixedHeight(0)
        self.columns = 0
        self.set_columns(1)

    def visible_rows(self) -> list[SettingTile]:
        return [row for row in self.rows if row.active]

    def has_rows(self) -> bool:
        return bool(self.visible_rows())

    def set_columns(self, columns: int) -> None:
        self.columns = columns
        self.reflow()

    def reflow(self) -> None:
        """Place the visible tiles again (after a mode or a width change), row by row."""
        for row in self.rows:
            self.grid.removeWidget(row)
        for column in range(max(self.columns, 2)):
            self.grid.setColumnStretch(column, 1 if column < self.columns else 0)
        self.grid.removeWidget(self.filler)
        shown = self.visible_rows()
        for i, row in enumerate(shown):
            # Into the grid first, so no widget is ever shown without a parent.
            self.grid.addWidget(row, i // self.columns, i % self.columns)
        gap = -len(shown) % self.columns
        if gap and shown:
            self.grid.addWidget(self.filler, len(shown) // self.columns, self.columns - gap)
        self.filler.setVisible(bool(gap and shown))
        self.grid.invalidate()


def columns_for(area_width: int) -> int:
    """How many tiles to a row in a card whose tiles have `area_width` px to share."""
    return 2 if area_width >= TWO_COLUMNS_AT else 1
