"""In-app sheets: what used to be pop-up windows, drawn inside the main window.

A sheet is a panel that slides up over a dimmed page. It is a child widget of the main
window's central widget (never a window of its own, so there is no second title bar and
nothing for the window manager to animate), with an x at its top right. Esc closes it,
so does a click on the dimmed page, and keyboard focus moves into it and goes back to where
it was when it closes. Tab never leaves it (the panel is a `Qt.SubWindow`, which Qt treats
as the end of the focus chain). One sheet is open at a time: opening another replaces the
first at once, unless it opens over it (`open_over`: a row of a chart's list opening that
title's details), and then closing the top one brings back the one under it as it was.

The dimming is one painted widget (`SheetHost`), and the panel's fade is a second one
(`_Fade`, the panel's own color painted over it, the same idea as `motion.Veil`): no
graphics effect anywhere, so nothing re-renders off screen on every frame. Opening is a
slide up with a fade (Full), a fade (Reduced), or nothing (Off); closing is the same
played back, a little quicker.

`Sheet` mimics the parts of QDialog the app uses (`open`, `exec`, `accept`, `reject`,
`done`, `close`, `result`, `accepted`, `rejected`, `finished`, `isModal`), so the dialogs
that became sheets keep their callers. A sheet that was never given a window to open in
shows as an ordinary top-level widget, which is how the unit tests build them.
"""

from __future__ import annotations

import weakref

from PySide6.QtCore import QEventLoop, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from taste.desktop import motion, theme
from taste.desktop.widgets import heading, label

OPEN_MS = 240
CLOSE_MS = 170  # a little quicker than it opened
RISE = 40  # pixels the panel travels, at Full motion only
DIM_ALPHA = 0.62  # how dark the page gets, at most
MARGIN = 24  # the least room kept between a sheet and the window's edge
CLOSE_SIZE = 32
CLOSE_INSET = 14
CLOSE_ROOM = 44  # right margin for a title that shares the top line with the x


def container_for(parent: QWidget | None) -> QWidget | None:
    """The widget sheets are drawn in: the main window's central widget, or the window
    itself when it is no main window."""
    if parent is None or not isValid(parent):
        return None
    window = parent.window()
    if isinstance(window, QMainWindow) and window.centralWidget() is not None:
        return window.centralWidget()
    return window


def host_in(container: QWidget | None) -> SheetHost | None:
    if container is None:
        return None
    return container.findChild(SheetHost, "SheetHost", Qt.FindChildOption.FindDirectChildrenOnly)


def current_sheet(parent: QWidget | None) -> Sheet | None:
    """The sheet open in `parent`'s window, if any."""
    host = host_in(container_for(parent))
    return host.sheet if host is not None else None


def refit(parent: QWidget | None) -> None:
    """The window was resized: the dimming and the open sheet follow."""
    host = host_in(container_for(parent))
    if host is not None:
        host.reposition()


def close_all(parent: QWidget | None, animate: bool = False) -> None:
    """Close whatever sheets are open in this window (a profile switch, a new search)."""
    host = host_in(container_for(parent))
    if host is not None:
        host.drop_below()
        if host.sheet is not None:
            host.sheet.skip_animation = not animate
            host.sheet.reject()


class _Fade(QWidget):
    """The panel's own color, painted over its contents with a falling alpha, so the
    contents seem to fade in. One cheap widget; the panel's shape is kept (rounded)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.alpha = 0.0
        self.radius = theme.CARD_RADIUS
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_alpha(self, alpha: float) -> None:
        self.alpha = max(0.0, min(alpha, 1.0))
        if self.alpha <= 0.0:
            self.hide()
            return
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            color = QColor(theme.BG)
            color.setAlphaF(self.alpha)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(1, 1, -1, -1), self.radius, self.radius
            )
        finally:
            painter.end()


class SheetHost(QWidget):
    """The dimmed layer over the page, and the keeper of the one open sheet."""

    def __init__(self, container: QWidget) -> None:
        super().__init__(container)
        self.setObjectName("SheetHost")
        self.sheet: Sheet | None = None
        self.leaving: Sheet | None = None  # one that is fading out
        # Sheets under the open one (opened over them), oldest first, each with where its
        # keyboard focus was, so closing the top one brings it back as it was.
        self.below: list[tuple[Sheet, weakref.ref | None]] = []
        self.alpha = 0.0  # 0 closed, 1 fully open
        self._animation = None
        self._return_focus: weakref.ref | None = None
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    # -- geometry ----------------------------------------------------------------------

    def reposition(self) -> None:
        container = self.parentWidget()
        if container is None:
            return
        self.setGeometry(container.rect())
        if self.sheet is not None:
            self.sheet.set_home(self._home_for(self.sheet))
            self._place(self.sheet)

    def _home_for(self, sheet: Sheet):
        from PySide6.QtCore import QPoint, QRect

        area = self.size()
        size = sheet.preferred_size(area)
        return QRect(
            QPoint((area.width() - size.width()) // 2, (area.height() - size.height()) // 2),
            size,
        )

    def _place(self, sheet: Sheet) -> None:
        home = sheet.home
        lift = round((1.0 - self.alpha) * RISE) if motion.travels() else 0
        sheet.setGeometry(home.x(), home.y() + lift, home.width(), home.height())

    # -- opening and closing -----------------------------------------------------------

    def present(self, sheet: Sheet, over: bool = False) -> None:
        old = self.sheet
        if over and old is not None and old is not sheet and isValid(old):
            self._cover(old, sheet)
            return
        self.drop_below()  # an ordinary open replaces every sheet, not only the top one
        keep = self._return_focus if old is not None else self._focus_now()
        if old is not None and old is not sheet:
            old.skip_animation = True  # replaced: gone at once
            old.reject()
        self._finish_leaving()
        self._return_focus = keep
        self.sheet = sheet
        container = self.parentWidget()
        self.setGeometry(container.rect())
        self.raise_()
        sheet.setParent(self, Qt.WindowType.SubWindow)
        sheet.host = self
        sheet.set_home(self._home_for(sheet))
        self.alpha = 0.0
        self._step(0.0)  # before the first paint: it never flashes at full
        self.show()
        sheet.show()
        sheet.raise_()
        sheet.take_focus()
        self._stop_animation()
        self._animation = motion.tween(
            self.alpha, 1.0, self._step, motion.duration(OPEN_MS), owner=self
        )

    def _cover(self, old: Sheet, sheet: Sheet) -> None:
        """Open `sheet` over `old`: the page stays dimmed, and `old` waits, hidden, until
        `sheet` closes. The new one appears at once (the dimming is already there)."""
        focus = self._focus_now()
        self.below.append((old, focus if focus is not None and old.isAncestorOf(focus()) else None))
        # An opening still under way ends here: it moves whichever sheet is in front, and the
        # dimming stopped partway.
        self._stop_animation()
        self.alpha = 1.0
        old.set_fade(0.0)
        old.hide()
        self.update()
        self.sheet = sheet
        sheet.setParent(self, Qt.WindowType.SubWindow)
        sheet.host = self
        sheet.set_home(self._home_for(sheet))
        self._place(sheet)
        sheet.set_fade(0.0)
        sheet.show()
        sheet.raise_()
        sheet.take_focus()

    def _uncover(self, sheet: Sheet) -> None:
        """`sheet` closed and the one under it comes back, where its focus was."""
        back, focus = self.below.pop()
        sheet.hide()
        sheet.host = None
        sheet.deleteLater()
        if not isValid(back):
            self.dismiss_gone()
            return
        self.sheet = back
        back.set_home(self._home_for(back))
        self._place(back)
        back.show()
        back.raise_()
        target = focus() if focus is not None else None
        if target is not None and isValid(target) and target.isVisible():
            target.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            back.take_focus()

    def dismiss_gone(self) -> None:
        """The sheet that should come back was deleted: close as if nothing were open."""
        self.sheet = None
        while self.below:
            back, _ = self.below.pop()
            if isValid(back):
                self.sheet = back
                back.reject()
                return
        self._finish_leaving()

    def drop_below(self) -> None:
        """Close the sheets waiting under the open one, at once (they never show again)."""
        below, self.below = self.below, []
        for sheet, _ in reversed(below):
            if isValid(sheet):
                sheet.skip_animation = True
                sheet.reject()  # not the open one: dismiss() puts it away

    def dismiss(self, sheet: Sheet) -> None:
        if self.sheet is not sheet:
            if sheet is not self.leaving and sheet.host is self:  # one that was under
                sheet.hide()
                sheet.host = None
                sheet.deleteLater()
            return
        if self.below:
            self._uncover(sheet)
            return
        self._restore_focus(sheet)
        self.sheet = None
        self.leaving = sheet
        self._stop_animation()
        ms = 0 if sheet.skip_animation else motion.duration(CLOSE_MS)
        self._animation = motion.tween(self.alpha, 0.0, self._step, ms, owner=self)
        if self._animation is None:
            self._finish_leaving()
        else:
            self._animation.finished.connect(self._finish_leaving)

    def _stop_animation(self) -> None:
        if self._animation is not None:
            self._animation.stop()
            self._animation = None

    def _finish_leaving(self) -> None:
        sheet, self.leaving = self.leaving, None
        if sheet is not None and isValid(sheet):
            sheet.hide()
            sheet.host = None
            sheet.deleteLater()
        if self.sheet is None:
            self._stop_animation()
            self.alpha = 0.0
            self.hide()

    def _step(self, value: float) -> None:
        self.alpha = value
        sheet = self.sheet or self.leaving
        if sheet is not None and isValid(sheet):
            self._place(sheet)
            sheet.set_fade(1.0 - value)
        self.update()

    # -- focus -------------------------------------------------------------------------

    @staticmethod
    def _focus_now() -> weakref.ref | None:
        widget = QApplication.focusWidget()
        return weakref.ref(widget) if widget is not None else None

    def _restore_focus(self, sheet: Sheet) -> None:
        target = self._return_focus() if self._return_focus is not None else None
        self._return_focus = None
        if (
            target is not None
            and isValid(target)
            and target.isVisible()
            and target.isEnabled()
            and not sheet.isAncestorOf(target)
        ):
            target.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            focus = QApplication.focusWidget()
            if focus is not None and sheet.isAncestorOf(focus):
                focus.clearFocus()

    # -- painting and clicks -----------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.alpha <= 0.0:
            return
        painter = QPainter(self)
        try:
            color = QColor(5, 7, 16)
            color.setAlphaF(DIM_ALPHA * min(self.alpha, 1.0))
            painter.fillRect(self.rect(), color)
        finally:
            painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        sheet = self.sheet
        if sheet is not None and not sheet.geometry().contains(event.position().toPoint()):
            sheet.reject()
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()  # the page behind does not scroll


class Sheet(QFrame):
    """A panel that opens over the page. Subclasses fill its layout (margins of their own;
    a title on the top line keeps `CLOSE_ROOM` on the right for the x)."""

    accepted = Signal()
    rejected = Signal()
    finished = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        # No Qt parent: it becomes a child of the host when it opens (a widget with a
        # parent but not yet in its place would show inside that parent).
        super().__init__()
        self._anchor = weakref.ref(parent) if parent is not None else None
        self.host: SheetHost | None = None
        self.home = None
        self.skip_animation = False
        self._done = False
        self._result = QDialog.DialogCode.Rejected
        self._preferred: QSize | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.close_button = QToolButton(self)
        self.close_button.setObjectName("SheetClose")
        self.close_button.setText("×")
        self.close_button.setAccessibleName("Close")
        self.close_button.setToolTip("Close (Esc)")
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFixedSize(CLOSE_SIZE, CLOSE_SIZE)
        self.close_button.clicked.connect(self.reject)
        self._fade = _Fade(self)
        self._place_close()

    # -- what a subclass sets ----------------------------------------------------------

    def set_preferred(self, size: QSize) -> None:
        """The size it wants when there is room; a height of 0 means "what the text needs"."""
        self._preferred = QSize(size)

    def preferred_size(self, area: QSize) -> QSize:
        base = self._preferred if self._preferred is not None else self.sizeHint()
        width = min(max(base.width(), self.minimumWidth()), area.width() - 2 * MARGIN)
        height = base.height()
        layout = self.layout()
        if height <= 0 and layout is not None:
            height = (
                layout.totalHeightForWidth(width)
                if layout.hasHeightForWidth()
                else (layout.sizeHint().height())
            )
        height = min(max(height, self.minimumHeight()), area.height() - 2 * MARGIN)
        return QSize(max(width, 200), max(height, 120))

    def initial_focus(self) -> QWidget:
        """Where keyboard focus goes when it opens."""
        return self

    # -- the host's calls --------------------------------------------------------------

    def set_home(self, rect) -> None:
        self.home = rect

    def set_fade(self, alpha: float) -> None:
        self._fade.set_alpha(alpha)

    def take_focus(self) -> None:
        self.initial_focus().setFocus(Qt.FocusReason.PopupFocusReason)

    # -- QDialog's calls ---------------------------------------------------------------

    def isModal(self) -> bool:  # noqa: N802 (Qt naming)
        return True

    def result(self) -> QDialog.DialogCode:
        return self._result

    def open(self, over: bool = False) -> None:
        """Slide up over the window it was made for (or show on its own, with none).
        `over`: open on top of the sheet that is open now, which comes back when this one
        closes, instead of replacing it."""
        self._done = False
        self.skip_animation = False
        container = container_for(self._anchor() if self._anchor is not None else None)
        if container is None:
            self.show()
            return
        host = host_in(container) or SheetHost(container)
        host.present(self, over=over)

    def exec(self) -> QDialog.DialogCode:
        """Open, and wait here until it is answered (a nested event loop, as QDialog's)."""
        loop = QEventLoop(self)
        self.finished.connect(loop.quit)
        self.open()
        if not self._done:
            loop.exec()
        return self._result

    def accept(self) -> None:
        self.done(QDialog.DialogCode.Accepted)

    def reject(self) -> None:
        self.done(QDialog.DialogCode.Rejected)

    def done(self, code) -> None:
        if self._done:
            return
        self._done = True
        self._result = (
            QDialog.DialogCode.Accepted if int(code) == 1 else QDialog.DialogCode.Rejected
        )
        if self.host is not None:
            self.host.dismiss(self)
        else:
            self.hide()
        if self._result == QDialog.DialogCode.Accepted:
            self.accepted.emit()
        else:
            self.rejected.emit()
        self.finished.emit(int(self._result))

    def close(self) -> bool:
        if not self._done:
            self.reject()
        return True

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        # A sheet shown on its own and closed with its window's x.
        if not self._done:
            self.done(QDialog.DialogCode.Rejected)
        event.accept()

    # -- keys and clicks ---------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focus = QApplication.focusWidget()
            button = focus if isinstance(focus, QPushButton) else self.default_button()
            if button is not None and button.isEnabled() and button.isVisible():
                button.click()
                event.accept()
            else:
                super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def default_button(self) -> QPushButton | None:
        """What Enter presses from a field: the primary or danger button, if there is one."""
        for button in self.findChildren(QPushButton):
            if button.property("role") in ("primary", "danger") and button.isVisible():
                return button
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.accept()  # a click inside the panel never reaches the dimmed page

    # -- looks -------------------------------------------------------------------------

    def _place_close(self) -> None:
        self.close_button.move(self.width() - CLOSE_SIZE - CLOSE_INSET, CLOSE_INSET)
        self.close_button.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._place_close()
        if self._fade.isVisible():
            self._fade.setGeometry(self.rect())
        if self._fade.isVisible():
            self._fade.raise_()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self._place_close()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            if self.isWindow():
                painter.fillRect(self.rect(), QColor(theme.BG))
                return
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(theme.BG))
            painter.setPen(QColor(theme.LINE))
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                theme.CARD_RADIUS,
                theme.CARD_RADIUS,
            )
        finally:
            painter.end()


# -- ready-made sheets -----------------------------------------------------------------


class ConfirmSheet(Sheet):
    """A question with two answers (or one, for a notice)."""

    def __init__(
        self,
        title: str,
        text: str,
        yes: str = "Yes",
        no: str | None = "Cancel",
        danger: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.set_preferred(QSize(480, 0))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.DIALOG_MARGINS)
        layout.setSpacing(14)
        self.heading = heading(title, theme.DIALOG_TITLE_PX)
        self.heading.setWordWrap(True)
        self.heading.setContentsMargins(0, 0, CLOSE_ROOM - 10, 0)
        layout.addWidget(self.heading)
        self.text = label(text, wrap=True)
        layout.addWidget(self.text)
        layout.addSpacing(6)
        row = QHBoxLayout()
        row.addStretch(1)
        self.no_button: QPushButton | None = None
        if no:
            self.no_button = QPushButton(no)
            self.no_button.clicked.connect(self.reject)
            row.addWidget(self.no_button)
        self.yes_button = QPushButton(yes)
        self.yes_button.setProperty("role", "danger" if danger else "primary")
        self.yes_button.clicked.connect(self.accept)
        row.addWidget(self.yes_button)
        layout.addLayout(row)

    def initial_focus(self) -> QWidget:
        return self.no_button or self.yes_button


class TextSheet(Sheet):
    """A question answered with one line of text (the id a restored profile gets)."""

    def __init__(
        self,
        title: str,
        prompt: str,
        text: str = "",
        yes: str = "OK",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.set_preferred(QSize(480, 0))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.DIALOG_MARGINS)
        layout.setSpacing(12)
        self.heading = heading(title, theme.DIALOG_TITLE_PX)
        self.heading.setWordWrap(True)
        self.heading.setContentsMargins(0, 0, CLOSE_ROOM - 10, 0)
        layout.addWidget(self.heading)
        self.prompt = label(prompt, wrap=True)
        layout.addWidget(self.prompt)
        self.field = QLineEdit(text)
        layout.addWidget(self.field)
        row = QHBoxLayout()
        row.addStretch(1)
        self.no_button = QPushButton("Cancel")
        self.no_button.clicked.connect(self.reject)
        row.addWidget(self.no_button)
        self.yes_button = QPushButton(yes)
        self.yes_button.setProperty("role", "primary")
        self.yes_button.clicked.connect(self.accept)
        row.addWidget(self.yes_button)
        layout.addLayout(row)
        self.field.returnPressed.connect(self.accept)

    def initial_focus(self) -> QWidget:
        return self.field

    def value(self) -> str:
        return self.field.text()


def ask_text(
    parent: QWidget | None, title: str, prompt: str, text: str = "", yes: str = "OK"
) -> str | None:
    """Ask for a line of text in a sheet and wait: the text, or None when it was cancelled."""
    sheet = TextSheet(title, prompt, text, yes, parent)
    if sheet.exec() != QDialog.DialogCode.Accepted:
        return None
    return sheet.value()


def confirm(
    parent: QWidget | None,
    title: str,
    text: str,
    yes: str = "Yes",
    no: str = "Cancel",
    danger: bool = False,
) -> bool:
    """Ask in a sheet and wait for the answer."""
    sheet = ConfirmSheet(title, text, yes, no, danger, parent)
    return sheet.exec() == QDialog.DialogCode.Accepted


def notify(parent: QWidget | None, title: str, text: str) -> ConfirmSheet:
    """Tell the person something in a sheet; it does not wait."""
    sheet = ConfirmSheet(title, text, yes="OK", no=None, parent=parent)
    sheet.open()
    return sheet
