"""The main window: the sidebar (profile switcher on top, then the pages) and the pages.
No top bar and no status bar since 2.4; short messages show as a toast."""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from taste import (
    auto_backup,
    db,
    local_time,
    profiles,
    recap,
    recommend,
    search,
    settings,
    source_status,
)
from taste.activity import Period
from taste.desktop import motion, sheets, theme, ui_state
from taste.desktop.backup_sheet import BackupFolderSheet
from taste.desktop.context import AppContext
from taste.desktop.dashboard import DashboardPage
from taste.desktop.dialogs import ModelChoiceDialog, NewProfileDialog
from taste.desktop.for_you import ForYouPage
from taste.desktop.item_dialog import open_item
from taste.desktop.nav import NavList, nav_button
from taste.desktop.profile_switcher import ProfileSwitcher, reencode_picture, save_picture
from taste.desktop.recap_page import RecapPage
from taste.desktop.reports_page import ReportsPage
from taste.desktop.search_box import SearchBox
from taste.desktop.search_page import SearchPage
from taste.desktop.settings_page import SettingsPage
from taste.desktop.widgets import heading, label
from taste.desktop.workers import AutoBackupWorker, CallWorker, ModelCheckWorker, RecapWorker
from taste.profiles import ProfileError
from taste.recommend import comparison
from taste.settings import SettingError

# The everyday pages, then the Reports section, then Settings at the bottom.
PAGES = ("Dashboard", "For You", "Rev", "Anime", "Music", "Books", "Films and TV", "Settings")
PAGE_ICONS = {
    "Dashboard": "dashboard",
    "For You": "for-you",
    "Anime": "report-anime",
    "Music": "report-music",
    "Books": "report-books",
    "Films and TV": "report-films",
    "Rev": "recap",
    "Settings": "settings",
}
# The sidebar rows under the Reports heading, and the report page each one shows.
REPORT_ROWS = {"Anime": "anime", "Music": "music", "Books": "books", "Films and TV": "screen"}
STATUS_MS = 8000  # how long a toast message stays
TOAST_WIDTH = 520
LAUNCH_SYNC_DELAY_MS = 1500
# Music's first view is built in the background this long after the window first paints.
MUSIC_PRELOAD_MS = 250
# The weekly backup is looked at this long after the first paint (a few seconds, so the
# window and the launch sync get going first); busy then, it looks again after the retry.
AUTO_BACKUP_DELAY_MS = 5000
AUTO_BACKUP_RETRY_MS = 60_000
# The rating-model question waits while a sheet is open (someone is reading it), then looks again.
SHEET_RETRY_MS = 10_000
# The search index is read this long after a profile loads (it is only needed once someone
# searches, and the first search before then starts it at once).
SEARCH_INDEX_DELAY_MS = 2000
# Pressing Enter (or picking a result) closes the drop-down first; what it opens, a page or a
# sheet, follows this long after, and a sidebar that was opened for the search folds back
# only once that has finished opening (at Motion Off all of it happens at once).
SEARCH_STEP_MS = 90
HOUR_MS = 3_600_000  # tests shrink it, so "every 3 hours" is a few milliseconds
NAV_WIDTH = 220
NAV_COLLAPSED_WIDTH = 60  # icons only


def _announce(conn) -> list[Period]:
    """Mark every recap made since the last look as announced; returns them (a write for
    ctx.writes)."""
    waiting = recap.unannounced(conn)
    # One transaction: when the database stays busy part way, none are marked, so the banner
    # for each is still to come (marked one by one, the first ones were lost without a word).
    if waiting:  # nothing to write: never take the write lock for nothing
        with db.transaction(conn):
            for period in waiting:
                recap.mark_announced(conn, period)
    return waiting


def _start_making_past(conn, now) -> list[Period]:
    """Past recaps were asked for: note it, so a close midway goes on next launch, and
    return the periods to make (a write for ctx.writes)."""
    recap.set_past_state(conn, "making")
    return recap.past_periods(conn, now)


def _save_backup_folder(folder: Path) -> bool:
    """On a worker's thread: record the folder the person picked (taste.auto_backup.set_folder
    tries it again: a drive can answer slowly). False when it can no longer be used, and the
    default folder is kept instead."""
    try:
        auto_backup.set_folder(folder)
    except auto_backup.FolderError:
        auto_backup.keep_default()  # the folder went away between picking and now
        return False
    return True


def _read_search_index(path: Path):
    """On a worker's thread, with its own connection: the library as a search index, and
    whether adult anime may be listed from it."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        return search.build(conn), bool(settings.get(conn, "include_nsfw"))
    finally:
        conn.close()


class _Body(QWidget):
    """The sidebar and the pages side by side, placed by hand. In a layout, every frame of
    the sidebar sliding made each page lay itself out again (For You re-columned its grid,
    charts and cover walls redrew): the slide was jumpy. Here the pages take the width they
    will have at the end of the slide at once and only move along with the sidebar's edge,
    so they lay out once, and when the slide is over there is nothing left to change."""

    def __init__(self) -> None:
        super().__init__()
        self.nav: QWidget | None = None
        self.stack: QWidget | None = None
        self.final = NAV_WIDTH  # the sidebar's width when it stops moving

    def attach(self, nav: QWidget, stack: QWidget) -> None:
        self.nav, self.stack = nav, stack
        nav.setParent(self)
        stack.setParent(self)
        self.relayout()

    def relayout(self) -> None:
        if self.nav is None or self.stack is None:
            return
        width, height = self.width(), self.height()
        edge = self.nav.maximumWidth() if self.nav.maximumWidth() < 100_000 else self.final
        self.nav.setGeometry(0, 0, edge, height)
        # The pages have the width they end with (and, while the sidebar is wider than it
        # will be, stick out past the window's edge, clipped by it).
        self.stack.setGeometry(edge, 0, max(width - self.final, 0), height)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self.relayout()


class MainWindow(QMainWindow):
    CLOSE_POLL_MS = 50  # how often a hidden, closing window checks that its threads ended

    search_index_built = Signal()  # the newest index is in (older ones are dropped)

    def __init__(self, ctx: AppContext | None = None) -> None:
        super().__init__()
        self.ctx = ctx or AppContext()
        # A page refresh that finds the profile's file gone hands it here (profile_guard).
        self.ctx.on_profile_gone = self._profile_gone_later
        self.ctx.on_more_like = self._more_like
        self._gone_pending: set[str | None] = set()
        self._closing = False  # the close was confirmed; it finishes once threads end
        self.close_timer = QTimer(self)
        self.close_timer.setInterval(self.CLOSE_POLL_MS)
        self.close_timer.timeout.connect(self._finish_close)
        # The single-instance listener (taste.desktop.main sets it), closed at the start of
        # a confirmed close: a launch while the hidden window waits for a thread then
        # opens a fresh app instead of asking this one, which won't come back, to show.
        self.instance_server = None
        self._first_paint = False
        self._launch_sync_decided = False
        self._starting_launch_sync = False
        self._model_generation = 0
        self.model_worker: ModelCheckWorker | None = None
        self.model_dialog: ModelChoiceDialog | None = None
        self._model_offer: tuple[ModelCheckWorker, dict] | None = None
        self._model_seen: set[tuple[Path, tuple[int, int] | None, int]] = set()
        self._pending_model_choice: str | None = None
        self._recompute_pending = False  # settings changed while a refresh or sync ran
        self.setWindowTitle("Taste Engine")
        self.setWindowIcon(theme.app_icon())
        self.resize(1180, 820)
        self.setMinimumSize(900, 620)

        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(root)

        # Sidebar (collapses to an icon rail) and pages
        self.body = _Body()
        self.nav = QFrame()
        self.nav.setObjectName("NavPanel")
        nav_layout = QVBoxLayout(self.nav)
        nav_layout.setContentsMargins(10, 14, 10, 10)
        nav_layout.setSpacing(8)
        # The profile, switched or added from its menu (2.4: no top bar).
        self.profile_picker = ProfileSwitcher()
        self.profile_picker.currentIndexChanged.connect(self._on_profile_changed)
        self.profile_picker.new_requested.connect(self._new_profile_from_menu)
        self.profile_picker.picture_requested.connect(self._picture_from_menu)
        self.profile_picker.picture_removed.connect(self.remove_picture)
        nav_layout.addWidget(self.profile_picker)
        # Search, under the profile: a field, or an icon in the collapsed rail. Its list
        # drops over the page, as a child of `root` (never a window of its own).
        self.search_box = SearchBox(self.ctx, root)
        self.search_box.picked.connect(self._search_picked)
        self.search_box.search_requested.connect(self._search_requested)
        self.search_box.rail_clicked.connect(self.focus_search)
        self.search_box.left.connect(self._search_left)
        self.search_box.field.entered.connect(self._ensure_search_index)
        self._search_opened_nav = False  # the sidebar was opened for a search, to close again
        self._search_seq = 0  # the newest index build; older ones are dropped
        self._search_sequencing = False  # Enter or a pick is opening something, step by step
        self.search_worker: CallWorker | None = None
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_INDEX_DELAY_MS)
        self.search_timer.timeout.connect(self.rebuild_search)
        nav_layout.addWidget(self.search_box)
        rule = QFrame()
        rule.setProperty("role", "nav-line")
        rule.setFixedHeight(1)
        nav_layout.addWidget(rule)
        # The toggle is a page row without a page, so its icon lines up with theirs.
        self.nav_toggle = nav_button("sidebar")
        # Ctrl+B does this from anywhere; out of the Tab order, focus never lands (and
        # rings) here when the page list was disabled without a profile (2.4).
        self.nav_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav_toggle.clicked.connect(lambda: self.toggle_nav())
        nav_layout.addWidget(self.nav_toggle)
        self.sidebar = NavList(
            [(page, PAGE_ICONS[page]) for page in PAGES],
            bottom=PAGES.index("Settings"),
            groups={PAGES.index("Anime"): ("Reports", len(REPORT_ROWS))},
        )
        self.sidebar.currentRowChanged.connect(self._on_page_changed)
        self.sidebar.group.idClicked.connect(self._nav_clicked)  # the current row, again
        nav_layout.addWidget(self.sidebar, 1)
        self.search_box.nowhere_to_go.connect(self.sidebar.focus_current)
        QShortcut(QKeySequence("Ctrl+B"), self, self.toggle_nav)
        QShortcut(QKeySequence("Ctrl+K"), self, self.focus_search)
        QShortcut(QKeySequence("Alt+Left"), self, self.go_back)

        self.stack = QStackedWidget()
        self.dashboard = DashboardPage(self.ctx)
        self.for_you = ForYouPage(self.ctx)
        self.reports = ReportsPage(self.ctx)
        self.recap = RecapPage(self.ctx)
        self.settings = SettingsPage(self.ctx)
        # The results page: reached by Enter in the search field, not from the sidebar.
        self.search_page = SearchPage(self.ctx, self._search_source)
        self.search_page.picked.connect(self.open_search_hit)
        self.search_page.back_requested.connect(self.leave_search)
        self.empty = self._empty_state()
        self.auto_recap: RecapWorker | None = None
        self.banner_period: Period | None = None
        self.past_worker: RecapWorker | None = None  # past recaps, made in one go (2.3)
        self.picture_worker: CallWorker | None = None  # a new profile picture being made
        self.picture_profile = ""
        self._past_waiting: list[Period] | None = None  # until the automatic check ends
        for page in (
            self.dashboard,
            self.for_you,
            self.reports,
            self.recap,
            self.settings,
            self.search_page,
            self.empty,
        ):
            self.stack.addWidget(page)
        self.body.attach(self.nav, self.stack)
        outer.addWidget(self.body, 1)

        self.dashboard.sync_finished.connect(self._after_sync)
        self.dashboard.banner.opened.connect(self._open_banner_recap)
        self.dashboard.past.accepted.connect(self._make_past_recaps)
        self.dashboard.past.declined.connect(self._decline_past_recaps)
        self.dashboard.past.opened.connect(self._open_rev)
        self.dashboard.recs_updated.connect(self.for_you.refresh_later)
        self.dashboard.status_changed.connect(self.sidebar.set_status)
        self.dashboard.open_page.connect(self.show_page)
        self.settings.settings_saved.connect(self._after_settings_saved)
        self.settings.hidden_picks.undone.connect(self._after_undo)
        self.for_you.hidden_changed.connect(self.settings.hidden_picks.refresh)
        self.settings.profile_deleted.connect(self._after_profile_deleted)
        self.settings.profile_restored.connect(self._after_profile_restored)
        self.settings.message.connect(self.say)
        self.settings.transfer_busy.connect(self._update_busy)
        sources = self.settings.sources
        sources.hardcover_connected.connect(lambda: self.dashboard.start_sync("hardcover"))
        sources.sync_requested.connect(self.dashboard.start_sync)
        sources.changed.connect(self.dashboard.refresh_status)  # the sync menu and status
        # A sync and a recommendations refresh never run at the same time: both write
        # the run log, and a new run marks any other running one as interrupted.
        self.settings.is_busy = self.is_busy
        self.dashboard.is_blocked = self._blocks_sync
        self.for_you.is_blocked = self._blocks_recs
        for signal in (
            self.dashboard.sync_started,
            self.dashboard.sync_finished,
            self.for_you.refresh_started,
            self.for_you.refresh_finished,
        ):
            signal.connect(self._update_busy)
        self.for_you.refresh_finished.connect(lambda *_: self.reports.refresh_checks())
        self.for_you.settings_saved.connect(self._after_settings_saved)
        self.settings.open_tuning.connect(self._open_tuning)

        # Short messages ("Created me. ...") float over the bottom of the page for a few
        # seconds. In its parent before it's ever shown, so it never opens as a window.
        self.toast = label("", role="toast", wrap=True)
        self.toast.setParent(root)
        self.toast.setMaximumWidth(TOAST_WIDTH)
        self.toast.hide()
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast.hide)
        # A click's write that failed (the database stayed busy, the profile went) says so.
        self.ctx.writes.failed.connect(self.say)
        # Started by the first paint, so the window is up before anything else reads.
        self.music_preload_timer = QTimer(self)
        self.music_preload_timer.setSingleShot(True)
        self.music_preload_timer.setInterval(MUSIC_PRELOAD_MS)
        self.music_preload_timer.timeout.connect(self._preload_music)
        # The weekly backup: looked at once after the first paint and after each sync.
        self.backup_worker: AutoBackupWorker | None = None
        self._asking_backup_folder: BackupFolderSheet | None = None  # "Where should backups go?"
        self._saving_backup_folder = False  # the answer is being recorded (off the UI thread)
        self.backup_timer = QTimer(self)
        self.backup_timer.setSingleShot(True)
        self.backup_timer.setInterval(AUTO_BACKUP_DELAY_MS)
        self.backup_timer.timeout.connect(self.check_backup)
        # "Sync while the app is open": a tick starts Sync everything when nothing else runs.
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self._scheduled_sync)
        self.settings.backup_now.connect(self.back_up_now)
        self.nav_collapsed = False
        self.set_nav_collapsed(bool(ui_state.load().get("nav_collapsed")), remember=False)
        self.reload_profiles()
        # "Sync when the app opens": a moment after the window is up, so it paints first.
        QTimer.singleShot(LAUNCH_SYNC_DELAY_MS, self.sync_on_launch)
        # Start keyboard focus on the page list, not on whichever button comes first
        # (a focus ring on "New profile" at launch looks like a pending action).
        self.sidebar.focus_current()

    def _empty_state(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading("Welcome to Taste Engine", 30), 0, Qt.AlignmentFlag.AlignHCenter)
        text = label(
            "Create a profile to get started. Each profile keeps its own API keys, "
            "settings, and data on this computer.",
            role="muted",
            wrap=True,
        )
        # A wrapped label placed with an alignment gets its size hint, whose height is for
        # some other width: the last lines were cut off. Fix the width, then the height.
        text.setFixedWidth(460)
        text.ensurePolished()  # the muted role's font, before measuring with it
        text.setMinimumHeight(text.heightForWidth(460))
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(text, 0, Qt.AlignmentFlag.AlignHCenter)
        button = QPushButton("Create a profile")
        button.setProperty("role", "primary")
        button.clicked.connect(lambda: self.new_profile())
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        return page

    # -- sidebar ------------------------------------------------------------

    def toggle_nav(self) -> None:
        self.set_nav_collapsed(not self.nav_collapsed)

    def set_nav_collapsed(self, collapsed: bool, remember: bool = True) -> None:
        """Icons only (with tooltips) or icons and labels. Ctrl+B toggles it."""
        self.nav_collapsed = collapsed
        if remember:
            self._search_opened_nav = False  # a choice made by hand beats the search's
        width = NAV_COLLAPSED_WIDTH if collapsed else NAV_WIDTH
        self.body.final = width  # the pages take their end width at once (see _Body)
        motion.resize_width(self.nav, width, after=self.body.relayout)
        self.sidebar.set_collapsed(collapsed)
        self.search_box.set_collapsed(collapsed)
        self.profile_picker.set_collapsed(collapsed)
        self.nav_toggle.setToolTip(
            "Show page names (Ctrl+B)" if collapsed else "Collapse the sidebar (Ctrl+B)"
        )
        if remember:
            ui_state.save(nav_collapsed=collapsed)

    # -- profiles -----------------------------------------------------------

    def current_profile(self) -> str | None:
        return self.profile_picker.currentData()

    def reload_profiles(self, select: str | None = None) -> None:
        found = profiles.list_profiles()
        select = select or self.current_profile()
        self.profile_picker.blockSignals(True)
        self.profile_picker.clear()
        for p in found:
            self.profile_picker.addItem(p.display_name, p.profile_id)
        index = self.profile_picker.findData(select)
        self.profile_picker.setCurrentIndex(max(index, 0))
        self.profile_picker.blockSignals(False)
        self._on_profile_changed()

    def _on_profile_changed(self, _index: int = 0) -> None:
        self._recompute_pending = False  # it was for the profile left behind
        self._cancel_model_check()
        pid = self.current_profile()
        has_profile = pid is not None
        self.sidebar.setEnabled(has_profile)
        self.search_box.setEnabled(has_profile)
        self.search_box.field.clear()
        self.search_box.clear_index()  # the last profile's library never answers for this one
        sheets.close_all(self)  # a list or a card from the profile left behind
        self.search_page.reset()
        self._search_seq += 1
        self.profile_picker.setEnabled(has_profile and not self.is_busy())
        if not has_profile:
            self.sync_timer.stop()
            self.search_timer.stop()
            self.stack.setCurrentWidget(self.empty)
            return
        try:
            self._apply_preferences(pid)
        except ProfileError:
            self.sync_timer.stop()
            self._profile_gone(pid)
            return
        self._apply_sync_schedule(restart=True)  # each profile has its own schedule
        if self.past_worker is not None and self.past_worker.isRunning():
            self.past_worker.cancel()  # another profile's: it goes on when that one's back
        self._past_waiting = None
        try:
            for page in (self.dashboard, self.for_you, self.reports, self.recap, self.settings):
                page.set_profile(pid)
        except ProfileError:  # deleted (by the CLI, say) while the pages were loading it
            self.sync_timer.stop()
            self._profile_gone(pid)
            return
        self.search_timer.start()  # the index, a moment after the page is up
        self.make_recaps()
        self.offer_past_recaps()
        if self.sidebar.currentRow() < 0:
            self.sidebar.setCurrentRow(0)
        else:
            self._on_page_changed(self.sidebar.currentRow())
        if self.focusWidget() is self.profile_picker and not self.profile_picker.by_keyboard:
            # Without a profile the page list was disabled, so focus fell to the switcher
            # and would sit ringed there; the page list takes it back.
            self.sidebar.focus_current()
        QTimer.singleShot(0, self._maybe_check_rating_model)
        if self._first_paint:
            # The launch check (a timer after the first paint) covers the profile the app
            # opens on; a switch afterwards looks at the profile it lands on, with the same
            # guards (the setting, a week, never while closing or busy).
            self.check_backup()

    def _on_page_changed(self, row: int) -> None:
        if self.current_profile() is None or row < 0:
            return
        name = PAGES[row]
        target = self.page_for(name)
        self.search_box.close_results()
        try:
            if name in REPORT_ROWS:  # show_section catches up, drawing only that section
                self.reports.show_section(REPORT_ROWS[name])
            if self.stack.currentWidget() is not target:
                # The page shows what it drew last, at once (no veil, never an empty page);
                # one that is stale updates itself from here, off the UI thread where it can.
                self.stack.setCurrentWidget(target)
            if name not in REPORT_ROWS and hasattr(target, "refresh_if_stale"):
                target.refresh_if_stale()  # a sync ran while it was off screen
        except ProfileError:
            self._profile_gone(self.current_profile())

    def _profile_gone_later(self, profile_id: str | None) -> None:
        """From a page refresh: handled after the refresh has returned, so reading the
        profiles again never switches pages in the middle of drawing one. Several pages
        finding it gone at once make one message."""
        if profile_id in self._gone_pending:
            return
        self._gone_pending.add(profile_id)
        QTimer.singleShot(0, self, partial(self._finish_profile_gone, profile_id))

    def _finish_profile_gone(self, profile_id: str | None) -> None:
        self._gone_pending.discard(profile_id)
        self._profile_gone(profile_id)

    def _connect_or_gone(self, profile_id: str) -> sqlite3.Connection | None:
        """A connection for a timer or a worker's answer, or None when the profile's file
        went meanwhile (the CLI deleted it, say): the list is then read again, once the
        caller has returned, instead of a ProfileError reaching nobody on the event loop."""
        try:
            return self.ctx.connect(profile_id)
        except ProfileError:
            self._profile_gone_later(profile_id)
            return None

    def _profile_gone(self, profile_id: str | None) -> None:
        """The profile's file went while the app was open (the CLI deleted it, say):
        ctx.connect refused to make an empty one, so the list is read again."""
        self.say(f"The profile {profile_id} is gone from the data folder.")
        if profile_id is not None and not profiles.exists(profile_id):
            self.reload_profiles()

    def page_for(self, name: str) -> QWidget:
        """The page widget a sidebar row shows."""
        if name in REPORT_ROWS:
            return self.reports
        return {
            "Dashboard": self.dashboard,
            "For You": self.for_you,
            "Rev": self.recap,
            "Settings": self.settings,
        }[name]

    def _after_sync(self, _results: dict) -> None:
        """Pages off screen redraw when they're next shown, not now (step 5)."""
        if self._closing:
            return
        for page in (self.reports, self.for_you, self.recap):
            page.refresh_later()
        self.make_recaps()
        self.offer_past_recaps()
        self.settings.refresh_status()
        self.check_backup()
        self.rebuild_search()  # the new shows, books, and plays are searchable

    # -- search -------------------------------------------------------------

    def focus_search(self) -> None:
        """Ctrl+K and the icon in the rail: the cursor in the search field. A collapsed
        sidebar opens for it, and goes back when the search is over."""
        if self.current_profile() is None or not self.search_box.isEnabled():
            return
        sheets.close_all(self)
        if self.nav_collapsed:
            self._search_opened_nav = True
            self.set_nav_collapsed(False, remember=False)  # not the saved preference
        self.search_box.focus_field()

    def _search_left(self) -> None:
        """Focus left the field, a result was picked, or Esc: close what was opened for it."""
        if self._search_sequencing:
            return  # _finish_search folds it, once the page or sheet has opened
        if self._search_opened_nav:
            self._search_opened_nav = False  # first: collapsing hides the field, which leaves it
            self.set_nav_collapsed(True, remember=False)

    def _ensure_search_index(self) -> None:
        """The field was entered before the delayed read: start it now."""
        busy = self.search_worker is not None and self.search_worker.isRunning()
        if not self.search_box.ready and not busy:
            self.rebuild_search()

    def rebuild_search(self, drop: bool = False) -> None:
        """Read the library into a new search index on a worker thread. The old index keeps
        answering until it arrives, unless `drop` (a setting that decides what may show
        changed): then nothing is listed until the new one is in."""
        self.search_timer.stop()
        pid = self.current_profile()
        self._search_seq += 1
        if drop or pid is None:
            self.search_box.clear_index()
            self.search_page.refresh()
        if pid is None or self._closing or not self.ctx.may_start_job(pid):
            return
        worker = CallWorker(partial(_read_search_index, profiles.db_path(pid)))
        worker.seq = self._search_seq
        worker.profile_id = pid  # deleting the profile waits for it (it holds the file)
        worker.done.connect(self._search_built)  # a bound method: Qt drops it with the window
        self.search_worker = worker
        self.ctx.track(worker)
        worker.start()

    def _search_built(self, built, error: str) -> None:
        if getattr(self.sender(), "seq", None) != self._search_seq or error or built is None:
            return
        index, include_nsfw = built
        self.search_box.set_index(index, include_nsfw)
        self.search_page.refresh()  # the results page answers again from the new index
        self.search_index_built.emit()

    def _search_source(self) -> tuple:
        return self.search_box.index, self.search_box.include_nsfw

    def open_search_hit(self, hit) -> None:
        open_item(self.ctx, self, self.current_profile(), hit)

    def _search_picked(self, hit) -> None:
        """A result chosen in the drop-down (already closed): its sheet opens after it."""
        self._after_dropdown(partial(self.open_search_hit, hit))

    def _search_requested(self, query: str) -> None:
        """Enter in the field: the results page opens after the drop-down is gone."""
        self._after_dropdown(partial(self.show_search, query))

    def _after_dropdown(self, opens) -> None:
        """One thing after another: the drop-down closed, then `opens` (a sheet or a page),
        then a sidebar that was opened only for the search folds back."""
        wait = motion.duration(SEARCH_STEP_MS)
        if not wait:
            opens()
            self._search_left()
            return
        self._search_sequencing = True  # the field losing focus must not fold the sidebar yet
        QTimer.singleShot(wait, self, partial(self._run_after_dropdown, opens))

    def _run_after_dropdown(self, opens) -> None:
        if self._closing:
            return
        opens()
        QTimer.singleShot(motion.duration(sheets.OPEN_MS), self, self._finish_search)

    def _finish_search(self) -> None:
        self._search_sequencing = False
        self._search_left()

    def show_search(self, query: str) -> None:
        """The Search results page, with this query. Back returns to the page it came from."""
        if self.current_profile() is None:
            return
        sheets.close_all(self)
        if self.stack.currentWidget() is not self.search_page:
            self.stack.setCurrentWidget(self.search_page)
        self.search_page.set_query(query)

    def leave_search(self) -> bool:
        """Back from the results page to the page it was started from (the sidebar still
        has that page selected). Returns whether there was a results page to leave."""
        if self.stack.currentWidget() is not self.search_page:
            return False
        sheets.close_all(self)
        self._on_page_changed(self.sidebar.currentRow())
        self.sidebar.focus_current()
        return True

    def go_back(self) -> None:
        """Alt+Left and the mouse's back button: close an open sheet, else leave the
        results page."""
        sheet = sheets.current_sheet(self)
        if sheet is not None:
            sheet.reject()
        else:
            self.leave_search()

    def _nav_clicked(self, row: int) -> None:
        """The page already selected was clicked while the results page is up."""
        if row == self.sidebar.currentRow():
            self.leave_search()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.BackButton:
            self.go_back()
            event.accept()
            return
        self.search_box.close_results()  # a click on the page, away from the list
        super().mousePressEvent(event)

    # -- weekly backup and scheduled sync -----------------------------------

    def check_backup(self) -> AutoBackupWorker | None:
        """Back up the open profile when its last automatic backup is a week old or more
        (or there is none) and the setting is on. Never while closing; busy, it looks
        again later. Returns the worker, or None when nothing started."""
        pid = self.current_profile()
        if pid is None or self._closing or not self.ctx.may_start_job(pid):
            return None
        if self._saving_backup_folder:
            return None  # the chosen folder is being recorded; its answer runs this check again
        if self.backup_worker is not None:
            # Probably a switch to another profile while the last one's backup runs: look
            # again soon, or this profile would wait for the next launch.
            self.backup_timer.setInterval(AUTO_BACKUP_RETRY_MS)
            self.backup_timer.start()
            return None
        conn = self._connect_or_gone(pid)
        if conn is None:
            return None
        try:
            enabled = settings.get(conn, "auto_backup")
            every, _keep = auto_backup.schedule(conn)
        finally:
            conn.close()
        if not enabled or not auto_backup.is_due(pid, self.ctx.now(), every):
            return None
        if self.is_busy():
            # A sync, a refresh or a model check is running: a backup then would only make
            # it slower. Look again in a minute (this repeats only while it's still busy).
            self.backup_timer.setInterval(AUTO_BACKUP_RETRY_MS)
            self.backup_timer.start()
            return None
        if self._must_ask_backup_folder():
            # The first backup waits for the answer, then the check runs again.
            self.ask_backup_folder()
            return None
        return self._start_backup(pid, manual=False)

    def _must_ask_backup_folder(self) -> bool:
        """No choice recorded yet, and there is a window to ask in. Without one (a window
        that was never shown, as in the tests) the backup just goes to the default folder
        and the question is kept for later; the CLI never reaches this."""
        return (
            not auto_backup.choice_made()
            and self.isVisible()
            and not self._closing
            and not self.ctx.closing
        )

    def ask_backup_folder(self) -> BackupFolderSheet | None:
        """Ask where backups should go, once. Another sheet already open (the person is
        reading something) or a question already up means try again in a minute instead of
        replacing it. Returns the sheet, or None when none opened."""
        if self._asking_backup_folder is not None:
            return None
        if sheets.current_sheet(self) is not None:
            self.backup_timer.setInterval(AUTO_BACKUP_RETRY_MS)
            self.backup_timer.start()
            return None
        every, keep = "weekly", auto_backup.KEEP
        pid = self.current_profile()
        if pid is not None and profiles.exists(pid):
            conn = self.ctx.connect(pid)
            try:
                every, keep = settings.get(conn, "backup_every"), auto_backup.schedule(conn)[1]
            finally:
                conn.close()
        sheet = BackupFolderSheet(auto_backup.default_root(), self, every, keep, self.ctx)
        self._asking_backup_folder = sheet
        sheet.finished.connect(self._backup_folder_answered)  # bound: Qt drops it with the window
        sheet.open()
        return sheet

    def _backup_folder_answered(self) -> None:
        sheet = self._asking_backup_folder
        self._asking_backup_folder = None
        if sheet is None or sheet.skip_animation or self._closing:
            # Closed by the program (a profile switch, a search), not by the person: not an
            # answer, so it asks again at the next check.
            return
        if sheet.picked is None:
            auto_backup.keep_default()  # the default folder: nothing to try, two small files
            self._backup_folder_saved(None, "")
            return
        # A folder the person picked is tried again while it is recorded (a drive that is
        # slow or gone can take seconds to answer): off the UI thread. Meanwhile no backup
        # starts (check_backup), or it would go to the folder that is still on record.
        self._saving_backup_folder = True
        worker = CallWorker(partial(_save_backup_folder, sheet.picked))
        worker.done.connect(self._backup_folder_saved)  # bound: Qt drops it with the window
        self.ctx.track(worker)
        worker.start()

    def _backup_folder_saved(self, kept: object, error: str) -> None:
        """`kept` is False when the picked folder went away and the default is used instead."""
        self._saving_backup_folder = False
        self.settings.refresh_backup_folder()
        if error:
            # Nothing was recorded. Not check_backup: it would ask again at once.
            self.say("Couldn't save the backup folder. The next backup check asks again.")
            return
        if kept is False:
            self.say("That folder can't be used any more, so backups go to the default folder.")
        self.check_backup()

    def back_up_now(self) -> AutoBackupWorker | None:
        """Settings' Back up now: a backup in the backups folder whether or not one is due."""
        pid = self.current_profile()
        if pid is None or self._closing or not self.ctx.may_start_job(pid):
            return None
        if self.backup_worker is not None or self.settings.is_transferring():
            self.say("A backup is already running.")
            return None
        return self._start_backup(pid, manual=True)

    def _start_backup(self, profile_id: str, manual: bool) -> AutoBackupWorker:
        conn = self.ctx.connect(profile_id)
        try:
            _every, keep = auto_backup.schedule(conn)
        finally:
            conn.close()
        worker = AutoBackupWorker(profile_id, self.ctx.now(), keep)
        worker.manual = manual
        worker.done.connect(self._backup_done)  # bound methods: Qt drops them with the window
        worker.finished.connect(self._backup_finished)
        self.backup_worker = worker
        self.settings.set_backup_running(True)
        self.ctx.track(worker)
        worker.start()
        return worker

    def _backup_done(self, profile_id: str, error: str) -> None:
        worker = self.sender()
        if error:
            # Said plainly, once; nothing waits on a backup, so nothing else is held up.
            self.say(f"Couldn't back up {profile_id} ({error}). It tries again next time.")
        elif getattr(worker, "manual", False):
            self.say("Backup saved.")

    def _backup_finished(self) -> None:
        if self.sender() is not self.backup_worker:
            return
        self.backup_worker = None
        self.settings.set_backup_running(False)
        self.settings.refresh_backup_line()

    def _apply_sync_schedule(self, restart: bool = False) -> None:
        """Start, change or stop the "Sync while the app is open" timer from the open
        profile's setting. `restart` counts a new interval from now (a profile switch);
        otherwise an unchanged interval keeps counting (Save settings)."""
        pid = self.current_profile()
        hours = 0
        if pid is not None and not self._closing and profiles.exists(pid):
            conn = self.ctx.connect(pid)
            try:
                hours = settings.SYNC_WHILE_OPEN_HOURS.get(settings.get(conn, "sync_while_open"), 0)
            finally:
                conn.close()
        if not hours:
            self.sync_timer.stop()
            return
        interval = hours * HOUR_MS
        if restart or not self.sync_timer.isActive() or self.sync_timer.interval() != interval:
            self.sync_timer.start(interval)

    def _scheduled_sync(self) -> bool:
        """A tick of Sync while the app is open. It starts Sync everything only when
        nothing else is running and the app isn't closing; otherwise the next tick tries
        again. Returns whether a sync started."""
        pid = self.current_profile()
        if self._closing or self.ctx.closing or pid is None or not profiles.exists(pid):
            return False
        if self.is_busy():
            return False
        conn = self._connect_or_gone(pid)
        if conn is None:
            return False
        try:
            sources = source_status.load(conn, pid, self.ctx.store)
        finally:
            conn.close()
        if not any(s.connected for s in sources):
            return False
        self.dashboard.start_sync("all")
        return self.dashboard.is_syncing()

    # -- recaps -------------------------------------------------------------

    def make_recaps(self) -> RecapWorker | None:
        """Make or update the recaps that are due, in the background (taste.recap.due).
        Runs on launch, on switching profiles, and after each sync."""
        pid = self.current_profile()
        if pid is None or self.dashboard.is_syncing() or not self.ctx.may_start_job(pid):
            return None  # closing: a thread started now would outlive the window
        if self.auto_recap is not None and self.auto_recap.isRunning():
            return None
        if self.past_worker is not None and self.past_worker.isRunning():
            return None  # never two drawings of one recap at once; it runs after the batch
        worker = RecapWorker(pid, self.ctx.art.cache, self.ctx.now())
        worker.made.connect(self._on_recaps_made)  # a bound method: Qt drops it with the window
        worker.finished.connect(self._auto_recap_finished)
        self.auto_recap = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _auto_recap_finished(self) -> None:
        """Past recaps that waited for this drawing start. A switch during it skipped the
        new profile's check: run that now."""
        worker = self.sender()
        if worker is None or self._closing:
            return
        worker.wait()  # finished is sent just before the thread ends
        self._start_waiting_past()
        if worker.profile_id != self.current_profile():
            QTimer.singleShot(0, self, self.make_recaps)

    def _on_recaps_made(self, _made: list) -> None:
        worker = self.sender()
        if worker is not None:
            self._recaps_made(worker.profile_id)

    def offer_past_recaps(self) -> None:
        """The first launch (or the first sync of a new profile) offers recaps for every
        past month and year (2.3). A batch the app closed in the middle of goes on."""
        pid = self.current_profile()
        if pid is None or (self.past_worker is not None and self.past_worker.isRunning()):
            return
        conn = self._connect_or_gone(pid)
        if conn is None:
            return
        try:
            state = recap.past_state(conn)
            periods = recap.past_periods(conn, self.ctx.now()) if state in ("", "making") else []
        finally:
            conn.close()
        if state == "making" and not periods:
            # Writes wait their turn off the UI thread: a sync can hold the database.
            self.ctx.writes.submit(pid, partial(recap.set_past_state, value="done"))
        elif state == "making":
            self._start_past(periods)
        elif state == "" and periods:
            self.dashboard.past.offer(recap.offer_text(periods))

    def _make_past_recaps(self) -> None:
        pid = self.current_profile()
        if pid is None:
            return
        self.ctx.writes.submit(
            pid,
            partial(_start_making_past, now=self.ctx.now()),
            partial(self._past_making_written, pid),
            owner=self,
            failure="Couldn't start the past recaps.",
        )

    def _past_making_written(self, profile_id: str, periods, error: str) -> None:
        if error or profile_id != self.current_profile():
            self.dashboard.past.hide_notice()  # offered again next launch, or that profile's
            return
        self._start_past(periods)

    def _decline_past_recaps(self) -> None:
        pid = self.current_profile()
        if pid is None:
            return
        # Each month is still a click away on Rev.
        self.ctx.writes.submit(
            pid,
            partial(recap.set_past_state, value="declined"),
            failure="Couldn't save your answer about past recaps.",
        )

    def _start_past(self, periods: list[Period]) -> None:
        pid = self.current_profile()
        if pid is None or not self.ctx.may_start_job(pid):
            return  # closing, or the profile is gone: it goes on at the next launch
        self.dashboard.past.making(0, len(periods))
        if self.auto_recap is not None and self.auto_recap.isRunning():
            # One drawing at a time: _auto_recap_finished starts it.
            self._past_waiting = periods
            return
        worker = RecapWorker(
            self.current_profile(), self.ctx.art.cache, self.ctx.now(), batch=periods
        )
        worker.progress.connect(self._past_progress)
        worker.finished.connect(self._past_finished)
        self.past_worker = worker
        self.ctx.track(worker)
        worker.start()

    def _start_waiting_past(self) -> None:
        periods, self._past_waiting = self._past_waiting, None
        if periods:
            self._start_past(periods)

    def _past_progress(self, done: int, total: int, name: str = "") -> None:
        worker = self.sender()
        if worker is not None and worker.profile_id == self.current_profile():
            self.dashboard.past.making(done, total, name)

    def _past_finished(self) -> None:
        worker = self.sender()
        if worker is None or self._closing:
            return
        if worker.profile_id != self.current_profile():
            # Another profile's batch, stopped by the switch. This profile's own checks were
            # skipped while it was still drawing: run them now.
            worker.wait()
            QTimer.singleShot(0, self, self.make_recaps)
            QTimer.singleShot(0, self, self.offer_past_recaps)
            return
        conn = self._connect_or_gone(worker.profile_id)
        if conn is None:
            return
        try:
            done = recap.past_state(conn) == "done"
        finally:
            conn.close()
        if done:
            self.dashboard.past.finished(worker.made_count)
        else:
            self.dashboard.past.hide_notice()  # stopped; it goes on next time
        self.recap.refresh_later()

    def _open_rev(self) -> None:
        self.sidebar.setCurrentRow(PAGES.index("Rev"))

    def _recaps_made(self, profile_id: str) -> None:
        """Announce a recap made for the first time, once."""
        if self._closing or profile_id != self.current_profile() or not profiles.exists(profile_id):
            return
        # Marked as announced off the UI thread (a sync can hold the database). The banner
        # shows once that's saved: if the write fails, the next check announces it instead.
        self.ctx.writes.submit(
            profile_id,
            _announce,
            partial(self._announced, profile_id),
            owner=self,
            failure="Couldn't note the new recap.",
        )

    def _announced(self, profile_id: str, waiting, error: str) -> None:
        if error or self._closing or profile_id != self.current_profile():
            return
        if waiting:
            # A year's recap outranks its December's: both come in January.
            self.banner_period = next((p for p in waiting if p.kind == "year"), waiting[0])
            self.dashboard.banner.show_text(recap.banner_text(self.banner_period))
            self.recap.refresh_later()  # drawn now only if Rev is the page in front

    def _open_banner_recap(self) -> None:
        if self.banner_period is not None:
            # The period first, so showing the page doesn't draw another one before it.
            self.recap.show_period(self.banner_period)
            self.show_page("Rev")

    def _more_like(self, medium: str, key: str, title: str) -> None:
        """A details sheet's More like this: the sheets close and For You shows it."""
        sheets.close_all(self)
        self.show_page("For You")
        self.for_you.more_like(medium, key, title)

    def _open_tuning(self) -> None:
        """Settings' Recommendations card: For You with its Tune panel open."""
        self.show_page("For You")
        self.for_you.show_tuning(True)

    def show_page(self, name: str) -> None:
        name = "Anime" if name == "Reports" else name
        if name in PAGES and self.current_profile() is not None:
            self.sidebar.setCurrentRow(PAGES.index(name))

    def sync_on_launch(self) -> bool:
        """Start a Sync everything if the profile asks for one on launch: every time, or
        when the last sync was a day ago or more. Returns whether it started."""
        self._starting_launch_sync = True
        try:
            return self._start_launch_sync()
        finally:
            self._starting_launch_sync = False
            self._launch_sync_decided = True
            QTimer.singleShot(0, self._maybe_check_rating_model)

    def _start_launch_sync(self) -> bool:
        pid = self.current_profile()
        if self._closing or pid is None or not profiles.exists(pid) or self.is_busy():
            return False
        conn = self.ctx.connect(pid)
        try:
            choice = settings.get(conn, "sync_on_launch")
            sources = source_status.load(conn, pid, self.ctx.store)
        finally:
            conn.close()
        if choice == "off" or not any(s.connected for s in sources):
            return False
        if choice == "daily":
            latest = max((s.last_sync for s in sources if s.last_sync), default=None)
            if latest:
                when = datetime.strptime(latest, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) - when < timedelta(days=1):
                    return False
        self.dashboard.start_sync("all")
        return self.dashboard.is_syncing()

    def _blocks_sync(self) -> bool:
        return (
            self.for_you.is_refreshing()
            or self.settings.is_transferring()
            or self.model_worker is not None
        )

    def _blocks_recs(self) -> bool:
        return (
            self.dashboard.is_syncing()
            or self.settings.is_transferring()
            or self.model_worker is not None
        )

    def is_busy(self) -> bool:
        return (
            self.dashboard.is_syncing()
            or self.for_you.is_refreshing()
            or self.settings.is_transferring()
            or self.model_worker is not None
        )

    def _update_busy(self, *_args) -> None:
        self.dashboard.set_blocked(self._blocks_sync())
        self.for_you.set_blocked(self._blocks_recs())
        self.settings.sources.set_busy(self.is_busy())
        enabled = self.current_profile() is not None and not self.is_busy()
        had_focus = self.profile_picker.hasFocus()
        self.profile_picker.setEnabled(enabled)
        if had_focus and not enabled:
            # Qt would hand focus to the next control, the sidebar toggle, and ring it.
            self.sidebar.focus_current()
        if self._recompute_pending and not self._blocks_recs() and not self.for_you.is_refreshing():
            self._recompute_pending = self.for_you.start_refresh(fetch=False) is None
        QTimer.singleShot(0, self._maybe_check_rating_model)

    # -- first-launch rating model choice -----------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().paintEvent(event)
        if not self._first_paint:
            self._first_paint = True
            QTimer.singleShot(0, self._maybe_check_rating_model)
            self.music_preload_timer.start()
            self.backup_timer.setInterval(AUTO_BACKUP_DELAY_MS)
            self.backup_timer.start()

    def _preload_music(self) -> None:
        pid = self.current_profile()
        if self._closing or pid is None or not self.ctx.may_start_job(pid):
            return
        self.reports.preload_music(launch=True)

    def _dismiss_model_dialog(self) -> None:
        dialog, self.model_dialog = self.model_dialog, None
        if dialog is not None:
            dialog.reject()
            dialog.deleteLater()

    def _cancel_model_check(self) -> None:
        self._model_generation += 1
        worker, self.model_worker = self.model_worker, None
        if worker is not None:
            worker.cancel()
        self._model_offer = None
        self._pending_model_choice = None
        self._dismiss_model_dialog()
        self._update_busy()

    def _current_model_check(self, worker: ModelCheckWorker) -> bool:
        pid = self.current_profile()
        return (
            not self._closing
            and not worker.is_cancelled()
            and worker.generation == self._model_generation
            and pid == worker.profile_id
            and worker.version == recommend.MODEL_SET_VERSION
            and profiles.exists(pid)
            and profiles.db_path(pid).resolve() == worker.path
            and worker.identity() == worker.file_identity
        )

    def _maybe_check_rating_model(self) -> None:
        if (
            self._closing
            or not self._first_paint
            or not self.isVisible()
            or not self._launch_sync_decided
            or self._starting_launch_sync
            or self.is_busy()
            or self.model_dialog is not None
        ):
            return
        if self._model_offer is not None:
            self.ask_rating_model(answer=self._pending_model_choice)
            return
        pid = self.current_profile()
        if pid is None or not profiles.exists(pid):
            return
        path = profiles.db_path(pid).resolve()
        try:
            info = path.stat()
        except FileNotFoundError:
            return
        key = (path, (info.st_dev, info.st_ino), recommend.MODEL_SET_VERSION)
        if key in self._model_seen:
            return
        conn = self.ctx.connect(pid)
        try:
            if comparison.asked_version(conn) >= recommend.MODEL_SET_VERSION:
                return
        finally:
            conn.close()
        worker = ModelCheckWorker(pid)
        worker.generation = self._model_generation
        worker.message.connect(self._model_check_message)
        worker.finished.connect(self._model_check_finished)
        self.model_worker = worker
        self.ctx.track(worker)
        worker.start()
        self._update_busy()

    def _model_check_message(self, text: str) -> None:
        worker = self.sender()
        if worker is not None and worker is self.model_worker and self._current_model_check(worker):
            self.say(text)

    def _model_check_finished(self) -> None:
        worker = self.sender()
        if worker is None or worker is not self.model_worker:
            return
        self.model_worker = None
        if self._current_model_check(worker) and worker.result is not None:
            if worker.result["count"] == 0:
                self.ctx.writes.submit(
                    worker.profile_id,
                    partial(comparison.mark_asked, version=worker.version),
                    failure="Couldn't note the rating check.",
                )
                self._model_seen.add((worker.path, worker.file_identity, worker.version))
            else:
                self._model_offer = worker, worker.result
        else:
            # A failed check gets another chance next launch, without a retry loop.
            self._model_seen.add((worker.path, worker.file_identity, worker.version))
        self._update_busy()

    def ask_rating_model(self, answer: str | None = None) -> bool:
        """Open the startup choice; an explicit answer bypasses the dialog for tests."""
        if self._model_offer is None:
            return False
        worker, checks = self._model_offer
        if not self._current_model_check(worker):
            self._cancel_model_check()
            return False
        if answer is not None and answer not in (*settings.REC_MODEL_CHOICES, "later"):
            raise ValueError("Unknown rating model choice")
        if answer is None:
            if self.model_dialog is not None or self.is_busy():
                return False
            if sheets.current_sheet(self) is not None:
                # A sheet is open (a result or a chart's list being read): opening this one
                # would replace it. Ask again in a moment, like the backup question does.
                QTimer.singleShot(SHEET_RETRY_MS, self, self._maybe_check_rating_model)
                return False
            conn = self.ctx.connect(worker.profile_id)
            try:
                selected = settings.get(conn, "rec_model_anime")
            finally:
                conn.close()
            dialog = ModelChoiceDialog(checks, selected=selected, parent=self)
            self.model_dialog = dialog
            self._model_seen.add((worker.path, worker.file_identity, worker.version))
            dialog.accepted.connect(self._model_choice_accepted)
            dialog.rejected.connect(self._model_choice_later)
            dialog.open()
            return True
        self._dismiss_model_dialog()
        self._model_seen.add((worker.path, worker.file_identity, worker.version))
        if answer != "later" and self.is_busy():
            self._pending_model_choice = answer
            return True
        self._model_offer = None
        self._pending_model_choice = None
        if answer != "later":
            # Saved off the UI thread like other clicks; the recompute follows once it is.
            self.ctx.writes.submit(
                worker.profile_id,
                partial(comparison.apply_choice, name=answer, version=worker.version),
                partial(self._model_choice_written, worker.profile_id),
                owner=self,
                failure="Couldn't save the rating model.",
            )
        return True

    def _model_choice_written(self, profile_id: str, changed, error: str) -> None:
        if error or profile_id != self.current_profile():
            return
        # Choosing the existing default still refreshes the saved suggestions.
        keys = {f"rec_model_{medium}" for medium in ("anime", "film", "tv", "book")}
        self._after_settings_saved(sorted(set(changed) | keys))

    def _model_choice_accepted(self) -> None:
        dialog = self.sender()
        if dialog is not None and dialog is self.model_dialog:
            self.ask_rating_model(answer=dialog.choice())

    def _model_choice_later(self) -> None:
        if self.sender() is self.model_dialog:
            self.ask_rating_model(answer="later")

    def _ask_new_profile(self) -> tuple[str, str] | None:
        dialog = NewProfileDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.values()

    def new_profile(self, values: tuple[str, str] | None = None) -> bool:
        values = values or self._ask_new_profile()
        if not values:
            return False
        profile_id, name = values
        try:
            profiles.create(profile_id, name)
        except (ProfileError, SettingError) as exc:
            sheets.notify(self, "Couldn't create the profile", str(exc))
            return False
        self.reload_profiles(select=profile_id)
        self.sidebar.setCurrentRow(PAGES.index("Settings"))  # first stop: keys and usernames
        self.say(f"Created {profile_id}. Add your usernames and API keys.")
        return True

    def say(self, text: str) -> None:
        """A short message near the bottom of the page, gone after STATUS_MS."""
        self.toast.setText(text)
        self.toast.adjustSize()
        self._place_toast()
        self.toast.show()
        self.toast.raise_()
        self.toast_timer.start(STATUS_MS)

    def _place_toast(self) -> None:
        area = self.stack.geometry()
        self.toast.move(
            area.x() + (area.width() - self.toast.width()) // 2,
            area.bottom() - self.toast.height() - 24,
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        if not self.toast.isHidden():
            self._place_toast()
        self.search_box.reposition()
        sheets.refit(self)

    def _new_profile_from_menu(self) -> None:
        self.new_profile()

    def _picture_from_menu(self) -> None:
        self.change_picture()

    def change_picture(self, path: str | None = None) -> bool:
        """Use an image as the profile's picture (cropped to a square, kept beside its
        database). `path` skips the file dialog (tests)."""
        pid = self.current_profile()
        if pid is None:
            return False
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self,
                "Choose a profile picture",
                str(Path.home() / "Pictures"),
                "Pictures (*.png *.jpg *.jpeg *.webp *.gif *.bmp)",
            )
        if not path:
            return False
        if self.picture_worker is not None and self.picture_worker.isRunning():
            self.say("Still making the last picture. Try again in a moment.")
            return False
        if not self.ctx.may_start_job(pid):
            return False
        # Decoding and shrinking a big picture takes about a second: not on the UI thread.
        target = profiles.picture_path(pid)
        worker = CallWorker(lambda: save_picture(path, target))
        self.picture_worker = worker
        worker.profile_id = pid  # deleting the profile waits for it
        self.picture_profile = pid
        worker.done.connect(self._picture_made)
        self.ctx.track(worker)
        worker.start()
        return True

    def _picture_made(self, problem: object, error: str) -> None:
        pid = self.picture_profile
        if not profiles.exists(pid):  # deleted meanwhile: don't leave its picture behind
            with contextlib.suppress(OSError, profiles.ProfileError):
                profiles.picture_path(pid).unlink(missing_ok=True)
            return
        if error or problem:
            self.say(str(problem or "Couldn't save the picture in the data folder."))
            return
        if self.current_profile() == pid:
            self.profile_picker.refresh_picture()
        self.say("Picture saved.")

    def remove_picture(self) -> None:
        pid = self.current_profile()
        if pid is not None:
            if self.picture_worker is not None and self.picture_worker.isRunning():
                self.say("Still making the last picture. Try again in a moment.")
                return
            try:
                profiles.picture_path(pid).unlink(missing_ok=True)
            except OSError:  # open in another program on Windows
                self.say("Couldn't remove the picture. Try again in a moment.")
                return
            self.profile_picker.refresh_picture()

    def _apply_preferences(self, profile_id: str) -> None:
        """Settings that change how everything reads, not what it shows: the clock."""
        conn = self.ctx.connect(profile_id)
        try:
            local_time.use_clock(settings.get(conn, "clock_format"))
        finally:
            conn.close()

    def _after_settings_saved(self, changed: list[str]) -> None:
        # Release the model-check blocker before starting this settings recompute.
        self._cancel_model_check()
        pid = self.current_profile()
        if "clock_format" in changed or "week_start" in changed:
            self._apply_preferences(pid)
            # Times and weeks are on every page: they all redraw, each when it's shown.
            for page in (self.for_you, self.recap):
                page.refresh_later()
        if "sync_while_open" in changed:
            self._apply_sync_schedule()
        if "auto_backup" in changed:
            self._backup_switched()
        if "include_nsfw" in changed:
            self.rebuild_search(drop=True)  # no index answers while it could show adult shows
        index = self.profile_picker.currentIndex()
        self.profile_picker.setItemText(index, profiles.display_name(pid))
        self.dashboard.refresh_later()
        self.reports.refresh_later()
        if set(changed) & set(recommend.REC_SETTINGS):
            # Plan to Watch, minimum raters, and so on change the lists: recompute from
            # what's cached (no network, about a second, in the background). A refresh or
            # sync already running may have read the old settings: recompute after it.
            self._recompute_pending = self.for_you.start_refresh(fetch=False) is None

    def _backup_switched(self) -> None:
        """The weekly backup was turned on or off in Settings. Turned on before the person
        has said where backups go, it asks now (it doesn't wait for a backup to be due);
        the answer then runs the check."""
        pid = self.current_profile()
        if pid is None or not profiles.exists(pid) or not self._must_ask_backup_folder():
            return
        conn = self.ctx.connect(pid)
        try:
            enabled = settings.get(conn, "auto_backup")
        finally:
            conn.close()
        if enabled:
            self.ask_backup_folder()

    def _after_undo(self, title: str) -> None:
        """Settings' Hidden picks forgot a "Not interested": recompute from the cache, as
        a recommendation setting change does, so the title can come back."""
        self._cancel_model_check()
        self.for_you.refresh_later()
        self._recompute_pending = self.for_you.start_refresh(fetch=False) is None
        # Not "can be suggested again": another hidden season may still cover it, and a
        # running sync puts the recompute off until it ends.
        name = title or "That pick"
        self.say(f"{name} is no longer hidden. The lists update shortly.")

    def _after_profile_restored(self, profile_id: str) -> None:
        self.ctx.forget(profile_id)
        # The backup's picture came from outside the app: before it's first shown, it's
        # read through the same checks as a picked one and saved again (or dropped).
        reencode_picture(profiles.picture_path(profile_id))
        self.reload_profiles(select=profile_id)
        self.show_page("Settings")

    def _after_profile_deleted(self, profile_id: str) -> None:
        self.say(f"Deleted profile {profile_id}.")
        self.reload_profiles()

    # -- window -------------------------------------------------------------

    def bring_to_front(self) -> None:
        """Called when the app is opened again while already running."""
        if self._closing:
            # Hidden while a thread finishes: showing it again brought back a window whose
            # jobs had all been told to stop.
            return
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _confirm_quit_during_sync(self) -> bool:
        what = "A sync" if self.dashboard.is_syncing() else "A recommendations refresh"
        return sheets.confirm(
            self,
            f"{what} is running",
            "Quit anyway? It stops, and the next one picks up where it left off.",
            yes="Quit anyway",
            no="Keep running",
        )

    def _finish_close(self) -> None:
        """Try the close again; it goes through once no thread is running."""
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        workers = [w for w in (self.dashboard.worker, self.for_you.worker) if w is not None]
        if not self._closing:
            # Only long work is worth asking about; a recompute from the cache takes a second.
            long_work = self.dashboard.is_syncing() or self.for_you.is_fetching()
            if long_work and not self._confirm_quit_during_sync():
                event.ignore()
                return
            self._closing = True
            self.ctx.closing = True  # a sync ending now starts no new job (preload)
            if self.instance_server is not None:
                self.instance_server.close()
            self._cancel_model_check()
            # A Hardcover sign-in waits up to five minutes for the browser: stop it now,
            # or closing froze for the whole wait and an approval then started a sync.
            self.settings.sources.stop_hardcover()
            # Stops after the page in flight; committed pages stay and the next run resumes.
            for worker in workers:
                if worker.isRunning():
                    worker.cancel()
            for thread in self.ctx.threads:  # past recaps stop before their next period
                if hasattr(thread, "cancel"):
                    thread.cancel()
        stuck = [w for w in [*workers, *self.ctx.threads] if w.isRunning()]
        if stuck:
            # Cancel lands at the next progress message, and a request in its timeout or a
            # Retry-After wait can outlast it. Dropping a running thread makes Qt abort, and
            # a blocking wait here made Windows show "Not responding", so the window goes
            # now and a short timer finishes the close once every thread has ended.
            self.hide()
            if not self.close_timer.isActive():
                self.close_timer.start()
            event.ignore()
            return
        self.close_timer.stop()
        self.ctx.shutdown()
        event.accept()
