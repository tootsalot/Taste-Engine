"""The listening calendar and Taste over time as widgets: drawing, hover, click, keyboard,
and each page's wiring. Real widgets, offscreen, made-up data."""

from datetime import date

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel

from taste import musicstats, overview, settings
from taste.desktop import theme
from taste.desktop.plots import CalendarChart, TrendChart
from tests.test_desktop import window  # noqa: F401
from tests.test_details_ui import close_dialog, finish, show_page
from tests.test_fill import library, pump  # noqa: F401 (the made-up library fixture)

DAYS = {"2026-01-05": 3, "2026-03-04": 37, "2026-03-05": 1, "2026-06-20": 12, "2026-12-31": 8}


def calendar(monday: bool = False, last: str = "2026-12-31") -> musicstats.Calendar:
    return musicstats.Calendar("2026", DAYS, "2026-01-01", last, monday)


def centre(chart, day: str) -> QPoint:
    rect = chart.cell_rect(day)
    assert rect is not None, day
    return QPoint(int(rect.center().x()), int(rect.center().y()))


def ordinal(day: str) -> int:
    return (date.fromisoformat(day) - date(2026, 1, 1)).days


@pytest.fixture
def cal(qtbot):
    chart = CalendarChart()
    qtbot.addWidget(chart)
    chart.resize(900, 190)
    chart.set_calendar(calendar())
    chart.show()
    qtbot.waitExposed(chart)
    return chart


# -- CalendarChart ----------------------------------------------------------------


def test_a_calendar_is_not_clickable_until_asked(qtbot, cal):
    heard = []
    cal.index_clicked.connect(heard.append)
    qtbot.mouseClick(cal, Qt.MouseButton.LeftButton, pos=centre(cal, "2026-03-04"))
    assert heard == [] and cal.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_clicking_a_day_with_plays_says_which_one_and_an_empty_day_does_nothing(qtbot, cal):
    cal.set_clickable(True)
    heard = []
    cal.index_clicked.connect(heard.append)
    qtbot.mouseClick(cal, Qt.MouseButton.LeftButton, pos=centre(cal, "2026-03-04"))
    qtbot.mouseClick(cal, Qt.MouseButton.LeftButton, pos=centre(cal, "2026-03-06"))  # no plays
    qtbot.mouseClick(cal, Qt.MouseButton.LeftButton, pos=QPoint(5, 100))  # over the day names
    assert heard == [ordinal("2026-03-04")]
    assert cal.day_of(heard[0]) == "2026-03-04"


def test_the_hand_cursor_shows_over_a_day_you_can_open(qtbot, cal):
    cal.set_clickable(True)
    qtbot.mouseMove(cal, centre(cal, "2026-03-04"))
    assert cal.cursor().shape() == Qt.CursorShape.PointingHandCursor
    qtbot.mouseMove(cal, centre(cal, "2026-03-06"))
    assert cal.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_hovering_a_day_says_the_date_and_its_plays(cal):
    assert cal.tip_at(centre(cal, "2026-03-04")) == "Wed, Mar 4 2026 · 37 plays"
    assert cal.tip_at(centre(cal, "2026-03-05")) == "Thu, Mar 5 2026 · 1 play"
    assert cal.tip_at(centre(cal, "2026-03-06")) == "Fri, Mar 6 2026 · no plays"
    assert cal.tip_at(QPoint(3, 3)) == ""


def test_a_busy_day_is_drawn_stronger_than_a_quiet_one_and_an_empty_day_is_a_faint_track(cal):
    image = cal.grab().toImage()

    def colour(day: str) -> QColor:
        c = centre(cal, day)
        return image.pixelColor(c.x(), c.y())

    empty = colour("2026-03-06")
    assert empty.name() == QColor(theme.RAISED).name()
    quiet, busy = colour("2026-03-05"), colour("2026-03-04")
    assert busy.name() == QColor(theme.CORAL).name()  # the top level is the full coral
    assert quiet.name() not in (empty.name(), busy.name())
    assert busy.red() > busy.blue() and quiet.red() > empty.red()  # on the coral scale


def test_the_week_start_moves_the_rows(qtbot):
    sunday, monday = CalendarChart(), CalendarChart()
    for chart, first in ((sunday, False), (monday, True)):
        qtbot.addWidget(chart)
        chart.resize(900, 190)
        chart.set_calendar(calendar(first))
        chart.show()
    wed = "2026-03-04"  # a Wednesday: the fourth row from Sunday, the third from Monday
    rows = {}
    for name, chart in (("sunday", sunday), ("monday", monday)):
        step = chart.cell_rect("2026-03-05").top() - chart.cell_rect(wed).top()
        top = chart._geometry()["plot"].top()
        rows[name] = round((chart.cell_rect(wed).top() - top) / step)
    assert rows == {"sunday": 3, "monday": 2}


def test_the_current_year_stops_at_today(qtbot):
    chart = CalendarChart()
    qtbot.addWidget(chart)
    chart.resize(900, 190)
    chart.set_calendar(calendar(last="2026-06-30"))
    assert chart.cell_rect("2026-06-30") is not None
    assert chart.cell_rect("2026-07-01") is None and chart.cell_rect("2026-12-31") is None


def test_every_month_is_named_over_its_first_week_without_overlap(cal):
    labels = cal.month_labels()
    assert [text for _, text in labels] == [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
    ]  # fmt: skip
    for (a, _), (b, _) in zip(labels, labels[1:], strict=False):
        assert a.right() <= b.left()
    mar = dict((t, r) for r, t in labels)["Mar"]
    first = cal.cell_rect("2026-03-01")
    assert abs(mar.left() - first.left()) < 1


def test_the_legend_runs_from_no_plays_to_the_busiest(cal):
    swatches = cal.legend_swatches()
    assert len(swatches) == musicstats.CALENDAR_LEVELS + 1
    assert swatches[0][1].name() == QColor(theme.RAISED).name()
    assert swatches[-1][1].name() == QColor(theme.CORAL).name()
    assert all(a[0].right() <= b[0].left() for a, b in zip(swatches, swatches[1:], strict=False))


def test_the_keyboard_walks_the_days_with_plays(qtbot, cal):
    cal.set_clickable(True)
    heard = []
    cal.index_clicked.connect(heard.append)
    assert cal.focusPolicy() == Qt.FocusPolicy.TabFocus and "arrow keys" in cal.accessibleName()
    cal.setFocus(Qt.FocusReason.TabFocusReason)
    assert cal.focus_index() == ordinal("2026-12-31")  # the newest day with plays
    qtbot.keyClick(cal, Qt.Key.Key_Up)  # the day with plays before it
    assert cal.focus_index() == ordinal("2026-06-20")
    qtbot.keyClick(cal, Qt.Key.Key_Left)  # a week or more back
    assert cal.focus_index() == ordinal("2026-03-05")
    qtbot.keyClick(cal, Qt.Key.Key_Down)
    assert cal.focus_index() == ordinal("2026-06-20")
    qtbot.keyClick(cal, Qt.Key.Key_Right)
    assert cal.focus_index() == ordinal("2026-12-31")
    qtbot.keyClick(cal, Qt.Key.Key_Home)
    assert cal.focus_index() == ordinal("2026-01-05")
    qtbot.keyClick(cal, Qt.Key.Key_Return)
    qtbot.keyClick(cal, Qt.Key.Key_End)
    qtbot.keyClick(cal, Qt.Key.Key_Space)
    assert heard == [ordinal("2026-01-05"), ordinal("2026-12-31")]


def test_the_focused_day_is_ringed(cal):
    cal.set_clickable(True)
    before = cal.grab().toImage()
    cal.setFocus(Qt.FocusReason.TabFocusReason)
    after = cal.grab().toImage()
    assert before != after


def test_a_calendar_with_no_plays_says_so_and_cannot_be_clicked(qtbot):
    chart = CalendarChart(empty_text="No plays yet")
    qtbot.addWidget(chart)
    chart.resize(600, 160)
    chart.set_clickable(True)
    chart.set_calendar(musicstats.Calendar(None, {}, "", "", False))
    chart.show()
    assert chart._selectable() == [] and chart.cell_rect("2026-03-04") is None
    chart.grab()  # paints without a calendar


def test_the_calendar_describes_itself_to_a_screen_reader(cal):
    text = cal.accessibleDescription()
    assert "2026" in text and "61 plays" in text and "Mar 4" in text


# -- TrendChart -------------------------------------------------------------------

LINES = [
    overview.TrendLine(
        "anime",
        "Anime",
        [
            overview.TrendPoint("2023", 7.0, 9),
            overview.TrendPoint("2024", 7.5, 12),
            overview.TrendPoint("2026", 8.0, 6),
        ],
    ),  # fmt: skip
    overview.TrendLine(
        "books",
        "Books",
        [overview.TrendPoint("2024", 8.0, 5), overview.TrendPoint("2025", 9.0, 6)],
    ),
]


@pytest.fixture
def trend(qtbot):
    chart = TrendChart()
    qtbot.addWidget(chart)
    chart.resize(520, 260)
    chart.set_lines(LINES)
    chart.show()
    qtbot.waitExposed(chart)
    return chart


def where(chart, kind: str, year: str) -> QPoint:
    for i in range(len(chart.points())):
        if chart.point_key(i) == (kind, year):
            p = chart.points()[i]
            return QPoint(int(p.x()), int(p.y()))
    raise AssertionError((kind, year))


def test_points_sit_by_year_and_a_higher_score_sits_higher(trend):
    a23, a24, a26 = (where(trend, "anime", y) for y in ("2023", "2024", "2026"))
    assert a23.x() < a24.x() < a26.x()
    assert a23.y() > a24.y() > a26.y()
    # 2025 has no point, but its place on the axis is kept: 2026 is two steps from 2024.
    assert abs((a26.x() - a24.x()) - 2 * (a24.x() - a23.x())) <= 2  # pixels round
    assert where(trend, "books", "2024").x() == a24.x()  # the same year lines up across lines
    assert where(trend, "books", "2024").y() < a24.y()  # 8.0 is above 7.5


def test_each_line_is_drawn_in_its_media_color(trend):
    image = trend.grab().toImage()
    for kind, color in (("anime", theme.LILAC), ("books", theme.AMBER)):
        p = where(trend, kind, "2024")
        assert image.pixelColor(p.x(), p.y()).name() == QColor(color).name()


def test_hovering_a_year_names_every_line_with_its_average_and_count(trend):
    text = trend.tip_at(where(trend, "anime", "2024").x())
    assert text == "2024\nAnime 7.5 · 12 rated\nBooks 8 · 5 rated"
    assert trend.tip_at(where(trend, "anime", "2023").x()) == "2023\nAnime 7 · 9 rated"
    assert trend.tip_at(3) == ""  # over the scale numbers


def test_clicking_a_point_says_which_line_and_year(qtbot, trend):
    heard = []
    trend.index_clicked.connect(heard.append)
    qtbot.mouseClick(trend, Qt.MouseButton.LeftButton, pos=where(trend, "anime", "2024"))
    assert heard == []  # not clickable until a page asks
    trend.set_clickable(True)
    qtbot.mouseClick(trend, Qt.MouseButton.LeftButton, pos=where(trend, "books", "2025"))
    qtbot.mouseClick(trend, Qt.MouseButton.LeftButton, pos=where(trend, "anime", "2023"))
    qtbot.mouseClick(trend, Qt.MouseButton.LeftButton, pos=QPoint(300, 12))  # nowhere near
    assert [trend.point_key(i) for i in heard] == [("books", "2025"), ("anime", "2023")]


def test_the_keyboard_walks_along_a_line_and_between_lines(qtbot, trend):
    trend.set_clickable(True)
    heard = []
    trend.index_clicked.connect(heard.append)
    trend.setFocus(Qt.FocusReason.TabFocusReason)
    assert trend.point_key(trend.focus_index()) == ("anime", "2026")  # newest of the first line
    qtbot.keyClick(trend, Qt.Key.Key_Left)
    assert trend.point_key(trend.focus_index()) == ("anime", "2024")
    qtbot.keyClick(trend, Qt.Key.Key_Down)  # to the line below, the same year
    assert trend.point_key(trend.focus_index()) == ("books", "2024")
    qtbot.keyClick(trend, Qt.Key.Key_Right)
    assert trend.point_key(trend.focus_index()) == ("books", "2025")
    qtbot.keyClick(trend, Qt.Key.Key_Right)
    assert trend.point_key(trend.focus_index()) == ("books", "2025")  # the end of the line
    qtbot.keyClick(trend, Qt.Key.Key_Up)  # nearest year on the line above
    assert trend.point_key(trend.focus_index()) == ("anime", "2024")
    qtbot.keyClick(trend, Qt.Key.Key_Home)
    qtbot.keyClick(trend, Qt.Key.Key_Return)
    assert [trend.point_key(i) for i in heard] == [("anime", "2023")]


def test_a_trend_with_nothing_says_how_many_ratings_a_year_needs(qtbot):
    chart = TrendChart()
    qtbot.addWidget(chart)
    chart.resize(380, 200)
    chart.set_clickable(True)
    chart.set_lines([])
    chart.show()
    assert chart.points() == [] and chart._selectable() == []
    assert str(overview.MIN_RATINGS_PER_YEAR) in chart.empty_text
    chart.grab()


def test_a_single_year_is_a_lone_dot_in_the_middle(qtbot):
    chart = TrendChart()
    qtbot.addWidget(chart)
    chart.resize(400, 200)
    chart.set_lines(
        [overview.TrendLine("screen", "Films and TV", [overview.TrendPoint("2026", 6.5, 7)])]
    )
    chart.show()
    (point,) = chart.points()
    assert abs(point.x() - chart.width() / 2) < chart.width() * 0.2
    assert (
        chart.grab().toImage().pixelColor(int(point.x()), int(point.y())).name()
        == QColor(theme.TEAL).name()
    )


# -- The pages ---------------------------------------------------------------------


def test_the_music_page_has_a_calendar_that_opens_a_days_plays(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Music")
    view = win.reports.music
    chart = view.calendar_chart
    qtbot.waitUntil(lambda: chart.calendar is not None and bool(chart.calendar.year), timeout=20000)
    cal = chart.calendar
    assert cal.year == view.stats.years[0]  # All time shows the newest year with plays
    assert chart.focusPolicy() == Qt.FocusPolicy.TabFocus
    busiest = max(cal.days, key=lambda d: (cal.days[d], d))
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=centre(chart, busiest))
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Plays on {musicstats.day_name(busiest)}"
    assert dialog.summary.text().startswith(f"{cal.days[busiest]:,} plays")  # the cell's count
    close_dialog(win)


def test_the_calendar_follows_the_years_switch(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Music")
    view = win.reports.music
    qtbot.waitUntil(lambda: view.calendar_chart.calendar is not None, timeout=20000)
    older = view.stats.years[1]
    view.set_span(older)
    qtbot.waitUntil(lambda: view.calendar_chart.calendar.year == older, timeout=20000)
    assert view.calendar_card.title.text() == "Listening calendar"
    assert older in view.calendar_card.note.text()
    assert (
        view.calendar_chart.calendar.total
        == musicstats.load(win.ctx.connect(view.profile_id), older).plays
    )


def test_the_taste_card_shows_a_line_per_medium_and_a_point_opens_its_titles(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    board = win.dashboard
    assert board.trend in board.cards and board.trend.isVisible()
    lines = board.trend_chart.lines
    assert lines and lines[0].kind == "anime"
    point = lines[0].points[-1]
    index = board.trend_chart.index_for("anime", point.year)
    board.trend_chart.index_clicked.emit(index)
    dialog = finish(qtbot, win)
    assert dialog.heading.text() == f"Shows you finished and scored in {point.year}"
    assert dialog.summary.text().startswith(f"{point.count:,} show")
    close_dialog(win)


def test_the_taste_card_can_be_hidden_and_shown(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    board = win.dashboard
    conn = win.ctx.connect(board.profile_id)
    keep = [k for k in settings.DASHBOARD_CARDS if k != "trend"]
    settings.set_value(conn, "dashboard_cards", keep)
    conn.close()
    win._after_settings_saved(["dashboard_cards"])
    pump(300)
    assert board.trend.isHidden() and board.grid.indexOf(board.trend) == -1
    conn = win.ctx.connect(board.profile_id)
    settings.set_value(conn, "dashboard_cards", list(settings.DASHBOARD_CARDS))
    conn.close()
    win._after_settings_saved(["dashboard_cards"])
    pump(300)
    assert not board.trend.isHidden() and board.grid.indexOf(board.trend) >= 0
    assert board.trend.isVisible()


def test_a_hidden_taste_card_is_not_computed(qtbot, library, monkeypatch):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    board = win.dashboard
    calls = []
    real = overview.taste_over_time
    monkeypatch.setattr(overview, "taste_over_time", lambda conn: calls.append(1) or real(conn))
    conn = win.ctx.connect(board.profile_id)
    settings.set_value(
        conn, "dashboard_cards", [k for k in settings.DASHBOARD_CARDS if k != "trend"]
    )
    conn.close()
    board.refresh()
    assert calls == []
    conn = win.ctx.connect(board.profile_id)
    settings.set_value(conn, "dashboard_cards", list(settings.DASHBOARD_CARDS))
    conn.close()
    board.refresh()
    assert calls == [1] and board.trend_chart.lines


def test_the_taste_note_says_where_films_and_tv_are_placed(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    note = win.dashboard.trend_note.text()
    assert "year I rated" in note and "TMDB keeps no watch date" in note
    assert "finished" in note


@pytest.mark.parametrize("size", [(1920, 1040), (2560, 1380)])
def test_the_taste_note_is_never_cut_off_on_a_full_hd_or_larger_window(qtbot, library, size):  # noqa: F811
    """At 1920 wide the card is a third of the page and two lines ended the note in "…"."""
    win = library
    win.resize(*size)
    show_page(win, "Dashboard")
    pump(300)
    note = win.dashboard.trend_note
    assert note.isVisible()
    shown = QLabel.text(note)  # what is on screen (ElidedLabel.text() is the whole note)
    assert "…" not in shown and shown.split() == note.text().split(), shown


def test_the_dashboard_fits_2560_by_1440_with_the_taste_card_and_it_has_room(qtbot, library):  # noqa: F811
    win = library
    win.resize(2560, 1440)
    show_page(win, "Dashboard")
    pump(300)
    board = win.dashboard
    assert board.scroll.verticalScrollBar().maximum() == 0
    assert board.trend.isVisible()
    assert board.trend.width() >= 300 and board.trend_chart.height() >= 120


def test_the_dashboard_places_the_taste_card_without_overlap_at_every_width(qtbot, library):  # noqa: F811
    win = library
    show_page(win, "Dashboard")
    board = win.dashboard
    for size in ((1180, 820), (1366, 768), (1920, 1080), (3440, 1440)):
        win.resize(*size)
        pump(250)
        rect = board.trend.geometry()
        assert board.trend.isVisible() and rect.width() > 200, size
        for other in board.cards:
            if other is not board.trend and other.isVisible():
                assert not rect.intersects(other.geometry()), (size, other)
        assert not board.scroll.horizontalScrollBar().maximum(), size


def test_the_weeks_note_names_the_day_the_setting_starts_them_on(window, qtbot):  # noqa: F811
    from tests.test_desktop import set_up_profile

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    page = window.reports
    window.show_page("Music")
    page.set_period("week")
    assert page.plays_card.note.text() == "Weeks start on Sunday, your time."
    conn = window.ctx.connect(window.current_profile())
    try:
        settings.set_value(conn, "week_start", "monday")
    finally:
        conn.close()
    page.refresh()
    page.set_period("week")
    assert page.plays_card.note.text() == "Weeks start on Monday, your time."
    page.set_period("month")
    assert page.plays_card.note.isHidden()
