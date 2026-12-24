"""Dashboard page layout, data refresh, and sync actions."""

from __future__ import annotations

import dataclasses
from functools import partial
from types import SimpleNamespace

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QMenu,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from taste import (
    activity,
    airing,
    animestats,
    bookstats,
    charts,
    db,
    local_time,
    musicstats,
    overview,
    persona,
    profiles,
    settings,
    source_status,
)
from taste.desktop import motion, theme
from taste.desktop.cards import GenreCard
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.dashboard_cards import (
    RECAP_NAME,
    AiringCard,
    Banner,
    CrowdCard,
    GettingStarted,
    MonthCard,
    PastRecaps,
    Shelf,
    SyncStrip,
    TasteCard,
    book_caption,
    finished_caption,
    finished_tip,
    rated_caption,
)
from taste.desktop.details_dialog import open_details
from taste.desktop.item_dialog import open_item
from taste.desktop.plots import AreaChart, BarChart, TrendChart
from taste.desktop.widgets import (
    Card,
    ElidedLabel,
    LazyPage,
    ScrollArea,
    card_title,
    page_title,
    plain_tip,
)
from taste.desktop.workers import CallWorker, SyncWorker
from taste.recommend import artist_picture

POSTER = QSize(104, 148)
COVER = QSize(104, 104)
SCOPE_TIP = "Most played on Last.fm in the last {days} days. {note}"
# Enough for a very wide window. Shelves show as many as fit, and an item downloads
# its picture only once it's on screen.
SHELF_MAX = 30
WIDE = 1500  # page width from which three cards go across instead of two
TRAIT_MIN = 350  # the least width of one trait chip; six fit one line from 2100 px
COLUMNS = 12  # grid columns: thirds are 4, halves 6
WEEKS_MIN_STEP = 18
TREND_NOTE = (
    "Average per year, 1 to 10, book stars doubled. Anime and books by the year finished, "
    "films and TV by the year I rated (TMDB keeps no watch date)."
)


def read_page(conn, now, profile_id: str, store) -> SimpleNamespace:
    """Everything the Dashboard shows, read from the database (no Qt: it runs on a worker's
    thread). `now` is the page's clock."""
    cfg = settings.get_all(conn)
    count = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    entries = count("SELECT COUNT(*) FROM stg_mal_list_entries WHERE removed_at IS NULL")
    scored = count("SELECT COUNT(*) FROM core_ratings WHERE source='mal'")
    plays = count("SELECT COUNT(*) FROM core_behavior_events WHERE source='lastfm'")
    summary = conn.execute("SELECT * FROM rpt_mal_critic_summary").fetchone()
    book_stats = bookstats.load(conn)  # loaded once for Your taste and the crowd card
    counts = overview.artist_play_counts(conn)
    crowd = overview.vs_crowd(conn, books=book_stats, counts=counts)
    sources = source_status.load(conn, profile_id, store)
    interrupted = count("SELECT COUNT(*) FROM sync_lastfm_windows WHERE status = 'open'")
    distribution = overview.score_distribution(conn)
    broadcasts = airing.load(conn, now)
    finished = overview.recently_finished(conn, limit=SHELF_MAX)
    albums = overview.on_repeat(conn, now, limit=SHELF_MAX)
    generous, harsh = overview.genre_lean(conn)
    scope_note = settings.lastfm_scope_note(conn)
    glance = activity.glance(conn, activity.current(conn, "month", now))
    if glance.top_artist:  # one indexed lookup, for the picture under the plays tile
        glance = dataclasses.replace(
            glance, top_artist_art=artist_picture(conn, glance.top_artist[0])
        )
    profile = persona.load(conn, books=book_stats, counts=counts)
    books = activity.recently_read(conn, SHELF_MAX)
    films = activity.recently_rated(conn, "movie", SHELF_MAX)
    shows = activity.recently_rated(conn, "tv", SHELF_MAX)
    weeks, is_partial = charts.plays_by_period(conn, activity.today(conn, now))
    # The slowest of these queries; a hidden card never needs it.
    trend = overview.taste_over_time(conn) if "trend" in cfg["dashboard_cards"].split(",") else []
    return SimpleNamespace(
        cfg=cfg, entries=entries, scored=scored, plays=plays, summary=summary, crowd=crowd,
        sources=sources, interrupted=interrupted, distribution=distribution,
        broadcasts=broadcasts, finished=finished, albums=albums, generous=generous,
        harsh=harsh, scope_note=scope_note, glance=glance, profile=profile, books=books,
        films=films, shows=shows, weeks=weeks, is_partial=is_partial, trend=trend,
    )  # fmt: skip


def _read_page_at(path, generation: int, profile_id: str, now, store):
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise profiles.ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        return generation, profile_id, read_page(conn, now, profile_id, store)
    finally:
        conn.close()


class DashboardPage(LazyPage, QWidget):
    sync_started = Signal()
    sync_finished = Signal(dict)
    recs_updated = Signal()
    status_changed = Signal(str, str, str)  # short line, dot state, details (the sidebar)
    open_page = Signal(str)  # a page name, from a card's link

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.worker: SyncWorker | None = None
        self.read_worker: CallWorker | None = None  # the page's numbers being read
        self._generation = 0  # moves on whenever a read answers for an older request
        self.outcome: bool | None = None  # how the last sync in this session went
        self.is_blocked = lambda: False  # the main window points this at "are recs refreshing?"
        self.wide: bool | None = None
        self.page_width = 0
        self.has_data = True
        self.cards_on = set(settings.DASHBOARD_CARDS)  # the profile's "Dashboard cards"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(self.scroll)
        body = QWidget()
        self.scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(*theme.PAGE_MARGINS)
        layout.setSpacing(theme.PAGE_SPACING)

        top = QHBoxLayout()
        self.title = page_title("Dashboard")
        top.addWidget(self.title)
        top.addStretch()
        # One button for everything; its arrow lists each connected source.
        self.sync_button = QToolButton()
        self.sync_button.setObjectName("SyncButton")
        self.sync_button.setText("Sync everything")
        self.sync_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.sync_button.clicked.connect(lambda: self.start_sync("all"))
        self.sync_menu = QMenu(self.sync_button)
        self.sync_menu.aboutToShow.connect(motion.menu_effects)
        self.sync_menu.setToolTipsVisible(True)
        self.sync_button.setMenu(self.sync_menu)
        top.addWidget(self.sync_button)
        layout.addLayout(top)

        self.strip = SyncStrip()
        self.progress = self.strip.progress
        self.log = self.strip.log
        layout.addWidget(self.strip)

        # On the status line, not a row of its own: a full library at 2560 x 1380 has
        # about 15 px to spare, and a row of its own (52 px) made the page scroll. A
        # narrow window moves them under the status instead (SyncStrip._reflow).
        self.strip.attach_log(body)  # the log floats over the cards, not between them
        self.banner = Banner()
        self.strip.add_notice(self.banner)
        self.past = PastRecaps()
        self.strip.add_notice(self.past)

        self.welcome = GettingStarted()
        self.welcome.open_settings.connect(lambda: self.open_page.emit("Settings"))
        self.welcome.sync_all.connect(lambda: self.start_sync("all"))
        layout.addWidget(self.welcome, 1)

        self.crowd = CrowdCard()

        self.scores = Card()
        self.scores.body.addWidget(card_title("Your scores, 1 to 10"))
        self.score_chart = BarChart(theme.LILAC, empty_text="No scores yet", value_labels=True)
        self.score_chart.setMinimumHeight(80)
        self.score_chart.set_clickable(True)
        self.score_chart.set_chart_title("Your scores, 1 to 10")
        self.score_chart.index_clicked.connect(self._open_score)
        self.scores.body.addWidget(self.score_chart, 1)

        self.airing = AiringCard(ctx)
        self.airing_shown = False
        self.month = MonthCard(ctx)
        self.month.open_recap.connect(lambda: self.open_page.emit(RECAP_NAME))
        self.month.picked.connect(self._open_pick)

        self.recent = Shelf(ctx, "Recently finished", POSTER, theme.LILAC)
        self.repeat = Shelf(
            ctx, f"On repeat, last {overview.ON_REPEAT_DAYS} days", COVER, theme.CORAL, 2
        )
        self.weeks = Card()
        self.weeks.body.addWidget(card_title("Plays per week"))
        self.week_chart = AreaChart(theme.CORAL, min_step=WEEKS_MIN_STEP)
        self.week_chart.setMinimumHeight(110)
        self.week_keys: list[str] = []  # the Sunday or Monday each point is, for a click
        self.week_chart.set_clickable(True)
        self.week_chart.set_chart_title("Plays per week")
        self.week_chart.index_clicked.connect(self._open_week)
        self.weeks.body.addWidget(self.week_chart, 1)
        # My average score by year for each medium, on one 1 to 10 scale.
        self.trend = Card()
        self.trend.body.addWidget(card_title("Taste over time"))
        # Three lines: at 1920 wide the card is a third of the page, and two cut the note off.
        self.trend_note = ElidedLabel(TREND_NOTE, role="muted", lines=3)
        self.trend.body.addWidget(self.trend_note)
        self.trend_chart = TrendChart()
        self.trend_chart.setMinimumHeight(110)
        self.trend_chart.set_clickable(True)
        self.trend_chart.set_chart_title("Taste over time")
        self.trend_chart.index_clicked.connect(self._open_trend)
        self.trend.body.addWidget(self.trend_chart, 1)
        self.genres = GenreCard(fit=True, clickable=True)
        self.genres.picked.connect(self._open_genre)
        # Books, films, and TV join the grid once they have data (a row of two when wide).
        self.books = Shelf(ctx, "Recently read", POSTER, theme.AMBER, 2)
        self.films = Shelf(ctx, "Films you rated lately", POSTER, theme.TEAL, 2)
        self.tv = Shelf(ctx, "TV you rated lately", POSTER, theme.TEAL, 2)
        self.extra = [self.books, self.films, self.tv]
        self.extra_shown: list[Shelf] = []
        # Across the top once there's enough to say something (taste.persona).
        self.taste = TasteCard()
        self.taste_shown = False

        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(theme.GAP)
        self.grid.setVerticalSpacing(theme.GAP)
        for column in range(COLUMNS):
            self.grid.setColumnStretch(column, 1)
        self.cards = [
            self.crowd,
            self.scores,
            self.month,
            self.airing,
            self.recent,
            self.repeat,
            self.weeks,
            self.trend,
            self.genres,
        ]
        # The "Dashboard cards" setting's keys, and the card each one names.
        self.keyed = {
            "crowd": self.crowd,
            "scores": self.scores,
            "month": self.month,
            "airing": self.airing,
            "recent": self.recent,
            "repeat": self.repeat,
            "weeks": self.weeks,
            "trend": self.trend,
            "genres": self.genres,
            "books": self.books,
            "films": self.films,
            "tv": self.tv,
        }
        layout.addLayout(self.grid, 1)
        self._arrange(wide=False)
        self.scroll.viewport_resized.connect(self._on_width)

    # -- what is behind a bar ----------------------------------------------

    def _open_score(self, index: int) -> None:
        query = partial(overview.shows_scored, score=index + 1)
        open_details(self.ctx, self.window(), self.profile_id, query, "anime")

    def _open_week(self, index: int) -> None:
        if index < len(self.week_keys):
            query = partial(musicstats.plays_in_period, period="week", key=self.week_keys[index])
            open_details(self.ctx, self.window(), self.profile_id, query, "music")

    def _open_trend(self, index: int) -> None:
        kind, year = self.trend_chart.point_key(index)
        query = partial(overview.rated_in_year, kind=kind, year=year)
        open_details(self.ctx, self.window(), self.profile_id, query, kind)

    def _open_genre(self, genre: str) -> None:
        query = partial(animestats.shows_in_genre, genre=genre)
        open_details(self.ctx, self.window(), self.profile_id, query, "anime")

    def _open_pick(self, hit) -> None:
        open_item(self.ctx, self.window(), self.profile_id, hit)

    # -- layout -------------------------------------------------------------

    def _arrange(self, wide: bool, force: bool = False) -> None:
        """Place the cards. Wide: three across with the genres down the right side.
        Narrow: two across. Rows share the height: picture rows get more of it. Shelves
        for books, films, and TV go below, side by side when wide.

        Cards the profile hides (the "Dashboard cards" setting) drop out, and the ones
        left in a row widen to share it; a row with nothing left goes."""
        if wide == self.wide and not force:
            return
        self.wide = wide
        for card in [self.taste, *self.cards, *self.extra]:
            self.grid.removeWidget(card)
        side = self.genres if wide and "genres" in self.cards_on else None
        if wide:
            rows = [
                (
                    # This month's four bold tiles need about 600 px to sit in one row
                    # (MonthCard.TILE_MIN); two rows of two would make the page scroll.
                    [(self.crowd, 3), (self.scores, 2), (self.month, 5), (self.airing, 2)]
                    if self.airing_shown
                    else [(self.crowd, 4), (self.scores, 3), (self.month, 5)],
                    2,
                    COLUMNS,
                ),
                ([(self.recent, 8)], 3, COLUMNS - 4 if side else COLUMNS),
                (
                    [(self.repeat, 3), (self.weeks, 2), (self.trend, 3)],
                    3,
                    COLUMNS - 4 if side else COLUMNS,
                ),
            ]
        else:
            rows = [
                ([(self.crowd, 6), (self.scores, 6)], 2, COLUMNS),
                (
                    # This month's five numbers need about 530 px: 7 of 12 columns keeps
                    # them from pushing the page wider than an 1180 px window (2.5).
                    [(self.month, 7), (self.airing, 5)]
                    if self.airing_shown
                    else [(self.month, 7), (self.weeks, 5)],
                    2,
                    COLUMNS,
                ),
                ([(self.recent, 12)], 3, COLUMNS),
                ([(self.repeat, 6), (self.genres, 6)], 3, COLUMNS),
            ]
            if self.airing_shown:
                rows.append(([(self.weeks, 6), (self.trend, 6)], 2, COLUMNS))
            else:
                rows.append(([(self.trend, 12)], 2, COLUMNS))
        if self.taste_shown:
            # Its own height, no more: on a big screen its six traits fit one line, and a
            # share of the spare height left an empty band under them.
            rows.insert(0, ([(self.taste, COLUMNS)], 0, COLUMNS))
        # Wide: books, films, and TV side by side in one row, so a full screen fits
        # everything without scrolling. Narrow: one to a row.
        extras = [(shelf, 1) for shelf in self.extra_shown]
        if extras:
            groups = [extras] if wide else [[e] for e in extras]
            rows += [(group, 3, COLUMNS) for group in groups]
        places, stretches = [], []
        side_rows = []
        for cards, stretch, width in rows:
            cards = [(c, span) for c, span in cards if self._card_on(c)]
            if not cards:
                continue
            row = len(stretches)
            if width < COLUMNS:
                side_rows.append(row)
            total = sum(span for _, span in cards)
            column = 0
            for i, (card, span) in enumerate(cards):
                # Each widens by the same share; the last takes what rounding leaves.
                share = width - column if i == len(cards) - 1 else round(span * width / total)
                places.append((card, row, column, 1, share))
                column += share
            stretches.append(stretch)
        if side is not None:
            if side_rows:
                places.append((side, side_rows[0], COLUMNS - 4, len(side_rows), 4))
            else:  # nothing beside it: a row of its own
                places.append((side, len(stretches), 0, 1, COLUMNS))
                stretches.append(3)
        for card, row, column, row_span, columns in places:
            self.grid.addWidget(card, row, column, row_span, columns)
        for row in range(self.grid.rowCount()):
            self.grid.setRowStretch(row, stretches[row] if row < len(stretches) else 0)

    def _card_on(self, card: QWidget) -> bool:
        """Whether the profile's "Dashboard cards" setting shows this card. Your taste
        is already left out when hidden (taste_shown)."""
        if card is self.airing and not self.airing_shown:
            return False
        return card is self.taste or any(
            card is shown and key in self.cards_on for key, shown in self.keyed.items()
        )

    def _on_width(self, width: int) -> None:
        self.page_width = width
        self._arrange(width >= WIDE)
        self.taste.set_columns(self._trait_columns())

    def _trait_columns(self) -> int:
        """The most traits to a line: a chip needs about TRAIT_MIN px, never fewer than
        three across, and six fit one line from 2100 px. TasteCard shares the
        traits out evenly over the lines, so no line is left with an empty slot."""
        return max(3, min(6, self.page_width // TRAIT_MIN))

    def show_cards(self, has_data: bool) -> None:
        self.has_data = has_data
        self.welcome.setVisible(not has_data)
        self.taste.setVisible(has_data and self.taste_shown)
        for card in self.cards:
            card.setVisible(has_data and self._card_on(card))
        for shelf in self.extra:
            shelf.setVisible(has_data and shelf in self.extra_shown)

    # -- data ---------------------------------------------------------------

    def set_profile(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        self.outcome = None
        self.strip.clear()
        self.banner.setVisible(False)
        self.past.hide_notice()
        self.refresh()

    @profile_guard
    def refresh(self) -> None:
        """Read and draw now, on this thread (a profile switch, and what tests call)."""
        if not self.profile_id:
            return
        self._generation += 1  # an answer still on its way is older than this
        now = self.ctx.now()
        conn = self.ctx.connect(self.profile_id)
        try:
            data = read_page(conn, now, self.profile_id, self.ctx.store)
        finally:
            conn.close()
        self._apply(data, now)

    def refresh_async(self) -> CallWorker | None:
        """Read on a worker thread and draw when it arrives: the page keeps showing what it
        last drew meanwhile (the queries took about 0.2 s here, with the page frozen)."""
        if not self.profile_id:
            return None
        if not self.ctx.may_start_job(self.profile_id):
            return None
        self._generation += 1
        path = profiles.db_path(self.profile_id)  # resolved here, on the UI thread
        now = self.ctx.now()
        worker = CallWorker(
            partial(_read_page_at, path, self._generation, self.profile_id, now, self.ctx.store)
        )
        worker.profile_id = self.profile_id  # deleting the profile waits for it
        worker.done.connect(self._page_read)  # a bound method: Qt drops it with the window
        worker.now = now
        self.read_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _page_read(self, result, error: str) -> None:
        worker = self.sender()
        if error or result is None:
            # The page keeps what it shows; the next refresh tries again. A profile whose
            # file went is for the window to deal with.
            gone = self.profile_id and not profiles.exists(self.profile_id)
            if gone and self.ctx.on_profile_gone is not None:
                self.ctx.on_profile_gone(self.profile_id)
            return
        generation, profile_id, data = result
        if generation != self._generation or profile_id != self.profile_id:
            return  # a newer read, or another profile's
        try:
            self._apply(data, worker.now)
        except profiles.ProfileError:
            if self.ctx.on_profile_gone is not None:
                self.ctx.on_profile_gone(self.profile_id)

    def _apply(self, data, now) -> None:
        d = data
        cfg, entries, scored, plays = d.cfg, d.entries, d.scored, d.plays
        summary, crowd, sources, interrupted = d.summary, d.crowd, d.sources, d.interrupted
        distribution, broadcasts, finished, albums = (
            d.distribution,
            d.broadcasts,
            d.finished,
            d.albums,
        )
        generous, harsh, scope_note, glance = d.generous, d.harsh, d.scope_note, d.glance
        profile, books, films, shows = d.profile, d.books, d.films, d.shows
        weeks, is_partial, trend = d.weeks, d.is_partial, d.trend
        self._fill_sync_menu([s for s in sources if s.connected])
        cards_on = set(cfg["dashboard_cards"].split(","))
        shown = [
            shelf
            for shelf, items, key in (
                (self.books, books, "books"), (self.films, films, "films"), (self.tv, shows, "tv")
            )
            if items and key in cards_on
        ]  # fmt: skip
        taste = profile is not None and "taste" in cards_on
        airing_shown = bool(broadcasts) and "airing" in cards_on
        if (
            shown != self.extra_shown
            or taste != self.taste_shown
            or cards_on != self.cards_on
            or airing_shown != self.airing_shown
        ):
            self.airing_shown = airing_shown
            self.extra_shown = shown
            self.taste_shown = taste
            self.cards_on = cards_on
            self._arrange(bool(self.wide), force=True)
        self.airing.set_shows(broadcasts if airing_shown else [])
        self.taste.set_persona(profile, self._trait_columns())
        self.show_cards(bool(entries or plays or books or films or shows))
        self.books.set_items(
            [(b.cover_url, b.title, book_caption(b), f"{b.title}\n{b.author}") for b in books],
            "",
        )
        self.films.set_items([(f.poster_url, f.title, rated_caption(f), "") for f in films], "")
        self.tv.set_items([(f.poster_url, f.title, rated_caption(f), "") for f in shows], "")
        self.crowd.set_numbers(crowd)
        if any(distribution):
            self.score_chart.set_data(
                distribution,
                [str(s) for s in range(1, 11)],
                tips=[
                    f"{s}: {n} {'show' if n == 1 else 'shows'}"
                    for s, n in enumerate(distribution, 1)
                ],
            )
        else:
            self.score_chart.set_data([], [])  # draws "No scores yet"
        self.month.set_glance(glance)
        self.trend_chart.set_lines(trend)
        series = weeks["week"]
        self.week_keys = [key for key, _ in series]
        names = [charts.period_label("week", key) for key, _ in series]
        self.week_chart.set_data(
            [n for _, n in series],
            [axis for axis, _ in names],
            partial_last=is_partial["week"],
            tips=[
                f"{hover}: {n:,} {'play' if n == 1 else 'plays'}"
                for (_, hover), (_, n) in zip(names, series, strict=True)
            ],
        )

        self.recent.set_items(
            [(s.poster_url, s.title, finished_caption(s), finished_tip(s)) for s in finished],
            "Sync MyAnimeList, and the shows you finish show up here."
            if not entries
            else "No finished shows on your list yet.",
        )
        self.repeat.set_items(
            [(a.cover_url, a.title, f"{a.artist}\n{a.plays:,} plays", "") for a in albums],
            "Sync Last.fm to see the albums you've played most lately."
            if not plays
            else f"No album plays on Last.fm in the last {overview.ON_REPEAT_DAYS} days.",
        )
        self.repeat.setToolTip(
            plain_tip(SCOPE_TIP.format(days=overview.ON_REPEAT_DAYS, note=scope_note))
        )
        self.genres.set_genres(
            generous,
            harsh,
            "Sync MyAnimeList to see which genres you rate above or below the crowd."
            if not scored
            else f"No genre has {cfg['genre_min_sample']} scored shows yet. The genre minimum "
            "sample in Settings sets how many it takes.",
            usual=summary["avg_diff"] + 0.0 if summary and summary["shows_scored"] else None,
        )

        if not self.is_syncing():
            self._show_status(sources, cfg["timezone"], interrupted, now)

    @profile_guard
    def refresh_status(self) -> None:
        """Only the sync menu and status line (a key, username, or account changed), not
        the whole page: that took about 0.3 s on a full library."""
        if not self.profile_id or self.is_syncing():
            return
        now = self.ctx.now()
        conn = self.ctx.connect(self.profile_id)
        try:
            sources = source_status.load(conn, self.profile_id, self.ctx.store)
            tz_name = settings.get(conn, "timezone")
            interrupted = conn.execute(
                "SELECT COUNT(*) FROM sync_lastfm_windows WHERE status = 'open'"
            ).fetchone()[0]
        finally:
            conn.close()
        self._fill_sync_menu([s for s in sources if s.connected])
        self._show_status(sources, tz_name, interrupted, now)

    def lazy_refresh(self) -> None:  # LazyPage: after a sync, when it is the page in front
        self.refresh()

    def refresh_in_front(self) -> None:  # LazyPage: after a sync, or stale and just shown
        if self.refresh_async() is None:
            self.refresh()

    def while_hidden(self) -> None:
        self.refresh_status()  # the sidebar's last-sync line stays current

    def _show_status(self, sources, tz_name: str, interrupted: int, now) -> None:
        line = source_status.synced_line(sources, tz_name, now)
        notes = []
        if self.outcome is False:
            notes.append("The last sync had problems. Show log says what happened.")
        if interrupted:
            notes.append("A Last.fm sync was interrupted; the next one resumes it.")
        text = " ".join([*notes[:1], line.text, *notes[1:]])
        self.strip.text.setText(text)
        self.strip.text.setToolTip(plain_tip(line.tip))
        details = "\n".join([*notes, line.tip])  # each source's own time, on hover
        latest = line.latest
        if self.outcome is False:
            short, state = "Last sync had problems", "error"
        elif latest:
            short = f"Synced {local_time.describe(latest, tz_name, now)}"
            state = "ok"
        else:
            short, state = "Not synced yet", "idle"
        self.status_changed.emit(short, state, details)

    # -- syncing ------------------------------------------------------------

    def is_syncing(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def set_blocked(self, blocked: bool) -> None:
        self.sync_button.setEnabled(not blocked and not self.is_syncing())
        self.sync_button.setToolTip("Wait for the recommendations to finish." if blocked else "")

    def _fill_sync_menu(self, connected: list[source_status.SourceStatus]) -> None:
        """The arrow's menu: quick or full, then each connected source, or the way to
        Settings. The button itself is a full sync."""
        self.sync_menu.clear()
        if connected:
            quick = self.sync_menu.addAction("Quick sync (new and changed)")
            quick.setToolTip(
                "Ratings, plays, and lists only. Details already saved aren't refreshed, "
                "and suggestions are recomputed from what's saved."
            )
            quick.triggered.connect(self._quick_sync)
            full = self.sync_menu.addAction("Full sync (refresh details)")
            full.triggered.connect(lambda: self.start_sync("all"))
            self.sync_menu.addSeparator()
        for status in connected:
            action = self.sync_menu.addAction(theme.source_dot(status.source), status.label)
            action.triggered.connect(lambda _=False, s=status.source: self.start_sync(s))
        if not connected:
            action = self.sync_menu.addAction("Add your sources in Settings")
            action.triggered.connect(lambda: self.open_page.emit("Settings"))

    def _quick_sync(self) -> None:
        self.start_sync("all", quick=True)

    def start_sync(self, source: str, quick: bool = False) -> None:
        if not self.profile_id or self.is_syncing() or self.is_blocked():
            return
        if not self.ctx.may_start_job(self.profile_id):
            return  # closing (a sign-in that finished late asked for this), or gone
        self.strip.start()
        self.sync_button.setEnabled(False)
        self.worker = SyncWorker(
            self.profile_id,
            source,
            self.ctx.store,
            self.ctx.client_factory,
            self.ctx.sync_kwargs,
            self.ctx.recs_kwargs,
            quick=quick,
        )
        self.worker.recs_updated.connect(self.recs_updated)
        self.worker.message.connect(self.strip.message)
        self.worker.done.connect(self._on_done)
        self.worker.start()
        self.sync_started.emit()
        self.status_changed.emit("Syncing…", "running", "")

    def _on_done(self, results: dict) -> None:
        # Wait on the worker that sent this, not whichever is newest: a sync started in
        # between would otherwise freeze the window until it ended.
        sender = self.sender()
        worker = sender if sender is not None else self.worker
        worker.wait()
        if worker is not self.worker:
            return  # a newer sync is running: it says when it's done
        self.sync_button.setEnabled(not self.is_blocked())
        # A step that failed (track lengths, artist photos) counts too: the log says what.
        summary = list(getattr(worker, "summary", []))
        problems = getattr(getattr(worker, "report", None), "problems", [])
        self.outcome = bool(results) and all(results.values()) and not problems
        self.strip.finish(self.outcome, summary)
        self.refresh_later()  # a Sync now from Settings: the rest when the Dashboard shows
        self.sync_finished.emit(results)
