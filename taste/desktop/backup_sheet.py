"""The question the weekly backup asks once: where should backups go?

A sheet over the window (never a native message box). "Use this folder" keeps the default,
"Choose a folder..." opens the system's folder picker. Closing it any other way (Esc, the x,
a click on the dimmed page) keeps the default too, so the question is asked once. The main
window records the answer (taste.auto_backup.set_folder); this only collects it.

A chosen folder is checked (made if need be, and written to) on a worker thread: a drive that
is slow or gone can take seconds to answer, and the window must not wait for it.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from taste import auto_backup
from taste.desktop import sheets, theme
from taste.desktop.context import AppContext
from taste.desktop.sheets import CLOSE_ROOM, Sheet
from taste.desktop.widgets import ElidedLabel, heading, label, plain_tip
from taste.desktop.workers import CallWorker

TITLE = "Where should backups go?"
WHEN = {"daily": "Once a day", "weekly": "Once a week", "monthly": "Once a month"}
NUMBER_WORDS = {2: "two", 4: "four", 8: "eight", 12: "twelve"}


def question_text(every: str = "weekly", keep: int = 4) -> str:
    """The sentence under the title, for the open profile's schedule (a week, four kept,
    unless its settings say otherwise)."""
    return (
        f"{WHEN.get(every, WHEN['weekly'])} Taste Engine saves a copy of each profile's "
        "history, recaps and picture, never your keys. "
        f"The last {NUMBER_WORDS.get(keep, keep)} are kept."
    )


def check_off_the_ui_thread(path: str | Path) -> tuple[Path | None, str]:
    """On the worker's thread: the folder, checked, or None and why it can't be used."""
    try:
        return auto_backup.check_folder(path), ""
    except auto_backup.FolderError as exc:
        return None, str(exc)


class BackupFolderSheet(Sheet):
    """`picked` is the folder chosen with the picker (checked and ready to use), or None
    when the default folder was kept."""

    def __init__(
        self,
        default_folder: Path,
        parent: QWidget | None = None,
        every: str = "weekly",
        keep: int = 4,
        ctx: AppContext | None = None,
    ) -> None:
        super().__init__(parent)
        self.default_folder = default_folder
        self.ctx = ctx  # tracks the check, so closing the app waits for it
        self.picked: Path | None = None
        self.checking = False  # a chosen folder is being tried
        self.check_worker: CallWorker | None = None
        self.set_preferred(QSize(520, 0))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.DIALOG_MARGINS)
        layout.setSpacing(12)
        self.heading = heading(TITLE, theme.DIALOG_TITLE_PX)
        self.heading.setWordWrap(True)
        self.heading.setContentsMargins(0, 0, CLOSE_ROOM - 10, 0)
        layout.addWidget(self.heading)
        self.text = label(question_text(every, keep), wrap=True)
        layout.addWidget(self.text)
        self.path = ElidedLabel(str(default_folder), role="muted")
        self.path.setToolTip(plain_tip(str(default_folder)))
        layout.addWidget(self.path)
        self.error = label("", role="error", wrap=True)
        self.error.hide()
        layout.addWidget(self.error)
        self.progress = label("Checking the folder…", role="caption")
        self.progress.hide()
        layout.addWidget(self.progress)
        layout.addSpacing(6)
        row = QHBoxLayout()
        row.addStretch(1)
        self.choose_button = QPushButton("Choose a folder…")
        self.choose_button.clicked.connect(self.choose)
        row.addWidget(self.choose_button)
        self.use_button = QPushButton("Use this folder")
        self.use_button.setProperty("role", "primary")
        self.use_button.clicked.connect(self.use_default)
        row.addWidget(self.use_button)
        layout.addLayout(row)

    def initial_focus(self) -> QWidget:
        return self.use_button

    def use_default(self) -> None:
        if self.checking:  # a chosen folder is being tried: its answer comes first
            return
        self.picked = None
        self.accept()

    def choose(self, path: str | Path | None = None) -> bool:
        """Pick a folder (the system's picker, or `path` given directly) and start checking
        it. When it can be used the sheet answers with it, a moment later; a folder that
        can't says why and the sheet stays open. Returns whether a check started."""
        if self.checking:
            return False
        if path is None or isinstance(path, bool):  # clicked(bool)
            path = QFileDialog.getExistingDirectory(
                self, "Choose a backup folder", str(self.default_folder.parent)
            )
        if not path:
            return False
        if self.ctx is None or self.ctx.closing:
            return False  # closing: nothing is started
        self._show_checking(True)
        worker = CallWorker(partial(check_off_the_ui_thread, path))
        worker.done.connect(self._checked)  # a bound method: Qt drops it with the sheet
        self.check_worker = worker
        self.ctx.track(worker)
        worker.start()
        return True

    def _show_checking(self, checking: bool) -> None:
        self.checking = checking
        self.choose_button.setEnabled(not checking)
        self.use_button.setEnabled(not checking)
        if checking:
            self.error.hide()
        self.progress.setVisible(checking)
        sheets.refit(self)  # room for the line that came or went

    def _checked(self, result: tuple[Path | None, str] | None, error: str) -> None:
        self._show_checking(False)
        if self._done:  # closed while it was being checked: that was the answer
            return
        folder, problem = result if result is not None else (None, "")
        if folder is None:
            self.error.setText(problem or "Couldn't check that folder. Try another.")
            self.error.show()
            sheets.refit(self)
            return
        self.picked = folder
        self.accept()
