"""The painted charts and small helpers in taste.desktop.widgets, offscreen."""

import contextlib

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QLabel

from taste.charts import Band
from taste.desktop.cards import GenreCard
from taste.desktop.plots import BandChart, BarChart, LeanAxis, nice_ticks
from taste.desktop.widgets import elided, elided_lines, small_font
from taste.overview import GenreLean


def lean(genre, diff):
    return GenreLean(genre, 10, 7.0 + diff, 7.0, diff)


@pytest.fixture
def font(qapp):
    f = QFont()
    f.setPixelSize(14)
    return f


def test_scale_lines_land_on_round_numbers():
    assert nice_ticks(550) == [250, 500]
    assert nice_ticks(120) == [50, 100]
    assert nice_ticks(7) == [2, 4, 6]
    assert nice_ticks(1) == [1]
    assert nice_ticks(0) == []


def test_bars_leave_room_for_their_numbers_and_the_scale(qtbot):
    chart = BarChart(value_labels=True)
    qtbot.addWidget(chart)
    chart.resize(300, 160)
    chart.set_data([5, 10], ["a", "b"])
    tallest = chart.bar_rects()[1]
    assert tallest.top() >= BarChart.VALUE_ROOM  # the count sits above it

    scaled = BarChart(scale=True)
    qtbot.addWidget(scaled)
    scaled.resize(300, 160)
    scaled.set_data([300, 550], ["a", "b"])
    assert scaled.bar_rects()[0].left() >= BarChart.SCALE_ROOM  # numbers for the lines
    scaled.set_data([12500, 30], ["a", "b"])
    room = QFontMetrics(small_font(scaled)).horizontalAdvance("10,000")
    assert scaled.bar_rects()[0].left() - 6 >= room  # a five-digit scale number isn't cut off


def test_hovering_a_bar_shows_only_that_bar(qtbot):
    chart = BarChart(scale=True)
    qtbot.addWidget(chart)
    chart.resize(300, 160)
    chart.set_data([400, 120], ["Sep 26", "Oct 26"], unit="plays", partial_last=True)
    first, last = chart.bar_rects()
    assert chart.tip_at(first.center().x()) == "Sep 26: 400 plays"
    assert chart.tip_at(last.center().x()) == "Oct 26: 120 plays so far"
    assert chart.tip_at(1) == ""  # over the scale numbers, not a bar
    assert chart.toolTip() == ""  # never one list of every bar for the whole chart


@pytest.mark.parametrize("width", [420, 120])
def test_so_far_never_overlaps_the_numbers_above_the_bars(qtbot, width):
    chart = BarChart(value_labels=True)
    qtbot.addWidget(chart)
    chart.resize(width, 160)
    chart.set_data([3, 12, 9, 4], ["2023", "2024", "2025", "2026"], partial_last=True)
    metrics = QFontMetrics(small_font(chart))
    drawn = [
        metrics.boundingRect(box.toRect(), int(align), text)
        for box, align, text in chart.top_texts()
    ]
    for i, a in enumerate(drawn):
        assert a.left() >= 0 and a.right() <= width, chart.top_texts()[i][2]
        for b in drawn[i + 1 :]:
            assert not a.intersects(b), chart.top_texts()
    last = chart.top_texts()[-1][2]
    # "so far" joins the number when the bar has room for both; the dashed bar and its
    # hover text say it otherwise.
    assert last == ("4 so far" if width == 420 else "4")


def test_counts_over_narrow_bars_shorten_instead_of_running_together(qtbot):
    from taste.desktop.plots import short_count

    assert [short_count(v) for v in (940, 2820, 2000, 28_400, 1_250_000)] == [
        "940", "2.8k", "2k", "28k", "1.2M"]  # fmt: skip
    chart = BarChart(value_labels=True)
    qtbot.addWidget(chart)
    days = [2820, 2813, 2867, 2873, 2901, 2910, 2816]
    chart.set_data(days, list("SMTWTFS"))
    chart.resize(700, 200)
    assert [t for _, _, t in chart.top_texts()][0] == "2,820"  # room for whole numbers
    chart.resize(230, 200)
    texts = chart.top_texts()
    assert [t for _, _, t in texts] == ["2.8k", "2.8k", "2.9k", "2.9k", "2.9k", "2.9k", "2.8k"]
    for (a, _, _), (b, _, _) in zip(texts, texts[1:], strict=False):
        assert a.right() < b.left()
    chart.resize(90, 200)
    assert chart.top_texts() == []  # even short ones would touch: hover names each


def test_so_far_sits_above_the_taller_bars_beside_it(qtbot):
    chart = BarChart(scale=True, min_bar=18)  # a long bar series with a week still filling
    qtbot.addWidget(chart)
    chart.resize(300, 160)
    weeks = [150, 140, 160, 120, 150, 140, 160, 120, 150, 140, 160, 40]
    chart.set_data(weeks, [str(i) for i in range(len(weeks))], partial_last=True)
    assert chart.first_shown() == 0 and chart.bar_rects()[0].width() < 24  # narrow bars
    (box, _, text), *_ = chart.top_texts()
    assert text == "so far"
    spanned = [r for r in chart.bar_rects() if r.right() >= box.left() and r.left() <= box.right()]
    assert len(spanned) > 1  # wider than its own bar
    assert box.bottom() <= min(r.top() for r in spanned)  # over the bars, not on them


def test_a_long_series_shows_as_many_recent_bars_as_fit(qtbot):
    chart = BarChart(min_bar=20)
    qtbot.addWidget(chart)
    values = list(range(1, 101))
    chart.set_data(values, [str(v) for v in values])
    chart.resize(300, 160)
    narrow = len(chart.bar_rects())
    chart.resize(900, 160)
    wide = len(chart.bar_rects())
    assert 10 <= narrow < wide < 100  # a wider window loads more of the history
    assert all(rect.width() >= 20 for rect in chart.bar_rects())
    last = chart.bar_rects()[-1]
    assert chart.tip_at(last.center().x()) == "100: 100"  # the newest bar is always shown


def test_axis_labels_never_overlap_or_run_off_the_edge(qtbot):
    chart = BarChart(min_bar=18)
    qtbot.addWidget(chart)
    values = list(range(1, 121))
    chart.set_data(values, [f"Week of {v}" for v in values])
    metrics = chart.fontMetrics()
    for width in (300, 640, 1500):
        chart.resize(width, 160)
        boxes = chart.axis_labels()
        assert len(boxes) >= 2, width
        for (box, _, text), (after, _, _) in zip(boxes, boxes[1:], strict=False):
            end = box.left() + metrics.horizontalAdvance(text)
            assert end + BarChart.LABEL_GAP <= after.left() + 0.5, (width, text)
        last, _, text = boxes[-1]
        assert last.left() + metrics.horizontalAdvance(text) <= width

    short = BarChart()
    qtbot.addWidget(short)
    short.resize(600, 160)
    short.set_data([1, 2, 3], ["Sun", "Mon", "Tue"])
    assert [text for _, _, text in short.axis_labels()] == ["Sun", "Mon", "Tue"]  # all fit


def test_bars_can_carry_their_own_hover_text(qtbot):
    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(200, 120)
    chart.set_data([1, 15], ["1", "2"], tips=["1: 1 show", "2: 15 shows"])
    assert chart.tip_at(chart.bar_rects()[1].center().x()) == "2: 15 shows"


def test_band_chart_hover_explains_the_band_under_the_mouse(qtbot):
    chart = BandChart()
    qtbot.addWidget(chart)
    chart.resize(320, 260)
    chart.set_bands(
        [Band(7.0, 7.5, 112, 6.42, (6.0, 7.0)), Band(8.5, 9.0, 2, 8.5, None)],
    )
    x, _ = chart.point(7.25, 6.42)
    assert chart.tip_at(x) == (
        "MAL 7.0 to 7.5: 112 shows. You average 6.42, and the middle half of your scores is 6 to 7."
    )
    x, _ = chart.point(8.75, 8.5)
    assert chart.tip_at(x) == "MAL 8.5 to 9.0: 2 shows. You average 8.50."


def test_genre_headings_say_what_the_numbers_show(qtbot):
    card = GenreCard()
    qtbot.addWidget(card)
    # Harsher than MAL everywhere: the "generous" end is only the closest to MAL.
    card.set_genres([lean("Music", 0.0), lean("Space", -0.1)], [lean("Sports", -2.6)], "")
    assert card.headings() == ["Closest to MAL", "Furthest below MAL"]
    card.set_genres([lean("Drama", 0.4)], [lean("Mecha", 0.1)], "")
    assert card.headings() == ["Furthest above MAL", "Lowest against MAL"]


def test_genre_scale_always_shows_mal_and_your_usual(qtbot):
    card = GenreCard()
    qtbot.addWidget(card)
    card.set_genres([lean("Drama", 0.4)], [lean("Mecha", 0.1)], "", usual=-0.8)
    assert card.scale == (-0.8, 0.4)  # the usual marker is in range, and so is zero
    assert card.usual == -0.8


def test_scale_labels_stay_inside_even_when_mal_is_at_the_edge(qtbot):
    # Every genre below MAL puts zero at the right edge; "MAL" must not be cut off.
    axis = LeanAxis(-2.6, 0.0, usual=-0.8)
    qtbot.addWidget(axis)
    axis.resize(300, 16)
    boxes = axis.label_boxes()
    assert [text for _, _, text in boxes] == ["MAL", "usual"]
    assert all(box.left() >= 0 and box.right() <= 300 for box, _, _ in boxes)
    mal_box, mal_align, _ = boxes[0]
    assert mal_align == Qt.AlignmentFlag.AlignRight  # so the text ends at the line


def test_two_columns_put_the_lists_side_by_side(qtbot):
    card = GenreCard(columns=2)
    qtbot.addWidget(card)
    card.set_genres([lean("Drama", 0.4)], [lean("Mecha", -1.0)], "", usual=-0.5)
    card.resize(800, 300)
    card.show()
    left, right = card.grids
    assert left.count() and right.count()
    assert left.geometry().right() < right.geometry().left()


def test_long_names_end_in_an_ellipsis(font):
    metrics = QFontMetrics(font)
    name = "A Boogie wit da Hoodie and Some Friends"
    short = elided(name, font, 120)
    assert short.endswith("…") and metrics.horizontalAdvance(short) <= 120
    assert elided("Sky", font, 120) == "Sky"

    two = elided_lines("That Time I Got Reincarnated as a Slime Season 3", font, 104, 2)
    lines = two.split("\n")
    assert len(lines) == 2 and lines[1].endswith("…")
    assert all(metrics.horizontalAdvance(line) <= 104 for line in lines)
    assert elided_lines("Monster", font, 104, 2) == "Monster"


@pytest.mark.parametrize("size", [12, 13, 14])
def test_a_two_line_title_never_needs_a_third_line_in_its_label(qapp, size):
    """5.0.0's first Linux run drew a Dashboard title on three lines in a two-line label at
    125% and up: the words were measured in whole pixels, the label wraps in fractions.
    Unhinted text has fractional widths on every platform, so this fails on Windows too
    with the old measuring."""
    font = QFont("Inter")
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.DemiBold)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    label = QLabel()
    label.setFont(font)
    label.setWordWrap(True)
    room = 2 * label.fontMetrics().lineSpacing()
    titles = [
        "Crimson Academy Book 2",
        "Velvet Ferry Season 2 Part 1",
        "That Time I Got Reincarnated as a Slime Season 3",
        "An Exceedingly Long Single Wordthatnevereverbreaks",
        "Hollow Parade 12",
    ]
    for width in range(60, 200, 3):
        for title in titles:
            label.setText(elided_lines(title, font, width, 2))
            assert label.heightForWidth(width) <= room, (title, width, label.text())


def test_tooltips_show_api_text_as_written():
    from taste.desktop.widgets import plain_tip

    assert plain_tip("") == ""
    assert plain_tip("<b>Example</b> & co\nline two") == (
        "<qt>&lt;b&gt;Example&lt;/b&gt; &amp; co<br>line two</qt>"
    )


def test_sparse_labels_land_on_their_own_bars(qtbot):
    from taste.desktop.plots import BarChart

    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(300, 200)
    labels = [f"{(i + 1) // 2}" if i % 2 == 1 else "" for i in range(20)]
    chart.set_data(list(range(1, 21)), labels)
    shown = [text for _, _, text in chart.axis_labels()]
    assert shown and all(shown) and shown[0] == "1"


def test_deleting_a_widget_mid_fade_warns_about_nothing(qtbot, monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer, qInstallMessageHandler
    from PySide6.QtWidgets import QWidget

    from taste.desktop import motion

    monkeypatch.setattr(motion, "override", "full")
    messages = []
    previous = qInstallMessageHandler(lambda mode, context, text: messages.append(text))
    try:
        parent = QWidget()
        qtbot.addWidget(parent)
        parent.show()
        children = [QWidget(parent) for _ in range(5)]
        for child in children:
            child.show()
        motion.fade_in(children)
        motion.fade_out(children[0], lambda: None)
        for child in children:
            child.deleteLater()
        loop = QEventLoop()
        QTimer.singleShot(500, loop.quit)
        loop.exec()
    finally:
        qInstallMessageHandler(previous)
    assert not [m for m in messages if "animation" in m]


def test_band_chart_speaks_any_crowd_and_scale(qtbot):
    chart = BandChart(crowd="Hardcover", top=5, noun="book", scores="stars")
    qtbot.addWidget(chart)
    chart.resize(320, 260)
    chart.set_bands([Band(3.75, 4.0, 9, 3.61, (3.0, 4.0)), Band(4.25, 4.5, 1, 4.5, None)])
    x, _ = chart.point(3.875, 3.61)
    assert chart.tip_at(x) == (
        "Hardcover 3.75 to 4.00: 9 books. You average 3.61, and the middle half of your "
        "stars is 3 to 4."
    )
    assert chart.y_ticks() == [1, 2, 3, 4, 5]
    chart.setMinimumHeight(140)  # as on the Books page
    chart.resize(320, 140)  # short: every other number, so they never touch
    assert chart.y_ticks() == [1, 3, 5]
    chart.resize(320, 260)
    assert chart.point(4.0, 5)[1] > chart.TOP  # 5 stars sits inside the plot, not cut off
    assert BandChart().y_ticks() == [2, 4, 6, 8, 10]


def test_checkboxes_fit_as_many_to_a_row_as_their_width_holds(qtbot):
    from taste.desktop.settings_page import ChoiceBoxes

    boxes = ChoiceBoxes(
        {"a": "TV", "b": "Movie", "c": "ONA", "d": "OVA", "e": "A much longer name"}
    )
    qtbot.addWidget(boxes)
    widths = [b.sizeHint().width() for b in boxes.boxes.values()]
    spacing = ChoiceBoxes.SPACING
    # Four across: the long name shares column 0 with TV, so column 0 is the long one.
    four = max(widths[0], widths[4]) + sum(widths[1:4]) + 3 * spacing
    assert boxes.fits(four) == 4
    assert boxes.fits(four - 1) < 4
    assert boxes.fits(1) == 1
    assert boxes.minimumSizeHint().width() == max(widths)  # one box wide, never a full row


def test_one_bar_leads_at_full_color(qtbot):
    """2.4: the highest finished bar (newest on a tie) is solid; the rest are soft."""
    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(400, 200)
    chart.set_data([1, 5, 3, 5, 2], list("abcde"))
    assert chart.lead_bar() == 3
    chart.set_data([1, 5, 3, 9], list("abcd"), partial_last=True)
    assert chart.lead_bar() == 1  # a month still filling up never leads
    chart.set_data([0, 0], ["a", "b"])
    assert chart.lead_bar() == -1


def test_bar_pills_never_round_past_half_their_height(qtbot):
    """Qt draws a square corner when the radius is more than half a side, so a short bar
    keeps its radius to half its height and a narrow one to half its width."""
    from taste.desktop.plots import pill_radius

    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(400, 160)
    chart.set_data([1, 3, 40, 100, 0], list("abcde"))
    for rect in chart.bar_rects():
        if rect.height():
            radius = pill_radius(rect)
            assert 0 < radius <= rect.height() / 2 and radius <= rect.width() / 2
    tracks = chart.track_rects()
    assert len(tracks) == 5 and all(t.height() == chart._plot().height() for t in tracks)


def test_every_rounded_control_keeps_its_radius_to_half_its_height(qtbot):
    """Qt draws square corners when a style sheet's radius is over half the height. Each
    control is measured at its real size with the app's theme (the compact "Make them"
    is 24 px tall without a border, and 13 px had squared it)."""
    from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

    from taste.desktop import theme
    from taste.desktop.dashboard_cards import PastRecaps
    from taste.desktop.nav import nav_button
    from taste.desktop.widgets import Segmented

    page = QWidget()
    qtbot.addWidget(page)
    column = QVBoxLayout(page)
    plain, primary = QPushButton("Save"), QPushButton("Save this card")
    primary.setProperty("role", "primary")
    past = PastRecaps()  # the compact buttons as the status line has them
    switch = Segmented([("simple", "Simple"), ("advanced", "Advanced")])
    row = nav_button("dashboard", "Dashboard")
    for widget in (plain, primary, past, switch, row):
        column.addWidget(widget)
    past.make_button.setVisible(True)
    past.later_button.setVisible(True)
    switch.set_value("simple")
    page.show()
    qtbot.waitExposed(page)
    controls = [
        (plain, theme.BUTTON_RADIUS),
        (primary, theme.BUTTON_RADIUS),
        (past.make_button, theme.COMPACT_RADIUS),  # compact primary: no border
        (past.later_button, theme.COMPACT_RADIUS),
        (switch, theme.SEGMENTED_RADIUS),
        *[(b, theme.SEGMENT_RADIUS) for b in switch.buttons.values()],
        (row, theme.NAV_RADIUS),
    ]
    for widget, radius in controls:
        assert widget.height() > 0, widget.text() if hasattr(widget, "text") else widget
        assert radius * 2 <= widget.height(), (type(widget).__name__, radius, widget.height())


def test_wide_bars_keep_a_capped_corner_instead_of_turning_into_capsules(qtbot):
    from taste.desktop.plots import BAR_RADIUS, pill_radius

    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(700, 240)  # seven wide bars, like Plays by day of week
    chart.set_data([2820, 2813, 2867, 2873, 2901, 2910, 2816], list("SMTWTFS"))
    rects = chart.bar_rects() + chart.track_rects()
    assert all(r.width() > 4 * BAR_RADIUS for r in rects)
    assert all(pill_radius(r) == BAR_RADIUS for r in rects)
    # A thin bar still keeps it to half its width, a short one to half its height.
    assert pill_radius(QRectF(0, 0, 6, 200)) == 3
    assert pill_radius(QRectF(0, 0, 80, 4)) == 2
    chart.resize(100, 240)  # under 14 px a bar: no tracks, or they read as a picket fence
    assert chart.bar_rects()[0].width() < BarChart.TRACK_MIN and chart.track_rects() == []
    # A screen reader hears each bar, as the hover text says it.
    assert chart.accessibleDescription().startswith("S: 2,820; M: 2,813")


@pytest.mark.parametrize(
    "values",
    [[], [7], [0, 0, 0], [(i * 37) % 101 for i in range(300)], [5, 9, 3]],
    ids=["empty", "one", "zeros", "many", "partial"],
)
def test_area_chart_draws_every_state(qtbot, values):
    from taste.desktop.plots import AreaChart

    chart = AreaChart(min_step=12)
    qtbot.addWidget(chart)
    chart.resize(480, 180)
    chart.set_data(values, [str(i) for i in range(len(values))], partial_last=len(values) == 3)
    assert not chart.grab().isNull()
    assert len(chart.points()) == len(chart.shown())
    if len(values) == 300:
        assert 10 < len(chart.shown()) < 300  # as many recent periods as fit
        assert chart.shown()[-1] == values[-1]
    if values == [0, 0, 0]:
        assert chart.ticks() == [] and all(p.y() == chart._plot().bottom() for p in chart.points())
    chart._hover = 0 if values else -1  # the hover dot draws too
    assert not chart.grab().isNull()


def test_the_area_curve_never_overshoots_the_baseline_or_the_top_line(qtbot):
    from taste.desktop.plots import AreaChart

    chart = AreaChart()
    qtbot.addWidget(chart)
    chart.resize(500, 200)
    # Sharp turns, where a plain spline would dip under zero and bulge over the peak.
    values = [0, 100, 0, 3, 90, 91, 0, 0, 50, 2, 97]
    chart.set_data(values, [str(i) for i in range(len(values))], partial_last=True)
    top_tick = chart.ticks()[-1]
    assert top_tick >= max(values)  # the top line is above the highest point
    ceiling, floor = chart.y_for(top_tick), chart._plot().bottom()
    path = chart.line_path()
    for step in range(1001):
        y = path.pointAtPercent(step / 1000).y()
        assert ceiling - 0.01 <= y <= floor + 0.01, (step, y)
    # Between two equal neighbors the curve stays flat instead of bowing.
    zeros = [path.pointAtPercent(p / 1000) for p in range(1001)]
    x6, x7 = chart.points()[6].x(), chart.points()[7].x()
    assert all(abs(p.y() - floor) < 0.01 for p in zeros if x6 <= p.x() <= x7)


def test_hovering_the_area_chart_names_the_period_under_the_mouse(qtbot):
    from taste.desktop.plots import AreaChart

    chart = AreaChart()
    qtbot.addWidget(chart)
    chart.resize(400, 180)
    chart.set_data([400, 120, 300], ["Aug 26", "Sep 26", "Oct 26"], unit="plays",
                   partial_last=True)  # fmt: skip
    first, middle, last = chart.points()
    assert chart.tip_at(first.x()) == "Aug 26: 400 plays"
    assert chart.tip_at(middle.x() + 10) == "Sep 26: 120 plays"  # the nearest point
    assert chart.tip_at(last.x()) == "Oct 26: 300 plays so far"
    assert chart.tip_at(1) == ""  # over the scale numbers
    assert chart.toolTip() == ""
    chart.set_data([1, 15], ["1", "2"], tips=["1: 1 play", "2: 15 plays"])
    assert chart.tip_at(chart.points()[1].x()) == "2: 15 plays"


@pytest.mark.parametrize("values", [[600, 620, 610, 90], [90, 110, 100, 600]], ids=["drop", "rise"])
def test_the_period_still_filling_up_says_so_far_beside_its_dot(qtbot, values):
    """A month in progress drops off the curve; "so far" beside the hollow dot says why.
    It sits on the side of the dot the dashed line doesn't come from."""
    from taste.desktop.plots import AreaChart

    chart = AreaChart()
    qtbot.addWidget(chart)
    chart.resize(420, 180)
    chart.set_data(values, ["Jul", "Aug", "Sep", "Oct"], partial_last=True)
    box = chart.so_far_box()
    end = chart.points()[-1]
    assert box is not None and box.right() < end.x()  # left of the dot, not over it
    assert box.width() >= QFontMetrics(small_font(chart)).horizontalAdvance("so far")
    assert chart.rect().toRectF().contains(box)
    if values[-1] < values[-2]:
        assert box.top() > end.y()  # under the dot: the dashes come down from above
    else:
        assert box.bottom() < end.y()
    path = chart.line_path()  # the curve never runs through the words
    curve = [path.pointAtPercent(p / 400) for p in range(401)]
    assert not any(box.contains(point) for point in curve)
    assert not chart.grab().isNull()
    assert chart.accessibleDescription().endswith("Oct: " + f"{values[-1]:,}" + " so far")
    chart.set_data(values, ["Jul", "Aug", "Sep", "Oct"])  # a finished month: no mark
    assert chart.so_far_box() is None
    chart.set_data(values, ["Jul", "Aug", "Sep", "Oct"], partial_last=True)
    chart.resize(60, 180)  # no room to say it: the dashes and the hover text still do
    assert chart.so_far_box() is None


def test_area_chart_labels_never_overlap_and_keep_the_newest(qtbot):
    from taste.desktop.plots import AreaChart

    chart = AreaChart(min_step=12)
    qtbot.addWidget(chart)
    values = list(range(1, 121))
    chart.set_data(values, [f"Week {v}" for v in values])
    metrics = chart.fontMetrics()
    for width in (300, 640, 1500):
        chart.resize(width, 160)
        boxes = chart.axis_labels()
        assert len(boxes) >= 2, width
        assert boxes[-1][2] == "Week 120"  # the newest period is always named
        # ...centered under its point, never pulled left onto its neighbor's room.
        assert abs(boxes[-1][0].center().x() - chart.points()[-1].x()) < 1, width
        for (box, _, _), (after, _, _) in zip(boxes, boxes[1:], strict=False):
            assert box.right() + AreaChart.LABEL_GAP <= after.left() + 0.5, width
        assert boxes[0][0].left() >= 0 and boxes[-1][0].right() <= width
        assert all(box.width() >= metrics.horizontalAdvance(text) for box, _, text in boxes)


def test_area_chart_rebuilds_its_curve_only_when_data_or_size_changes(qtbot):
    from taste.desktop.plots import AreaChart

    chart = AreaChart()
    qtbot.addWidget(chart)
    chart.resize(400, 180)
    chart.set_data([3, 8, 5], ["a", "b", "c"])
    path = chart.line_path()
    assert chart.line_path() is path  # a hover repaint reuses it
    chart.resize(500, 180)
    assert chart.line_path() is not path
    path = chart.line_path()
    chart.set_data([3, 8, 6], ["a", "b", "c"])
    assert chart.line_path() is not path


def test_an_elided_label_shortens_and_keeps_the_whole_text(qtbot):
    """2.5: one line that gives up width; the whole text stays readable and returnable."""
    from taste.desktop.widgets import ElidedLabel

    text = "Make recaps for your past months? 49 months and 4 years, about a minute."
    tag = ElidedLabel(text, min_width=40)
    qtbot.addWidget(tag)
    tag.show()
    tag.resize(120, 20)
    assert tag.text() == text and tag.minimumSizeHint().width() == 40
    shown = QLabel.text(tag)
    assert shown != text and shown.endswith("…")
    assert text in tag.toolTip()  # the whole sentence on hover
    tag.setToolTip("MyAnimeList synced today")
    assert tag.toolTip() == "MyAnimeList synced today"  # a tooltip from outside wins
    tag.resize(900, 20)
    assert QLabel.text(tag) == text


@pytest.mark.parametrize(
    "size", [(560, 150), (300, 110), (240, 120)], ids=["wide", "four", "small"]
)
def test_month_tiles_center_their_words_and_share_lines(qtbot, size):
    """The owner's screenshot: the number and words sat top left with empty color right
    and below, and a tile with no detail line put its words on other lines."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QHBoxLayout, QWidget

    from taste.desktop import theme
    from taste.desktop.cards import BoldTile

    row = QWidget()
    qtbot.addWidget(row)
    line = QHBoxLayout(row)
    line.setContentsMargins(0, 0, 0, 0)
    plays = BoldTile(theme.CORAL, px=34, caption_px=12, centered=True)
    shows = BoldTile(theme.LILAC, px=34, caption_px=12, centered=True)
    plays.head.set_text("3,008", "plays", "~195 hours of music")
    shows.head.set_text("4", "shows finished")  # no detail line
    for tile in (plays, shows):
        line.addWidget(tile)
    row.resize(size[0] * 2, size[1])
    row.show()
    qtbot.waitExposed(row)
    for tile in (plays, shows):
        block = tile.head.geometry()
        assert abs(block.center().x() - tile.rect().center().x()) <= 2, (tile.head.spoken(), block)
        assert abs(block.center().y() - tile.rect().center().y()) <= 2, (tile.head.spoken(), block)
        # Each line is centered on its own (the owner's second screenshot: a left-aligned
        # block in the middle still read as off center).
        assert tile.head.value.centered
        for label in (tile.head.caption, tile.head.detail):
            assert label.alignment() & Qt.AlignmentFlag.AlignHCenter
    # The same block height, so the numbers (one font) share a baseline, and so do the words.
    assert plays.head.height() == shows.head.height()
    for part in ("value", "caption"):
        tops = [getattr(t.head, part).mapTo(t, QPoint(0, 0)).y() for t in (plays, shows)]
        assert tops[0] == tops[1], part


def test_a_bold_tile_number_shrinks_to_fit_and_is_never_cut(qtbot):
    from taste.charts import Tile
    from taste.desktop import theme
    from taste.desktop.cards import BoldTile, FitNumber

    tile = BoldTile(theme.CORAL, px=40, subs=2)
    qtbot.addWidget(tile)
    tile.set(
        Tile("1,234,567", "Last.fm plays", "music", detail="all time"),
        [Tile("~1,050", "hours of music", "music"), Tile("1,240", "artists", "music")],
    )
    number = tile.head.value
    tile.resize(900, 160)
    tile.show()
    qtbot.waitExposed(tile)
    assert number.fitted_px() == 40  # room enough: full size
    assert tile.side_by_side()  # and the two smaller numbers beside it, every word whole
    # A fixed gap after the headline, then the spare room at the right (the mockup).
    gap = tile.subs[0].geometry().left() - tile.head.geometry().right() - 1
    assert gap == BoldTile.HEAD_GAP
    assert all(s.caption.text() == QLabel.text(s.caption) for s in tile.subs)
    tile.resize(320, 160)
    qtbot.wait(10)
    assert not tile.side_by_side()  # too tight for every word: they go under it
    tile.resize(tile.minimumSizeHint().width(), 160)
    qtbot.wait(10)
    assert number.fitted_px() < 40  # tight: a smaller font, the same digits
    assert number.width_at(number.fitted_px()) <= number.width()
    assert number.text() == "1,234,567" and "…" not in number.text()
    # The layout never squeezes it below the whole number at its smallest size.
    assert number.minimumSizeHint().width() == number.width_at(FitNumber.MIN_PX)
    assert number.width() >= number.minimumSizeHint().width()
    assert tile.accessibleName() == (
        "1,234,567 Last.fm plays (all time), ~1,050 hours of music, 1,240 artists"
    )
    assert number.accessibleName() == "1,234,567"
    assert not tile.grab().isNull()  # paints without error


def test_a_bold_tile_draws_markup_as_text(qtbot):
    from taste.desktop import theme
    from taste.desktop.cards import BoldTile

    tile = BoldTile(theme.LILAC)
    qtbot.addWidget(tile)
    tile.head.set_text("<b>9</b>", "<i>I <3 My Choppa</i>")
    assert tile.head.caption.textFormat() == Qt.TextFormat.PlainText
    assert tile.head.caption.text() == "<i>I <3 My Choppa</i>"
    assert tile.head.value.text() == "<b>9</b>"


# -- audit fixes, 2026-11-27 ---------------------------------------------------


def _painters():
    from PySide6.QtGui import QImage

    from taste.desktop.plots import LeanBar, Sparkline
    from taste.desktop.recap_page import Deck

    chart = BandChart()
    chart.set_bands([Band(6.0, 6.5, 4, 6.8, (6.0, 7.0)), Band(6.5, 7.0, 6, 7.4, (7.0, 8.0))])
    spark = Sparkline()
    spark.set_values([1, 3, 2])
    deck = Deck()
    card = QImage(9, 16, QImage.Format.Format_RGB32)
    card.fill(0)
    deck.set_cards([card, card])
    return [chart, LeanBar(0.4, -1.0, 1.0), LeanAxis(-1.0, 1.0, usual=0.2), spark, deck]


def test_painted_widgets_end_their_painter_when_drawing_fails(qtbot):
    """An exception mid-drawing left the painter open on the widget."""
    for widget in _painters():
        qtbot.addWidget(widget)
        widget.resize(300, 300)
        seen = []

        def broken(painter, seen=seen):
            seen.append(painter)
            raise RuntimeError("made-up drawing failure")

        widget._paint = broken
        # Qt reports it through pytest-qt, or (with an event() override) it comes out here.
        with qtbot.capture_exceptions(), contextlib.suppress(RuntimeError):
            widget.grab()
        assert seen and not seen[0].isActive(), type(widget).__name__


def test_progress_counts_only_read_the_apps_own_messages():
    from taste.desktop.widgets import progress_counts

    assert progress_counts("Last.fm: page 3 of 40 (12 new)") == (3, 40)
    assert progress_counts("Recommendations: details for candidates, 10 of 200") == (10, 200)
    assert progress_counts("Synced Book 1 of 2: The Example") is None  # a title, not a count
    assert progress_counts("TMDB: details, 1 of 0") is None  # no total: stays busy
    assert progress_counts("Last.fm: page 5 of 99999999999") is None  # past what Qt takes
    assert progress_counts("Last.fm: page 50 of 40") == (40, 40)


def test_a_recap_part_is_kept_at_its_own_height_and_says_when_cut(qapp, monkeypatch):
    from taste.desktop import recap_cards

    monkeypatch.setitem(recap_cards.PAINTERS, "closing", lambda p, data, pictures: 300.0)
    image, height = recap_cards._strip("closing", None, lambda url: None)
    assert height == 300 and image.height() == 300  # not a 2600 px buffer per part
    monkeypatch.setitem(recap_cards.PAINTERS, "closing", lambda p, data, pictures: 4000.0)
    with pytest.warns(RuntimeWarning, match="closing"):
        image, height = recap_cards._strip("closing", None, lambda url: None)
    assert height == recap_cards.STRIP_MAX == image.height()


def test_a_long_chip_fits_its_box(qapp):
    from PySide6.QtGui import QImage, QPainter

    from taste.desktop import recap_cards

    image = QImage(recap_cards.W, 2000, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    try:
        bottom = recap_cards.chip(painter, 0, "An Example Title " * 80, "#AA88FF")
    finally:
        painter.end()
    assert bottom <= 400 + 44


def test_a_segment_label_stays_light_until_the_pill_is_under_it(qtbot, monkeypatch):
    """The checked label used to turn dark at once, before the pill had slid under it:
    dark on dark for the 220 ms of the slide. Now the dark label follows the pill, and a
    segment that is checked but not yet reached keeps the light text."""
    import re

    from PySide6.QtCore import QEventLoop, QTimer

    from taste.desktop import motion, theme
    from taste.desktop.widgets import Segmented

    switch = Segmented([("simple", "Simple"), ("advanced", "Advanced")])
    qtbot.addWidget(switch)
    switch.set_value("simple")
    switch.show()
    qtbot.waitExposed(switch)
    simple, advanced = switch.buttons["simple"], switch.buttons["advanced"]
    assert simple.property("lit") is True and advanced.property("lit") is not True

    monkeypatch.setattr(motion, "override", "full")
    advanced.click()
    assert advanced.isChecked()
    # The pill has not moved yet: it is under Simple, so Simple is dark on lilac and
    # Advanced (checked) is still light on the dark track.
    assert simple.property("lit") is True and advanced.property("lit") is not True
    assert switch.pill.geometry().center().x() < advanced.geometry().left()
    loop = QEventLoop()
    QTimer.singleShot(motion.duration(220) + 150, loop.quit)
    loop.exec()
    # Arrived: Advanced is dark on the pill, Simple light again.
    assert advanced.property("lit") is True and simple.property("lit") is False
    assert switch.pill.geometry() == advanced.geometry()
    monkeypatch.setattr(motion, "override", "off")
    simple.click()  # no motion: it is all at once
    assert simple.property("lit") is True and advanced.property("lit") is False
    # The style sheet: checked alone is light text, dark only once the segment is "lit".
    rules = dict(re.findall(r'(QPushButton\[role="segment"\][^{]*)\{([^}]*)\}', theme.STYLESHEET))
    assert theme.ON_ACCENT not in rules['QPushButton[role="segment"]:checked ']
    assert theme.ON_ACCENT in rules['QPushButton[role="segment"][lit="true"] ']


def test_an_older_year_leaves_no_dark_label_on_the_switch(qtbot):
    from taste.desktop.books_view import SpanBar

    bar = SpanBar("books")
    qtbot.addWidget(bar)
    bar.set_years([str(year) for year in range(2024, 2014, -1)])
    bar.show_span("2023")
    assert bar.switch.buttons["2023"].property("lit")
    bar.show_span("2016")
    assert not any(b.property("lit") for b in bar.switch.buttons.values())
