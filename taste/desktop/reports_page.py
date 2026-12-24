"""Reports: a page of charts per medium. The numbers behind them are one click away as CSV.

The data comes from taste.charts (Qt-free); this page only lays it out. Every
report view can be exported, one at a time or all at once, from the Export menu.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QMenu,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from taste import charts, db, profiles, reports
from taste.desktop import motion, rec_check, sheets, theme, ui_state
from taste.desktop.anime_view import AnimeView
from taste.desktop.books_view import BooksView
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.music_view import MusicView
from taste.desktop.screen_view import ScreenView
from taste.desktop.widgets import (
    Card,
    LazyPage,
    heading,
    label,
    page_title,
)
from taste.desktop.workers import CallWorker


class SectionContent:
    """A page's charts, or a card saying how to fill them, never both."""

    def __init__(self, grid: QGridLayout, empty: Card) -> None:
        self.grid = grid
        self.empty = empty

    def show_data(self, has_data: bool) -> None:
        for i in range(self.grid.count()):
            item = self.grid.itemAt(i)
            widget = item.widget()
            if widget is not None and widget is not self.empty:
                widget.setVisible(has_data)
            elif item.layout() is not None:
                for j in range(item.layout().count()):
                    child = item.layout().itemAt(j).widget()
                    if child is not None:
                        child.setVisible(has_data)
        self.empty.setVisible(not has_data)

    def isVisible(self) -> bool:  # noqa: N802 (Qt naming, like the widget it replaced)
        return not self.empty.isVisible()


def empty_or(grid: QGridLayout, text: str) -> SectionContent:
    card = Card()
    across, down = theme.EMPTY_PADDING
    card.body.setContentsMargins(across, down, across, down)
    card.body.addWidget(heading("Nothing here yet", theme.EMPTY_TITLE_PX))
    card.body.addWidget(label(text, role="muted", wrap=True))
    card.body.addStretch()
    grid.addWidget(card, 0, 0, grid.rowCount(), max(grid.columnCount(), 1))
    content = SectionContent(grid, card)
    content.show_data(False)
    return content


SECTIONS = {
    "anime": "Anime",
    "music": "Music",
    "books": "Books",
    "screen": "Films and TV",
}
EMPTY_SECTION = {
    "books": (
        "No books yet. Connect your Hardcover account on the Settings page, then sync, and "
        "your reading shows up here: books per year, your stars against everyone's, and the "
        "authors you read most."
    ),
    "screen": (
        "No films or TV yet. Connect your TMDB account on the Settings page, then sync, and "
        "your ratings show up here: how you rate, how that compares with TMDB, and the "
        "directors you watch most."
    ),
}


def section_page() -> tuple[QScrollArea, QGridLayout]:
    """A scrolling page whose rows share the window's height."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    body = QWidget()
    scroll.setWidget(body)
    grid = QGridLayout(body)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(theme.GAP)
    return scroll, grid


class _Pages:
    """`pages[key]` is the scroll page of one medium, built on first use."""

    def __init__(self, owner: ReportsPage) -> None:
        self.owner = owner
        self.found: dict[str, QScrollArea] = {}

    def __getitem__(self, key: str) -> QScrollArea:
        return self.owner._build(key)

    def __iter__(self):
        return iter(SECTIONS)

    def __len__(self) -> int:
        return len(SECTIONS)

    def keys(self):
        return SECTIONS.keys()

    def values(self):
        return [self[key] for key in SECTIONS]


class ReportsPage(LazyPage, QWidget):
    """Reports, one page per medium. The sidebar's Reports group picks the page."""

    exported = Signal(object)  # what a finished export wrote (a file or folder), or None

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.current = "anime"
        self.sections_stale: set[str] = set()  # sections to redraw when next opened
        self.checks_stale: set[str] = set()  # For You checks to redraw when next opened

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.PAGE_MARGINS)
        layout.setSpacing(theme.PAGE_SPACING)
        top = QHBoxLayout()
        self.title = page_title("Anime")
        top.addWidget(self.title)
        top.addStretch()
        self.export_button = QToolButton()
        self.export_button.setText("Export CSV")
        self.export_button.setObjectName("ExportButton")
        self.export_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.export_menu = QMenu(self.export_button)
        self.export_menu.aboutToShow.connect(motion.menu_effects)
        self.export_menu.addAction("All reports…", lambda: self.export_all())
        self.export_menu.addSeparator()
        for report in reports.REPORTS:
            self.export_menu.addAction(
                f"{report.title}…", lambda v=report.view: self.export_report(v)
            )
        self.export_button.setMenu(self.export_menu)
        top.addWidget(self.export_button)
        layout.addLayout(top)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.status = label("", role="muted")
        layout.addWidget(self.status)
        self.status.setVisible(False)  # only while an export has something to say
        # Each medium's page is built the first time it's shown (or reached for), not at
        # launch: four views of charts and cover walls cost about a tenth of a second
        # before the window painted, for pages most launches never open.
        self.pages = _Pages(self)
        self.built: set[str] = set()
        self.music_opened = False  # shown at least once this session (built is not enough)
        self.launch_preloaded = False  # the launch preload ran (see preload_music)
        self.rebuild_spent = False  # and the one rebuild after the launch sync
        self._views: dict[str, QWidget] = {}
        self._sections: dict[str, SectionContent] = {}
        self.data: charts.ReportData | None = None
        self.period = ""
        self.set_period(ui_state.load().get("plays_period", "month"), remember=False)

    # -- building -----------------------------------------------------------

    def _build(self, key: str) -> QScrollArea:
        """The page for one medium, built on first use. Every medium is on one skeleton
        (span switch, six tiles, pictures beside the main chart, three charts, then the
        people I keep coming back to), each its own view."""
        if key in self.built:
            return self.pages.found[key]
        scroll, grid = section_page()
        # Marked built first, so anything this build touches finds the view, not a rebuild.
        self.built.add(key)
        self.pages.found[key] = scroll
        view = {"anime": AnimeView, "music": MusicView, "books": BooksView, "screen": ScreenView}[
            key
        ](self.ctx)
        self._views[key] = view
        grid.addWidget(view, 0, 0)
        grid.setRowStretch(0, 1)
        if key in EMPTY_SECTION:
            self._sections[key] = empty_or(grid, EMPTY_SECTION[key])
        if key == "music":
            view.period_switch.changed.connect(self.set_period)
            self._show_period()
        self.stack.addWidget(scroll)
        return scroll

    def _view(self, key: str) -> QWidget:
        self._build(key)
        return self._views[key]

    @property
    def anime(self) -> AnimeView:
        return self._view("anime")

    @property
    def music(self) -> MusicView:
        return self._view("music")

    @property
    def books(self) -> BooksView:
        return self._view("books")

    @property
    def screen(self) -> ScreenView:  # shadows QWidget.screen(), as the attribute always did
        return self._view("screen")

    @property
    def books_section(self) -> SectionContent:
        self._build("books")
        return self._sections["books"]

    @property
    def screen_section(self) -> SectionContent:
        self._build("screen")
        return self._sections["screen"]

    # Short names for the charts the page drives itself and the tests reach for.
    @property
    def plays_chart(self):
        return self.music.plays_chart

    @property
    def plays_card(self):
        return self.music.plays_card

    @property
    def period_switch(self):
        return self.music.period_switch

    @property
    def scope(self):
        return self.music.scope

    @property
    def hour_chart(self):
        return self.music.hour_chart

    @property
    def hour_card(self):
        return self.music.hour_card

    @property
    def scores(self):
        return self.anime.scores

    @property
    def drop_chart(self):
        return self.anime.drop_chart

    @property
    def genres(self):
        return self.anime.genres

    def show_section(self, key: str) -> None:
        """One medium's page. The sidebar calls this."""
        key = key if key in SECTIONS else "anime"
        self.music_opened = self.music_opened or key == "music"
        self._build(key)  # the first time this medium is opened
        if key == self.current and self.stack.currentWidget() is self.pages[key]:
            self.refresh_if_stale()
            if key in self.checks_stale:
                self._show_check(key)
            return
        self.current = key
        if self.stale:
            self.refresh_if_stale()  # fresh data, drawn straight into this section
        else:
            self._refresh_section(key)
        self.title.setText(SECTIONS[key])
        if key in self.checks_stale:
            self._show_check(key)

        self.stack.setCurrentWidget(self.pages[key])  # its last drawn state, at once

    # -- data ---------------------------------------------------------------

    def _say(self, text: str) -> None:
        """The line under the page: an export's progress or result. It takes no room (a
        band of bare background under every page, most of a short window) until it
        has something to say."""
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def set_profile(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        self.rebuild_spent = False  # the other profile's first sync may rebuild once
        self._say("")
        if "music" in self.built:
            self.music.drop_preload()  # the other profile's numbers
        if self.isVisibleTo(self.window()):
            self.stale = False
            self.refresh()
        else:
            # Nobody is looking at Reports: nothing is loaded or drawn until it's opened.
            self.data = None
            self.sections_stale = set()
            self.stale = True

    def preload_music(self, launch: bool = False) -> CallWorker | None:
        """Music's first view, built in the background (the slowest page to open). Only
        while Music is still to be drawn from the data loaded last. Until Music has been
        opened this session it is a launch thing: the preload a moment after launch
        (`launch`), and one rebuild when the sync that follows lands. Later syncs (a
        scheduled one every few hours) build nothing for a page nobody has opened: the
        view takes about 0.1 s, so it isn't worth a rebuild each time."""
        drawn = self.data is not None and "music" not in self.sections_stale
        if self.profile_id is None or drawn:
            return None
        unwanted = not self.launch_preloaded or self.rebuild_spent
        if not self.music_opened and not launch and unwanted:
            return None
        worker = self.music.preload(self.profile_id)
        if worker is not None and not self.music_opened:
            if launch:
                self.launch_preloaded = True
            else:
                self.rebuild_spent = True
        return worker

    def refresh_later(self) -> None:  # after a sync or Save settings
        if "music" in self.built:
            self.music.drop_preload()  # built from the numbers before it
        super().refresh_later()
        # A launch sync usually ends after the first preload: build it again from the new
        # numbers, or the first Music view is back to loading on the UI thread.
        self.preload_music()

    @profile_guard
    def refresh(self) -> None:
        if not self.profile_id:
            return
        conn = self.ctx.connect(self.profile_id)
        try:
            data = charts.load(conn, now=self.ctx.now())
        finally:
            conn.close()

        self.data = data
        # Only the section on screen now; each other one when it's next opened.
        self.sections_stale = set(SECTIONS)
        self._refresh_section(self.current)

    def _refresh_section(self, key: str) -> None:
        if key not in self.sections_stale or self.data is None:
            return
        self.sections_stale.discard(key)
        data = self.data
        self._show_check(key)
        if key in ("anime", "music"):
            view = self._view(key)
            if view.profile_id != self.profile_id:
                view.set_profile(self.profile_id)
            view.refresh(data)
            if key == "music":
                self._show_plays()
            return
        view = self._view(key)
        section, has = (
            (self._sections[key], data.has_books)
            if key == "books"
            else (self._sections[key], data.has_screen)
        )
        section.show_data(has)  # or what fills it before there's data
        if has:
            if view.profile_id != self.profile_id:
                view.set_profile(self.profile_id)
            else:
                view.refresh()

    def refresh_checks(self) -> None:
        """After For You recomputed: the checks at the foot of the built pages, the one
        in front now and each other one when it's next opened."""
        self.checks_stale = set(self.built)
        if self.current in self.built and self.isVisible():
            self._show_check(self.current)

    @profile_guard
    def _show_check(self, key: str) -> None:
        """The For You check at the foot of the page, from the latest saved lists."""
        self.checks_stale.discard(key)
        if not self.profile_id:
            return
        conn = self.ctx.connect(self.profile_id)
        try:
            rec_check.show_check(self._view(key).check_card, conn, key)
        finally:
            conn.close()

    def lazy_refresh(self) -> None:  # LazyPage: after a sync, when shown
        self.refresh()

    def set_period(self, period: str, remember: bool = True) -> None:
        """Plays per week, month, or year. The choice is kept for every profile."""
        period = period if period in charts.PERIODS else "month"
        self.period = period
        self._show_period()
        if remember:
            ui_state.save(plays_period=period)

    def _show_period(self) -> None:
        """Put the chosen period on Music's switch and card, once Music is built (it picks
        the period up when it is)."""
        if "music" not in self.built:
            return
        music = self.music
        music.period_switch.set_value(self.period)
        music.plays_card.title.setText(f"Plays per {self.period}")
        music.plays_chart.set_chart_title(f"Plays per {self.period}")
        self._show_plays()

    def _show_period_note(self) -> None:
        """Under Weeks, the day a week starts on: Monday with the "Weeks start on" setting,
        which the Music numbers' weekdays follow (Sunday while they aren't loaded yet)."""
        card = self.music.plays_card
        stats = self.music.stats
        monday = bool(stats and stats.by_weekday and stats.by_weekday[0][0] == "Monday")
        note = f"Weeks start on {'Monday' if monday else 'Sunday'}, your time."
        card.note.setText(note if self.period == "week" else "")
        card.note.setVisible(self.period == "week")

    def _show_plays(self) -> None:
        if "music" not in self.built:
            return
        self._show_period_note()
        series = self.data.periods[self.period] if self.data else []
        self.music.plays_period = self.period
        self.music.plays_keys = [key for key, _ in series]
        names = [charts.period_label(self.period, key) for key, _ in series]
        self.music.plays_chart.set_data(
            [plays for _, plays in series],
            [axis for axis, _ in names],
            partial_last=bool(self.data) and self.data.partial[self.period],
            tips=[
                f"{hover}: {plays:,} {'play' if plays == 1 else 'plays'}"
                for (_, hover), (_, plays) in zip(names, series, strict=True)
            ],
        )

    # -- export -------------------------------------------------------------

    def _ask_file(self, suggested: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, "Export report", suggested, "CSV (*.csv)")
        return path

    def _ask_folder(self) -> str:
        return QFileDialog.getExistingDirectory(self, "Export all reports to")

    def export_report(self, view: str, path: str | None = None) -> CallWorker | None:
        """One report view as CSV, written off the UI thread; `exported` says when.
        `path` skips the file dialog (tests)."""
        if not self.profile_id:
            return None
        report = next(r for r in reports.REPORTS if r.view == view)
        target = path or self._ask_file(f"{self.profile_id}-{report.csv_name}")
        if not target:
            return None
        return self._export(
            lambda conn: reports.write_csv(conn, report, Path(target)),
            Path(target),
            lambda _rows: f"Saved {target}",
        )

    def _ask_replace(self, out: Path) -> bool:
        return sheets.confirm(
            self,
            "Replace the earlier export?",
            f"{out.name} already holds CSV files from an earlier export. Replace them?",
            yes="Replace",
            no="Keep them",
        )

    def export_all(
        self, folder: str | None = None, replace: bool | None = None
    ) -> CallWorker | None:
        """Every report view as CSV, in one folder. An earlier export there is replaced
        only after asking; `replace` answers for the dialog (tests)."""
        if not self.profile_id:
            return None
        target = folder or self._ask_folder()
        if not target:
            return None
        out = Path(target) / f"taste-engine-{self.profile_id}"
        earlier = out.is_dir() and any(out.glob("*.csv"))
        if earlier and not (self._ask_replace(out) if replace is None else replace):
            return None
        return self._export(
            lambda conn: reports.write_csvs(conn, out),
            out,
            lambda written: f"Saved {len(written)} CSV files to {out}",
        )

    def _export_done(self, result, error: str) -> None:
        worker = self.sender()
        self.export_button.setEnabled(True)
        if error or worker is None:
            self._say(f"Couldn't export ({error or 'stopped'}).")
            self.exported.emit(None)
            return
        self._say(worker.saved_text(result))
        self.exported.emit(worker.target)

    def _export(self, write, target: Path, saved) -> CallWorker:
        """Run `write(conn)` on a worker thread: a big history took seconds, the window
        frozen meanwhile. One export at a time."""
        path = profiles.db_path(self.profile_id)

        def call():
            if not path.is_file():  # deleted meanwhile: connecting would make an empty one
                raise profiles.ProfileError("the profile was deleted")
            conn = db.connect(path, setup=False)  # its own connection, on its own thread
            try:
                return write(conn)
            finally:
                conn.close()

        worker = CallWorker(call)
        worker.profile_id = self.profile_id  # deleting the profile waits for the export
        worker.saved_text, worker.target = saved, target
        worker.done.connect(self._export_done)  # a bound method: Qt drops it with the page
        self.ctx.track(worker)
        self.export_button.setEnabled(False)
        self._say("Exporting…")
        worker.start()
        return worker
