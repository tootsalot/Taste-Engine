"""The sidebar: page buttons, Settings pinned to the bottom, and when data last synced.

It offers the bits of QListWidget the app used (count, item, currentRow,
setCurrentRow, currentRowChanged), built from buttons so Settings can sit at the
bottom with the sync line above it.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from taste.desktop import theme
from taste.desktop.widgets import ElidedLabel, label, plain_tip

ICON = QSize(18, 18)
# The pill a page's row fills when it is current, in that page's medium color (the
# styles in theme.py read this property; every other row is lilac).
ACCENTS = {"Anime": "anime", "Music": "music", "Books": "books", "Films and TV": "screen"}


class NavButton(QPushButton):
    """A sidebar row that passes Up and Down on as `step` (-1 or 1). The keys are handled
    here, not by an event filter on the row: Qt can call a filter on a child widget while
    a closing window is torn down, after its Python side is gone."""

    step = Signal(int)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        delta = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(event.key())
        if delta:
            self.step.emit(delta)
        else:
            super().keyPressEvent(event)


def nav_button(icon: str, text: str = "", accent: str = "lilac") -> NavButton:
    """A full-width sidebar row: icon 10 px in, then the page name."""
    button = NavButton(text)
    button.setProperty("role", "nav")
    button.setProperty("accent", accent)
    button.setIcon(theme.icon(icon, selected=theme.ON_ACCENT))
    button.setIconSize(ICON)
    button.setFixedHeight(theme.NAV_ROW)  # the stylesheet holds it there too (theme.py)
    button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class NavList(QWidget):
    currentRowChanged = Signal(int)  # noqa: N815 (QListWidget's name)

    def __init__(
        self,
        pages: Sequence[tuple[str, str]],
        bottom: int,
        groups: dict[int, tuple[str, int]] | None = None,
    ) -> None:
        """`pages` are (name, icon). Pages from index `bottom` on sit at the bottom.

        `groups` starts a section with a small heading: {first row: (heading, rows)}
        (Reports: Anime, Music, Books, Films and TV). Its rows line up with the others;
        the heading and the space above it set them apart. Collapsed to icons, the
        heading becomes a thin line.
        """
        super().__init__()
        self.names = [name for name, _ in pages]
        self.headings: list[tuple[QWidget, QWidget]] = []
        self.collapsed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: list[NavButton] = []

        self.status = QWidget()
        status_row = QHBoxLayout(self.status)
        # The dot's center lines up with the icons' (10 px padding + half of 18 px).
        status_row.setContentsMargins(16, 6, 4, 6)
        status_row.setSpacing(8)
        self.status_dot = QFrame()
        self.status_dot.setObjectName("StatusDot")
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setProperty("state", "idle")
        # Left-aligned, or the row centers it once the words hide in the collapsed rail.
        status_row.addWidget(
            self.status_dot, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # Two lines at most ("Synced yesterday at / 3:03 AM"), then "…" with the whole
        # text on hover, so a long time never gets cut off mid-word at the edge.
        self.status_text = ElidedLabel("Not synced yet", role="caption", lines=2)
        status_row.addWidget(self.status_text, 1)

        for index, (name, icon) in enumerate(pages):
            if index == bottom:
                layout.addStretch(1)
                layout.addWidget(self.status)
            if groups and index in groups:
                text = label(groups[index][0].upper(), role="nav-heading")
                line = QFrame()
                line.setProperty("role", "nav-line")
                line.setFixedHeight(1)
                layout.addSpacing(14)
                layout.addWidget(text)
                layout.addWidget(line)
                line.setVisible(False)
                self.headings.append((text, line))
            button = nav_button(icon, name, ACCENTS.get(name, "lilac"))
            button.setCheckable(True)
            button.step.connect(self._step)
            self.group.addButton(button, index)
            layout.addWidget(button)
            self.buttons.append(button)
        self.group.idToggled.connect(self._on_toggled)

    def _step(self, delta: int) -> None:
        """Up and Down move between pages, like the list this replaced."""
        button = self.sender()
        if button not in self.buttons:
            return
        row = (self.buttons.index(button) + delta) % len(self.buttons)
        self.setCurrentRow(row)
        self.buttons[row].setFocus()

    # -- the QListWidget-like part -------------------------------------------

    def count(self) -> int:
        return len(self.buttons)

    def item(self, row: int) -> QPushButton:
        return self.buttons[row]

    def currentRow(self) -> int:  # noqa: N802 (Qt naming, like QListWidget)
        return self.group.checkedId()

    def setCurrentRow(self, row: int) -> None:  # noqa: N802 (Qt naming, like QListWidget)
        if 0 <= row < len(self.buttons):
            self.buttons[row].setChecked(True)

    def _on_toggled(self, row: int, checked: bool) -> None:
        if checked:
            self.currentRowChanged.emit(row)

    def focus_current(self) -> None:
        row = max(self.currentRow(), 0)
        self.buttons[row].setFocus()

    # -- looks -----------------------------------------------------------------

    def set_collapsed(self, collapsed: bool) -> None:
        """Icons only, with the names as tooltips, or icons and names."""
        self.collapsed = collapsed
        for button, name in zip(self.buttons, self.names, strict=True):
            button.setText("" if collapsed else name)
            button.setToolTip(name if collapsed else "")
        self.status_text.setVisible(not collapsed)
        for text, line in self.headings:
            text.setVisible(not collapsed)
            line.setVisible(collapsed)

    def set_status(self, text: str, state: str, details: str = "") -> None:
        """The last sync, under the pages. Collapsed, only the dot shows; hover for words."""
        self.status_text.setText(text)
        self.status_dot.setToolTip(plain_tip("\n".join(filter(None, (text, details)))))
        # No details: leave the tip to the label, which shows the whole text when cut.
        whole = "\n".join(filter(None, (text, details)))
        self.status_text.setToolTip(plain_tip(whole) if details else "")
        self.status_dot.setProperty("state", state)
        self.status_dot.style().unpolish(self.status_dot)
        self.status_dot.style().polish(self.status_dot)
