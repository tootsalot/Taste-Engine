"""The Music report page: my Last.fm plays for all time or one year.

The same skeleton as the other report pages: a span switch, six tiles, the albums I
played most beside plays over time, three charts, then the artists I keep coming back
to. Numbers from taste.musicstats (Qt-free). The capture scope is always on the
page: Last.fm plays are a sample of my listening, never all of it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QWidget

from taste import charts, db, local_time, musicstats, profiles, settings
from taste.desktop import motion, theme
from taste.desktop.books_view import CoverWall, PersonCard, SpanBar, WallItem
from taste.desktop.cards import RankList, StatRow, chart_card
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.details_dialog import open_details
from taste.desktop.plots import AreaChart, BarChart, CalendarChart
from taste.desktop.rec_check import check_card
from taste.desktop.widgets import Segmented, label
from taste.desktop.workers import CallWorker
from taste.musicstats import MusicStats

COVER = QSize(100, 100)
ARTIST_COVER = QSize(56, 56)
PEOPLE_COLUMNS = 3
PERIOD_NAMES = {"week": "Week", "month": "Month", "year": "Year"}
PLAYS_MIN_STEP = 18  # pixels between periods; closer than this and the curve gets busy


def hour_name(hour: int | None) -> str:
    if hour is None:
        return "-"
    return local_time.hour_text(hour)


def album_item(album: str, artist: str, plays: int, cover: str | None) -> WallItem:
    return WallItem(
        album, cover, f"{album}\n{artist}\n{plays:,} {'play' if plays == 1 else 'plays'}",
        f"{plays:,}",
    )  # fmt: skip


def load_view(
    conn: sqlite3.Connection, span: str | None, now: datetime | None = None
) -> tuple[str, list[str], MusicStats, musicstats.Calendar]:
    """The span the page shows (None: what "Report pages open on" says), its years, its
    numbers, and the year's calendar (one more read of that year's plays). The page's own
    refresh and the preload both come here."""
    years = musicstats.years(conn)
    if span is None:
        latest = settings.get(conn, "report_span") == "year" and years
        span = years[0] if latest else "all"
    if span != "all" and span not in years:
        span = "all"
    stats = musicstats.load(conn, span, years)
    return span, years, stats, musicstats.calendar(conn, musicstats.calendar_year(span, years), now)


@dataclass
class Preloaded:
    """A first view built in the background, and what it was built for."""

    generation: int
    profile_id: str
    asked_span: str | None  # the page's span when it was asked for
    span: str
    years: list[str]
    stats: MusicStats
    calendar: musicstats.Calendar


def _preload(
    path: Path, generation: int, profile_id: str, span: str | None, now: datetime
) -> Preloaded | None:
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        return None
    conn = db.connect(path, setup=False)
    try:
        return Preloaded(generation, profile_id, span, *load_view(conn, span, now))
    finally:
        conn.close()


@dataclass
class SpanLoaded:
    """One span's numbers, built in the background after a click on the span switch."""

    generation: int
    profile_id: str
    stats: MusicStats | None  # None: the profile was deleted, or loading failed
    calendar: musicstats.Calendar | None = None


def _load_span(
    path: Path, generation: int, profile_id: str, span: str, years: list[str] | None, now: datetime
) -> SpanLoaded:
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        return SpanLoaded(generation, profile_id, None)
    try:
        conn = db.connect(path, setup=False)
        try:
            stats = musicstats.load(conn, span, years)
            year = musicstats.calendar_year(span, stats.years)
            return SpanLoaded(generation, profile_id, stats, musicstats.calendar(conn, year, now))
        finally:
            conn.close()
    except Exception:  # locked, damaged, or a bug: the page keeps what it shows
        return SpanLoaded(generation, profile_id, None)


class MusicView(QWidget):
    """Everything on the Music page under its title."""

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.span = "all"
        self.stats: MusicStats | None = None
        # The first view, built off the UI thread shortly after launch (preload). Anything
        # that makes a result out of date (a profile switch, a sync, a span change, or the
        # page drawing on its own) moves the generation on, and an older result is dropped.
        self.generation = 0
        self.preload_worker: CallWorker | None = None
        self.ready: Preloaded | None = None
        # A change of year loads off the UI thread too, under the same generation: a
        # second click, a sync, or a profile switch before it's in drops the result.
        self.span_worker: CallWorker | None = None

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(theme.GAP)

        top = QHBoxLayout()
        self.span_bar = SpanBar("music")
        self.span_bar.changed.connect(self.set_span)
        top.addWidget(self.span_bar)
        top.addStretch()
        # Muted on the right, like every other page's note (it was coral, on the left).
        self.scope = label("", role="muted", wrap=True)
        self.scope.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.scope, 1)
        grid.addLayout(top, 0, 0, 1, 6)

        # The first three numbers on a bold music hero tile, the other three on small
        # cards (the overhaul's mockups). `tiles` is still all six, in order.
        self.stat_row = StatRow("music")
        self.tiles = self.stat_row.tiles
        grid.addWidget(self.stat_row, 1, 0, 1, 6)

        self.wall = CoverWall(ctx, COVER, theme.CORAL, "music")
        self.wall_card = chart_card("Albums you played most", self.wall, " ")
        grid.addWidget(self.wall_card, 2, 0, 1, 4)
        # Week, month, or year: as many of the latest as fit the width.
        self.plays_chart = AreaChart(theme.CORAL, min_step=PLAYS_MIN_STEP)
        self.plays_chart.setMinimumHeight(150)
        # What the chart's points are (the Reports page sets them when it draws the series),
        # so a click can name the week, month, or year behind a point.
        self.plays_period = "month"
        self.plays_keys: list[str] = []
        self.plays_chart.set_clickable(True)
        self.plays_chart.index_clicked.connect(self._open_plays)
        self.period_switch = Segmented(list(PERIOD_NAMES.items()), accent="music")
        self.plays_card = chart_card("Plays", self.plays_chart, side=self.period_switch)
        grid.addWidget(self.plays_card, 2, 4, 1, 2)

        self.top_tracks = RankList(empty_text="No plays yet")
        self.tracks_card = chart_card("Top tracks", self.top_tracks)
        grid.addWidget(self.tracks_card, 3, 0, 1, 2)
        self.hour_chart = BarChart(theme.CORAL, scale=True)
        self.hour_chart.set_clickable(True)
        self.hour_chart.index_clicked.connect(self._open_hour)
        self.hour_card = chart_card("Plays by hour", self.hour_chart, "In your time zone.")
        grid.addWidget(self.hour_card, 3, 2, 1, 2)
        self.day_chart = BarChart(theme.CORAL, value_labels=True)
        self.day_chart.set_clickable(True)
        self.day_chart.index_clicked.connect(self._open_day)
        self.day_card = chart_card(
            "Plays by day of week", self.day_chart, "Days start at midnight, your time."
        )
        grid.addWidget(self.day_card, 3, 4, 1, 2)

        # A year of days, colored by plays. A day with plays opens them, like the charts above.
        self.calendar_chart = CalendarChart()
        self.calendar_chart.set_clickable(True)
        self.calendar_chart.index_clicked.connect(self._open_calendar_day)
        self.calendar_card = chart_card("Listening calendar", self.calendar_chart, " ")
        grid.addWidget(self.calendar_card, 4, 0, 1, 6)

        people_box = QWidget()
        self.people_grid = QGridLayout(people_box)
        self.people_grid.setContentsMargins(0, 4, 0, 0)
        self.people_grid.setSpacing(10)
        self.people = [
            PersonCard(ctx, theme.CORAL, ARTIST_COVER) for _ in range(musicstats.PEOPLE_SHOWN)
        ]
        for i, card in enumerate(self.people):
            self.people_grid.addWidget(card, i // PEOPLE_COLUMNS, i % PEOPLE_COLUMNS)
        for column in range(PEOPLE_COLUMNS):
            self.people_grid.setColumnStretch(column, 1)
        self.people_card = chart_card("Artists you keep coming back to", people_box, " ")
        grid.addWidget(self.people_card, 5, 0, 1, 6)
        self.check_card = check_card("music")
        grid.addWidget(self.check_card, 6, 0, 1, 6)

        for row, weight in enumerate((0, 0, 4, 3, 3, 2, 0)):
            grid.setRowStretch(row, weight)
        for column in range(6):
            grid.setColumnStretch(column, 1)

    # -- what is behind a bar ----------------------------------------------

    def _open(self, query) -> None:
        open_details(self.ctx, self.window(), self.profile_id, query, "music")

    def _open_plays(self, index: int) -> None:
        if index < len(self.plays_keys):
            key = self.plays_keys[index]
            self._open(partial(musicstats.plays_in_period, period=self.plays_period, key=key))

    def _open_hour(self, hour: int) -> None:
        if self.stats is not None:
            self._open(partial(musicstats.plays_at_hour, hour=hour, span=self.stats.span))

    def _open_day(self, index: int) -> None:
        if self.stats is not None and index < len(self.stats.by_weekday):
            name = self.stats.by_weekday[index][0]  # the bars follow "Weeks start on"
            day = musicstats.WEEKDAYS.index(name)
            self._open(partial(musicstats.plays_on_weekday, weekday=day, span=self.stats.span))

    def _open_calendar_day(self, index: int) -> None:
        day = self.calendar_chart.day_of(index)
        if day:
            self._open(partial(musicstats.plays_on_day, day=day))

    # -- data ---------------------------------------------------------------

    def set_profile(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        self.span = None  # "Report pages open on", once its years are known

    @profile_guard
    def refresh(self, report: charts.ReportData) -> None:
        """Redraw. `report` brings the capture scope and time zone."""
        mixed = (
            " Plays were captured under more than one scope setting." if report.mixed_scopes else ""
        )
        self.scope.setText(f"Last.fm: {report.scope_note}{mixed}")
        self.hour_card.note.setText(f"In your time zone, {report.tz_name}.")
        if not self.profile_id:
            return
        ready = self.ready
        self.drop_preload()  # one still running is older than what this draws
        if ready is not None and (ready.profile_id, ready.asked_span) == (
            self.profile_id,
            self.span,
        ):
            self.span, years, stats, found = ready.span, ready.years, ready.stats, ready.calendar
        else:
            conn = self.ctx.connect(self.profile_id)
            try:
                self.span, years, stats, found = load_view(conn, self.span, self.ctx.now())
            finally:
                conn.close()
        self.span_bar.set_years(years)
        self._show(stats, found)

    def preload(self, profile_id: str) -> CallWorker | None:
        """Build the first view on a worker thread, so opening Music doesn't wait for it.
        The span is the one the page would open on for this profile."""
        if not self.ctx.may_start_job(profile_id):
            return None
        self.drop_preload()
        path = profiles.db_path(profile_id)  # resolved here, on the UI thread
        span = self.span if profile_id == self.profile_id else None  # set_profile resets it
        worker = CallWorker(
            partial(_preload, path, self.generation, profile_id, span, self.ctx.now())
        )
        worker.done.connect(self._preloaded)
        worker.profile_id = profile_id  # deleting the profile waits for it (it holds the file)
        self.preload_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _preloaded(self, result: Preloaded | None, error: str) -> None:
        if error or result is None or result.generation != self.generation:
            return  # failed, or out of date: the page loads on its own when shown
        self.ready = result

    def drop_preload(self) -> None:
        self.generation += 1
        self.ready = None

    def set_span(self, span: str) -> CallWorker | None:
        """Load the span's numbers on a worker thread (they took 100 to 140 ms on the UI
        thread on my library) and fade them in when they arrive."""
        if not self.profile_id:
            return None
        self.drop_preload()  # also drops a year still loading from an earlier click
        self.span = span
        if not self.ctx.may_start_job(self.profile_id):
            self._show_span_on_screen()  # closing, or the profile is gone
            return None
        path = profiles.db_path(self.profile_id)  # resolved here, on the UI thread
        # The years on the switch came from the last refresh: listing them again read
        # every play, on each change of year.
        years = self.stats.years if self.stats else None
        worker = CallWorker(
            partial(_load_span, path, self.generation, self.profile_id, span, years, self.ctx.now())
        )
        worker.done.connect(self._span_loaded)
        worker.profile_id = self.profile_id  # deleting the profile waits for it
        self.span_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _show_span_on_screen(self) -> None:
        """Put the switch (and self.span) back on the numbers showing, so it never
        names a year over another span's numbers."""
        if self.stats is not None:
            self.span = self.stats.span
            self.span_bar.show_span(self.stats.span)

    def _span_loaded(self, result: SpanLoaded | None, error: str) -> None:
        if error or result is None:
            # _load_span catches every error, so this shouldn't happen; if it does, the
            # switch still mustn't name numbers that never arrived.
            self._show_span_on_screen()
            return
        if result.generation != self.generation or result.profile_id != self.profile_id:
            return  # a later click, a sync, or another profile: that draws instead
        stats = result.stats
        if stats is None:  # the profile is gone, or reading it failed
            self._show_span_on_screen()
            return
        if self.isVisible():
            motion.crossfade(self, partial(self._show, stats, result.calendar))
        else:
            self._show(stats, result.calendar)

    def _show(self, stats: MusicStats, found: musicstats.Calendar | None) -> None:
        self.show_stats(stats)
        if found is not None:
            self.show_calendar(found)

    def show_calendar(self, found: musicstats.Calendar) -> None:
        self.calendar_chart.set_calendar(found)
        self.calendar_card.note.setText(
            f"Your plays on each day of {found.year}, in your time zone. Darker is busier."
            if found.days
            else "No plays yet."
        )

    def show_stats(self, s: MusicStats) -> None:
        self.stats = s
        self.span_bar.show_span(s.span)

        def tile(value: str, caption: str, detail: str = "") -> charts.Tile:
            return charts.Tile(value, caption, "music", detail=detail)

        hours = s.hours.hours
        if hours:
            hour_tile = tile(
                f"~{hours:,.0f}", "hours of music", f"lengths known for {s.hours.coverage:.0%}"
            )
        elif s.plays and s.hours.known < 1:
            # No lengths looked up yet: how far along that is, not a dash.
            hour_tile = tile(
                f"{s.hours.coverage:.0%}", "plays with a length", "hours show once half have one"
            )
        elif s.plays:
            # Too few lengths for an estimate: what the known ones add up to, at least.
            hour_tile = tile(
                f"{s.hours.known:,.0f}+",
                "hours of music",
                f"lengths known for {s.hours.coverage:.0%} of plays",
            )
        else:
            hour_tile = tile("0", "hours of music")
        if s.new_artists is not None:
            new = tile(f"{s.new_artists:,}", "new artists", "first played this year")
        elif s.newest_year:
            year, count = s.newest_year
            new = tile(f"{count:,}", "new artists", f"first played in {year}")
        else:
            new = tile("0", "new artists")
        values = [
            tile(
                f"{s.plays:,}", "Last.fm plays", "all time" if s.span == "all" else f"in {s.span}"
            ),
            hour_tile,
            tile(
                f"{s.artists:,}", "artists", f"most: {s.people[0].name}" if s.people else ""
            ),  # fmt: skip
            new,
            tile(hour_name(s.busiest_hour), "busiest hour", "your time"),
            tile(
                s.busiest_day or "-",
                "busiest day",
                f"{s.busiest_day_share:.0%} of plays" if s.busiest_day else "",
            ),  # fmt: skip
        ]
        self.stat_row.set(values)

        self.wall.set_items([album_item(*a) for a in s.albums])
        self.wall_card.note.setText(
            "Most played first, with plays on each." if s.albums else "No album plays yet."
        )
        self.top_tracks.set_rows(
            [(track, plays) for track, _, plays in s.tracks],
            tips=[f"{track} by {artist}" for track, artist, _ in s.tracks],
        )
        hour_labels = [local_time.hour_text(h, short=True) for h in range(24)]
        self.hour_chart.set_data(s.by_hour if any(s.by_hour) else [], hour_labels, unit="plays")
        self.day_chart.set_data(
            [p for _, p in s.by_weekday] if any(p for _, p in s.by_weekday) else [],
            [d[:3] for d, _ in s.by_weekday],
            unit="plays",
        )

        for i, card in enumerate(self.people):
            artist = s.people[i] if i < len(s.people) else None
            if artist is not None:
                card.set_person(
                    artist.name,
                    f"{artist.plays:,} plays",
                    [album_item(a, artist.name, p, c) for a, p, c in artist.albums],
                    artist.months,
                    "Your plays of them each month, oldest first.",
                )
            card.setVisible(artist is not None)
        lead = s.people[0] if s.people else None
        self.people_card.note.setText(
            f"{lead.name} leads with {lead.plays:,} plays" if lead else "No plays yet"
        )
