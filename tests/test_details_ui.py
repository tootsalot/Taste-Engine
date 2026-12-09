"""Clicking a chart opens what is behind it: the signals, the keyboard path, the pop-up,
and each page's wiring. Real widgets, offscreen, made-up data."""

import threading

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from taste import details, musicstats, profiles
from taste.desktop import details_dialog, theme
from taste.desktop.cards import GenreCard
from taste.desktop.context import AppContext
from taste.desktop.details_dialog import DetailsDialog, open_details
from taste.desktop.plots import AreaChart, BarChart, LeanBar
from taste.desktop.widgets import ClickLabel
from tests.test_fill import library, pump  # noqa: F401 (the made-up library fixture)


def bar_centre(chart: BarChart, i: int) -> QPoint:
    """The middle of the i-th bar on screen."""
    rect = chart.bar_rects()[i]
    return QPoint(int(rect.center().x()), int(rect.center().y()))


@pytest.fixture
def bars(qtbot):
    chart = BarChart(theme.CORAL, scale=True)
    qtbot.addWidget(chart)
    chart.resize(480, 220)
    chart.set_data([5, 0, 9, 3], ["a", "b", "c", "d"])
    chart.show()
    qtbot.waitExposed(chart)
    return chart


# -- BarChart ----------------------------------------------------------------------


def test_a_bar_chart_is_not_clickable_until_asked(qtbot, bars):
    heard = []
    bars.index_clicked.connect(heard.append)
    qtbot.mouseClick(bars, Qt.MouseButton.LeftButton, pos=bar_centre(bars, 0))
    assert heard == []
    assert bars.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_clicking_a_bar_says_which_one(qtbot, bars):
    bars.set_clickable(True)
    heard = []
    bars.index_clicked.connect(heard.append)
    qtbot.mouseClick(bars, Qt.MouseButton.LeftButton, pos=bar_centre(bars, 2))
    qtbot.mouseClick(bars, Qt.MouseButton.LeftButton, pos=bar_centre(bars, 0))
    assert heard == [2, 0]


def test_an_empty_bar_and_the_scale_numbers_do_nothing(qtbot, bars):
    bars.set_clickable(True)
    heard = []
    bars.index_clicked.connect(heard.append)
    empty = int(bars.bar_rects()[1].center().x())
    qtbot.mouseClick(bars, Qt.MouseButton.LeftButton, pos=QPoint(empty, 100))
    qtbot.mouseClick(bars, Qt.MouseButton.LeftButton, pos=QPoint(5, 100))  # over the scale
    assert heard == []


def test_a_press_that_moves_to_another_bar_is_not_a_click(qtbot, bars):
    bars.set_clickable(True)
    heard = []
    bars.index_clicked.connect(heard.append)
    qtbot.mousePress(bars, Qt.MouseButton.LeftButton, pos=bar_centre(bars, 0))
    qtbot.mouseRelease(bars, Qt.MouseButton.LeftButton, pos=bar_centre(bars, 2))
    assert heard == []


def test_the_hand_cursor_shows_over_a_bar_you_can_click(qtbot, bars):
    bars.set_clickable(True)
    qtbot.mouseMove(bars, bar_centre(bars, 0))
    assert bars.cursor().shape() == Qt.CursorShape.PointingHandCursor
    qtbot.mouseMove(bars, QPoint(5, 100))
    assert bars.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_a_chart_showing_only_the_newest_bars_reports_the_whole_series_index(qtbot):
    chart = BarChart(theme.AMBER, min_bar=40)
    qtbot.addWidget(chart)
    chart.resize(200, 160)  # room for four 40 px bars of the ten
    chart.set_data(list(range(1, 11)), [str(n) for n in range(10)])
    chart.set_clickable(True)
    chart.show()
    qtbot.waitExposed(chart)
    first = chart.first_shown()
    assert first > 0
    heard = []
    chart.index_clicked.connect(heard.append)
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=bar_centre(chart, 0))
    assert heard == [first]


def test_the_keyboard_walks_the_bars_and_enter_opens_one(qtbot, bars):
    bars.set_clickable(True)
    assert bars.focusPolicy() == Qt.FocusPolicy.TabFocus
    heard = []
    bars.index_clicked.connect(heard.append)
    bars.setFocus(Qt.FocusReason.TabFocusReason)
    assert bars.hasFocus()
    first = bars.focus_index()
    assert first == 2  # the tallest bar, where the eye goes first
    qtbot.keyClick(bars, Qt.Key.Key_Right)
    assert bars.focus_index() == 3
    qtbot.keyClick(bars, Qt.Key.Key_Right)
    assert bars.focus_index() == 3  # the end
    qtbot.keyClick(bars, Qt.Key.Key_Left)
    qtbot.keyClick(bars, Qt.Key.Key_Left)
    assert bars.focus_index() == 0  # skips the empty bar
    qtbot.keyClick(bars, Qt.Key.Key_Return)
    qtbot.keyClick(bars, Qt.Key.Key_Space)
    qtbot.keyClick(bars, Qt.Key.Key_End)
    qtbot.keyClick(bars, Qt.Key.Key_Enter)
    assert heard == [0, 0, 3]


def test_the_focused_bar_is_marked_and_the_chart_says_how_to_use_it(qtbot, bars):
    bars.set_clickable(True)
    assert "arrow keys" in bars.accessibleName()
    before = bars.grab().toImage()
    bars.setFocus(Qt.FocusReason.TabFocusReason)
    after = bars.grab().toImage()
    assert before != after  # a ring around the chosen bar
    rect = bars.bar_rects()[bars.focus_index()]
    ring = after.pixelColor(int(rect.center().x()), int(bars._plot().top()) + 1)
    assert ring.lightness() > 200  # the text color, bright against the card


# -- AreaChart ---------------------------------------------------------------------


def test_clicking_a_point_says_which_one_and_the_keyboard_agrees(qtbot):
    chart = AreaChart(theme.CORAL, min_step=30)
    qtbot.addWidget(chart)
    chart.resize(300, 180)
    chart.set_data([3, 8, 2, 9, 4, 1, 7, 5, 6, 2], [str(n) for n in range(10)])
    chart.set_clickable(True)
    chart.show()
    qtbot.waitExposed(chart)
    first = chart.first_shown()
    assert first > 0  # only the newest fit
    heard = []
    chart.index_clicked.connect(heard.append)
    point = chart.points()[1]
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=QPoint(int(point.x()), 100))
    assert heard == [first + 1]
    qtbot.mouseMove(chart, QPoint(int(point.x()), 100))
    assert chart.cursor().shape() == Qt.CursorShape.PointingHandCursor
    qtbot.mouseMove(chart, QPoint(3, 100))  # over the scale numbers
    assert chart.cursor().shape() == Qt.CursorShape.ArrowCursor
    chart.setFocus(Qt.FocusReason.TabFocusReason)
    assert chart.focus_index() == len(chart.values) - 1  # the newest
    qtbot.keyClick(chart, Qt.Key.Key_Left)
    qtbot.keyClick(chart, Qt.Key.Key_Return)
    assert heard[-1] == len(chart.values) - 2


# -- Rows --------------------------------------------------------------------------


def test_a_lean_bar_and_a_name_can_be_clicked_and_the_name_takes_the_keyboard(qtbot):
    bar = LeanBar(3.0, 0.0, 5.0)
    qtbot.addWidget(bar)
    bar.resize(120, 16)
    bar.set_clickable(True)
    heard = []
    bar.clicked.connect(lambda: heard.append("bar"))
    qtbot.mouseClick(bar, Qt.MouseButton.LeftButton)
    assert heard == ["bar"] and bar.cursor().shape() == Qt.CursorShape.PointingHandCursor
    name = ClickLabel("Drama")
    qtbot.addWidget(name)
    name.clicked.connect(lambda: heard.append("name"))
    assert name.focusPolicy() == Qt.FocusPolicy.NoFocus  # until asked
    name.set_clickable(True)
    assert name.focusPolicy() == Qt.FocusPolicy.TabFocus
    name.show()
    qtbot.waitExposed(name)
    name.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.keyClick(name, Qt.Key.Key_Return)
    qtbot.mouseClick(name, Qt.MouseButton.LeftButton)
    assert heard == ["bar", "name", "name"]
    assert name.textFormat() == Qt.TextFormat.PlainText


def test_a_genre_row_says_which_genre_was_picked(qtbot):
    from taste.overview import GenreLean

    card = GenreCard(clickable=True)
    qtbot.addWidget(card)
    card.set_genres(
        [GenreLean("Drama", 4, 8.0, 7.5, 0.5)], [GenreLean("Comedy", 3, 6.0, 7.0, -1.0)], "none"
    )
    heard = []
    card.picked.connect(heard.append)
    names = [w for w in card.findChildren(ClickLabel) if w.text() in ("Drama", "Comedy")]
    assert len(names) == 2
    for name in names:
        qtbot.mouseClick(name, Qt.MouseButton.LeftButton)
    for bar in card.findChildren(LeanBar):
        if bar.value:
            qtbot.mouseClick(bar, Qt.MouseButton.LeftButton)
    assert sorted(heard[:2]) == ["Comedy", "Drama"] and len(heard) == 4
    quiet = GenreCard()
    qtbot.addWidget(quiet)
    quiet.set_genres([GenreLean("Drama", 4, 8.0, 7.5, 0.5)], [], "none")
    assert not quiet.findChildren(ClickLabel)


# -- The pop-up --------------------------------------------------------------------


def fake_details(**overrides):
    rows = [
        details.Row("A <b>bold</b> title", "Someone", "12 plays", None, 12),
        details.Row("Second", "Another", "3 plays", None, 3),
    ]
    found = {
        "title": "Plays in March 2026", "summary": "15 plays across 2 tracks", "rows": rows,
        "total": 15, "kind": "music", "note": "Last.fm: the standard scope.",
    }  # fmt: skip
    found.update(overrides)
    return details.Details(**found)


@pytest.fixture
def me(qtbot):
    profiles.create("me")
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(1100, 760)
    parent.show()  # a sheet opens inside its window, so the window must be up (was a pop-up)
    qtbot.waitExposed(parent)
    ctx = AppContext()
    yield ctx, parent
    ctx.shutdown()


def open_fake(ctx, parent, found, delay=None):
    gate = threading.Event()
    if delay is None:
        gate.set()

    def query(conn):
        gate.wait(10)
        return found

    dialog = open_details(ctx, parent, "me", query, "music")
    return dialog, gate


def test_the_popup_shows_placeholders_then_lists_the_rows(qtbot, me):
    ctx, parent = me
    dialog, gate = open_fake(ctx, parent, fake_details(), delay=True)
    assert dialog.isVisible() and dialog.isModal()
    # Not an empty panel saying "Loading…": the final shape, with placeholder rows.
    assert dialog.skeleton_box.isVisible() and len(dialog.skeletons) == details_dialog.SKELETONS
    assert all(piece.isVisible() for piece in dialog.skeletons)
    assert dialog.title_skeleton.isVisible() and not dialog.heading.isVisible()
    assert not dialog.rows and not dialog.rows_box.isVisible()
    assert dialog.accessibleName() == "Loading the list"
    gate.set()
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    assert dialog.heading.text() == "Plays in March 2026"
    assert dialog.heading.isVisible() and not dialog.skeleton_box.isVisible()
    assert not dialog.title_skeleton.isVisible()
    assert dialog.summary.text() == "15 plays across 2 tracks"
    assert [r.title.text() for r in dialog.rows] == ["A <b>bold</b> title", "Second"]
    assert [r.value.text() for r in dialog.rows] == ["12 plays", "3 plays"]
    assert dialog.note.text() == "Last.fm: the standard scope."
    for text in dialog.findChildren(QLabel):
        assert text.textFormat() == Qt.TextFormat.PlainText  # titles are never markup


def test_escape_closes_the_popup(qtbot, me):
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, fake_details())
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible()


def test_a_long_list_says_how_many_more_and_hidden_shows_are_counted(qtbot, me):
    ctx, parent = me
    rows = [details.Row(f"Title {i}") for i in range(3)]
    long = details.build("Shows you scored 8", "anime", rows, noun="show", hidden=2)
    long = details.Details(**{**long.__dict__, "more": 41})
    dialog, _ = open_fake(ctx, parent, long)
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    assert dialog.summary.text() == "3 shows, plus 2 not shown"
    assert dialog.more.text() == "and 41 more"
    assert dialog.more.isVisible()
    assert len(dialog.rows) == 3


def test_a_list_with_nothing_to_name_says_so(qtbot, me):
    ctx, parent = me
    empty = details.build("Shows you scored 8", "anime", [], noun="show", hidden=2)
    dialog, _ = open_fake(ctx, parent, empty)
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    assert dialog.summary.text() == "0 shows, plus 2 not shown"
    assert dialog.empty.isVisible() and not dialog.rows


def test_a_failed_read_says_so_plainly(qtbot, me):
    ctx, parent = me

    def broken(conn):
        raise RuntimeError("boom")

    dialog = open_details(ctx, parent, "me", broken, "anime")
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    assert dialog.heading.text() == "Couldn't load this list"
    assert not dialog.rows


def test_nothing_opens_while_the_app_is_closing(qtbot, me):
    ctx, parent = me
    ctx.closing = True
    assert open_details(ctx, parent, "me", lambda conn: fake_details(), "music") is None


def test_closing_the_popup_while_it_loads_leaves_no_thread_behind(qtbot, me):
    ctx, parent = me
    dialog, gate = open_fake(ctx, parent, fake_details(), delay=True)
    dialog.close()
    gate.set()
    qtbot.waitUntil(lambda: not any(t.isRunning() for t in ctx.threads), timeout=10000)
    QApplication.processEvents()


# -- Each page's wiring ------------------------------------------------------------


def current_dialog(win) -> DetailsDialog:
    found = [d for d in win.findChildren(DetailsDialog) if d.isVisible()]
    assert len(found) == 1, found
    return found[0]


def finish(qtbot, win) -> DetailsDialog:
    dialog = current_dialog(win)
    qtbot.waitUntil(lambda: dialog.loaded, timeout=20000)
    return dialog


def close_dialog(win) -> None:
    for dialog in win.findChildren(DetailsDialog):
        dialog.close()
        dialog.deleteLater()
    QApplication.processEvents()


def show_page(win, name):
    from taste.desktop.main_window import PAGES

    win.sidebar.setCurrentRow(PAGES.index(name))
    pump()


def test_music_charts_open_the_plays_behind_each_bar(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Music")
    view = win.reports.music
    stats = view.stats
    assert view.hour_chart.focusPolicy() == Qt.FocusPolicy.TabFocus
    # Plays by hour: the busiest hour, as the bar says.
    hour = max(range(24), key=lambda h: stats.by_hour[h])
    view.hour_chart.index_clicked.emit(hour)
    dialog = finish(qtbot, win)
    assert dialog.heading.text().startswith("Plays at ")
    assert f"{stats.by_hour[hour]:,} plays" in dialog.summary.text()
    assert dialog.rows and dialog.note.text().startswith("Last.fm: ")
    close_dialog(win)
    # Plays by day of week: the first bar on screen, whatever day the week starts on.
    name, on_bar = stats.by_weekday[0]
    view.day_chart.index_clicked.emit(0)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Plays on {name}s, all time"
    assert f"{on_bar:,} plays" in dialog.summary.text()
    close_dialog(win)
    # The plays chart: the newest finished period, with the bar's own number.
    series = win.reports.data.periods[win.reports.period]
    index = len(series) - 2
    view.plays_chart.index_clicked.emit(index)
    dialog = finish(qtbot, win)
    key, on_chart = series[index]
    assert f"{on_chart:,} plays" in dialog.summary.text() or on_chart == 0
    assert dialog.heading.text() == musicstats.period_title(win.reports.period, key)
    close_dialog(win)


def test_a_real_click_on_the_hour_chart_opens_its_popup(qtbot, library):  # noqa: F811
    win = library
    win.resize(1500, 900)
    show_page(win, "Music")
    view = win.reports.music
    chart = view.hour_chart
    busiest = max(range(24), key=lambda h: view.stats.by_hour[h])
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=bar_centre(chart, busiest))
    dialog = finish(qtbot, win)
    assert str(f"{view.stats.by_hour[busiest]:,}") in dialog.summary.text()
    close_dialog(win)


def test_anime_charts_open_the_shows_behind_each_bar(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Anime")
    view = win.reports.anime
    stats = view.stats
    top = max(range(10), key=lambda i: stats.scores[i])
    view.spread.index_clicked.emit(top)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you scored {top + 1}"
    assert dialog.summary.text().startswith(f"{stats.scores[top]:,} show")
    assert dialog.rows
    close_dialog(win)
    drops = win.reports.data.drops
    spot = max(range(10), key=lambda i: drops[i])
    view.drop_chart.index_clicked.emit(spot)
    dialog = finish(qtbot, win)
    assert dialog.summary.text().startswith(f"{drops[spot]:,} show")
    close_dialog(win)
    genre = win.reports.data.generous[0]
    view.genres.picked.emit(genre.genre)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you scored in {genre.genre}"
    assert dialog.summary.text().startswith(f"{genre.shows_scored:,} show")
    close_dialog(win)
    # A year: the bar and the list both follow the span.
    view.set_span(stats.years[0])  # read on a worker thread, shown when it arrives
    qtbot.waitUntil(lambda: view.stats.span == stats.years[0], timeout=5000)
    year = view.stats
    spot = max(range(10), key=lambda i: year.scores[i])
    view.spread.index_clicked.emit(spot)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you scored {spot + 1} in {year.span}"
    assert dialog.summary.text().startswith(f"{year.scores[spot]:,} show")
    close_dialog(win)


def test_the_books_year_so_far_follows_the_profiles_calendar(qtbot, library):  # noqa: F811
    """The newest year's bar is dashed as "so far" by the profile's local year, not the UTC one:
    for a few hours around New Year they differ (2026-11-28 audit). The profile is on Phoenix
    time, seven hours behind UTC."""
    from datetime import datetime, timezone

    win = library
    show_page(win, "Books")
    books = win.reports.books
    last = int(books.stats.per_year[-1][0])
    # 03:00 UTC on 1 January is still 31 December in Phoenix: last year's bar is the open one
    # when the new UTC year is `last + 1`, and not when the UTC year is already `last`.
    win.ctx.clock = lambda: datetime(last + 1, 1, 1, 3, 0, tzinfo=timezone.utc)
    books.refresh()
    assert books.stats.this_year == str(last) and books.per_year.partial_last
    win.ctx.clock = lambda: datetime(last, 1, 1, 3, 0, tzinfo=timezone.utc)
    books.refresh()
    assert books.stats.this_year == str(last - 1) and not books.per_year.partial_last
    win.ctx.clock = lambda: datetime(last, 1, 1, 8, 0, tzinfo=timezone.utc)  # 01:00 local
    books.refresh()
    assert books.stats.this_year == str(last) and books.per_year.partial_last


def test_books_and_screen_charts_open_what_is_behind_each_bar(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Books")
    books = win.reports.books
    s = books.stats
    year, on_bar = max(s.per_year, key=lambda kv: kv[1])
    books.per_year.index_clicked.emit(s.per_year.index((year, on_bar)))
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Books you finished in {year}"
    assert dialog.summary.text().startswith(f"{on_bar:,} read")
    close_dialog(win)
    stars = max(range(10), key=lambda i: s.stars[i])
    books.stars.index_clicked.emit(stars)
    dialog = finish(qtbot, win)
    assert dialog.summary.text().startswith(f"{s.stars[stars]:,} book")
    close_dialog(win)
    books.genres.picked.emit(s.genres[0].name)
    dialog = finish(qtbot, win)
    assert dialog.summary.text().startswith(f"{s.genres[0].books:,} book")
    close_dialog(win)
    show_page(win, "Films and TV")
    screen = win.reports.screen
    t = screen.stats
    top = max(range(20), key=lambda i: t.film_spread[i])
    screen.spread.index_clicked.emit(top)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Films you rated {(top + 1) / 2:g}"
    assert dialog.summary.text().startswith(f"{t.film_spread[top]:,} title")
    close_dialog(win)
    screen.kind_switch.changed.emit("tv")
    top = max(range(20), key=lambda i: t.tv_spread[i])
    screen.spread.index_clicked.emit(top)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"TV shows you rated {(top + 1) / 2:g}"
    close_dialog(win)
    decade, count = t.decades[0]
    screen.decades.index_clicked.emit(0)
    dialog = finish(qtbot, win)
    assert dialog.summary.text().startswith(f"{count:,} title")
    close_dialog(win)
    screen.genres.picked.emit(t.genres[0].name)
    dialog = finish(qtbot, win)
    assert dialog.summary.text().startswith(f"{t.genres[0].books:,} title")
    close_dialog(win)


def test_the_dashboard_charts_open_what_is_behind_each_bar(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    board = win.dashboard
    top = max(range(10), key=lambda i: board.score_chart.values[i])
    board.score_chart.index_clicked.emit(top)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you scored {top + 1}"
    assert dialog.summary.text().startswith(f"{board.score_chart.values[top]:,.0f} show")
    close_dialog(win)
    index = len(board.week_chart.values) - 2
    board.week_chart.index_clicked.emit(index)
    dialog = finish(qtbot, win)
    assert dialog.heading.text().startswith("Plays in the week of ")
    assert f"{board.week_chart.values[index]:,.0f} play" in dialog.summary.text()
    close_dialog(win)
    genre = board.genres.rows("generous")[0][0]
    board.genres.picked.emit(genre)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you scored in {genre}"
    close_dialog(win)


def test_every_clickable_chart_is_named_after_its_card_title(qtbot, library):  # noqa: F811
    """A screen reader says what a chart is, not just that it is "Chart"."""
    from taste.desktop.plots import _Clickable

    win = library
    expected = {
        "Dashboard": {
            "score_chart": "Your scores, 1 to 10",
            "week_chart": "Plays per week",
            "trend_chart": "Taste over time",
        },
    }
    show_page(win, "Dashboard")
    board = win.dashboard
    for attribute, title in expected["Dashboard"].items():
        name = getattr(board, attribute).accessibleName()
        assert name.startswith(f"{title}. "), (attribute, name)
        assert "arrow keys" in name
    views = {
        "Anime": (
            win.reports.anime,
            {"spread": "Your scores, 1 to 10", "drop_chart": "Where you drop shows"},
        ),
        "Music": (
            win.reports.music,
            {
                "plays_chart": "Plays per month",
                "hour_chart": "Plays by hour",
                "day_chart": "Plays by day of week",
                "calendar_chart": "Listening calendar",
            },
        ),
        "Books": (win.reports.books, {"per_year": "Each year", "stars": "Your stars"}),
        "Films and TV": (win.reports.screen, {"spread": "Your ratings", "decades": "Decades"}),
    }
    for page, (view, charts) in views.items():
        show_page(win, page)
        for attribute, title in charts.items():
            name = getattr(view, attribute).accessibleName()
            assert name.startswith(f"{title}. "), (page, attribute, name)
        swept = [c for c in view.findChildren(QWidget) if isinstance(c, _Clickable) and c.clickable]
        assert swept and all(
            c.chart_title and c.accessibleName().startswith(c.chart_title) for c in swept
        )
