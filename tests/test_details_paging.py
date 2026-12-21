"""The chart pop-up's pages, placeholders, size, and opening: fifteen rows at a time, only
the shown page built, a skeleton until the rows arrive, and speed with a warm picture
cache. Real widgets, offscreen, made-up rows."""

import statistics
import sys
import time

import pytest
import shiboken6
from PySide6.QtCore import Qt, QVariantAnimation
from PySide6.QtWidgets import QWidget

from taste import details, profiles
from taste.desktop import details_dialog, motion
from taste.desktop.context import AppContext
from taste.desktop.details_dialog import PAGE_SIZE, DetailRow, open_details, page_slots
from tests.fake_images import FakeImageSession, image_bytes
from tests.test_details_ui import fake_details, me, open_fake  # noqa: F401 (the `me` fixture)
from tests.test_fill import pump


def many(count: int, art: bool = False, kind: str = "music") -> details.Details:
    rows = [
        details.Row(
            f"Track {i}",
            f"Artist {i % 7}",
            f"{count - i} plays",
            f"https://cdn.myanimelist.net/images/anime/{i}.jpg" if art else None,
            count - i,
        )
        for i in range(count)
    ]
    return fake_details(
        title="Plays in 2025", summary=f"{count} tracks", rows=rows, total=count, kind=kind
    )


def loaded(qtbot, dialog):
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    return dialog


def titles(dialog) -> list[str]:
    return [row.title.text() for row in dialog.rows]


# -- pages -----------------------------------------------------------------------------


def test_a_long_list_is_paged_fifteen_at_a_time(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(40))
    loaded(qtbot, dialog)
    assert PAGE_SIZE == 15
    assert dialog.pages == 3 and dialog.page == 0
    assert titles(dialog) == [f"Track {i}" for i in range(15)]
    assert dialog.pager.isVisible() and not dialog.pager.previous.isEnabled()
    assert dialog.showing.text() == "1 to 15 of 40"
    dialog.pager.next.click()
    assert dialog.page == 1 and titles(dialog) == [f"Track {i}" for i in range(15, 30)]
    assert dialog.showing.text() == "16 to 30 of 40"
    dialog.pager.next.click()
    assert titles(dialog) == [f"Track {i}" for i in range(30, 40)]  # the short last page
    assert dialog.showing.text() == "31 to 40 of 40"
    assert not dialog.pager.next.isEnabled() and dialog.pager.previous.isEnabled()
    assert sum(1 for row in dialog._pool if row.isVisible()) == 10
    dialog.pager.previous.click()
    assert dialog.page == 1
    shown = [b for b in dialog.pager.numbers if b.isVisible()]
    assert [b.text() for b in shown] == ["1", "2", "3"]
    assert [b.property("current") for b in shown] == [False, True, False]
    shown[0].click()
    assert dialog.page == 0 and titles(dialog)[0] == "Track 0"
    shown[0].click()  # the page it is on: nothing happens
    assert dialog.page == 0


def test_a_short_list_has_no_pager(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(PAGE_SIZE))
    loaded(qtbot, dialog)
    assert dialog.pages == 1 and len(dialog.rows) == PAGE_SIZE
    assert not dialog.pager.isVisible()
    dialog.go_to(1)  # nowhere to go
    assert dialog.page == 0


def test_page_numbers_stay_few_with_gaps_for_the_rest():
    assert page_slots(0, 1) == [0]
    assert page_slots(2, 5) == [0, 1, 2, 3, 4]
    assert page_slots(0, 20) == [0, 1, 2, 3, 4, None, 19]
    assert page_slots(10, 20) == [0, None, 9, 10, 11, None, 19]
    assert page_slots(19, 20) == [0, None, 15, 16, 17, 18, 19]
    for pages in (8, 20, 90):
        for page in range(pages):
            slots = page_slots(page, pages)
            assert len(slots) <= 7 and page in slots and 0 in slots and pages - 1 in slots


def test_the_pager_labels_its_pages_and_marks_the_gaps(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(15 * 12))
    loaded(qtbot, dialog)
    texts = [b.text() for b in dialog.pager.numbers if b.isVisible()]
    assert texts == ["1", "2", "3", "4", "5", "…", "12"]
    gap = [b for b in dialog.pager.numbers if b.text() == "…"][0]
    assert not gap.isEnabled()
    last = [b for b in dialog.pager.numbers if b.text() == "12"][0]
    assert last.accessibleName() == "Page 12"
    last.click()
    assert dialog.page == 11 and dialog.showing.text() == "166 to 180 of 180"
    assert dialog.pager.next.accessibleName() == "Next page"


def test_the_arrow_keys_turn_the_pages(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(40))
    loaded(qtbot, dialog)
    qtbot.keyClick(dialog, Qt.Key.Key_Right)
    assert dialog.page == 1
    qtbot.keyClick(dialog, Qt.Key.Key_Right)
    qtbot.keyClick(dialog, Qt.Key.Key_Right)  # the end: it stays
    assert dialog.page == 2
    qtbot.keyClick(dialog, Qt.Key.Key_Left)
    assert dialog.page == 1
    dialog.next_page()
    dialog.previous_page()
    assert dialog.page == 1


def test_a_new_page_starts_at_the_top_of_the_list(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(40))
    loaded(qtbot, dialog)
    dialog.resize(600, 440)
    qtbot.waitUntil(lambda: dialog.scroll.verticalScrollBar().maximum() > 0)
    dialog.scroll.verticalScrollBar().setValue(200)
    dialog.next_page()
    assert dialog.scroll.verticalScrollBar().value() == 0


def test_rows_are_built_only_for_the_page_on_screen(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(1200))
    loaded(qtbot, dialog)
    assert dialog.pages == 80
    assert len(dialog.findChildren(DetailRow)) == PAGE_SIZE
    for page in (1, 40, 79, 0):
        dialog.go_to(page)
        assert len(dialog.findChildren(DetailRow)) == PAGE_SIZE  # the same ones, relabeled
    assert titles(dialog)[0] == "Track 0"
    # A page with fewer rows hides the extra widgets instead of deleting them.
    short = many(20)
    dialog2, _ = open_fake(ctx, parent, short)
    loaded(qtbot, dialog2)
    dialog2.next_page()
    assert len(dialog2.rows) == 5 and len(dialog2.findChildren(DetailRow)) == PAGE_SIZE
    assert sum(1 for r in dialog2.findChildren(DetailRow) if r.isVisible()) == 5


def test_every_row_past_a_hundred_can_be_reached(qtbot, me):  # noqa: F811
    ctx, parent = me
    rows = [details.Row(f"Title {i}") for i in range(details.ROW_CAP + 7)]
    found = details.build("Shows you scored 8", "anime", rows, noun="show")
    assert len(found.rows) == details.ROW_CAP > 100 and found.more == 7
    dialog, _ = open_fake(ctx, parent, found)
    loaded(qtbot, dialog)
    assert dialog.pages == -(-details.ROW_CAP // PAGE_SIZE)
    dialog.go_to(dialog.pages - 1)
    assert titles(dialog)[-1] == f"Title {details.ROW_CAP - 1}"
    assert dialog.more.isVisible() and dialog.more.text() == "and 7 more"


def test_a_row_is_a_card_with_picture_name_line_and_number(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(3, kind="music"))
    loaded(qtbot, dialog)
    row = dialog.rows[0]
    assert row.property("role") == "detail-row"
    assert row.title.text() == "Track 0" and row.subtitle.text() == "Artist 0"
    assert row.value.text() == "3 plays" and row.art.isVisible()
    assert row.accessibleName() == "Track 0. Artist 0. 3 plays"
    assert row.title.textFormat() == Qt.TextFormat.PlainText


# -- the placeholders ------------------------------------------------------------------


def test_the_placeholders_shimmer_only_at_full_motion(qtbot, me, monkeypatch):  # noqa: F811
    ctx, parent = me
    dialog, gate = open_fake(ctx, parent, many(20), delay=True)
    assert dialog._shimmer.state() != QVariantAnimation.State.Running  # tests run with motion off
    gate.set()
    loaded(qtbot, dialog)
    monkeypatch.setattr(motion, "override", "full")
    dialog2, gate2 = open_fake(ctx, parent, many(20), delay=True)
    assert dialog2._shimmer.state() == QVariantAnimation.State.Running
    qtbot.waitUntil(lambda: any(p.phase >= 0 for p in dialog2.skeletons), timeout=3000)
    gate2.set()
    loaded(qtbot, dialog2)
    assert dialog2._shimmer.state() != QVariantAnimation.State.Running  # nothing keeps ticking
    assert not dialog2.skeleton_box.isVisible()


def test_the_placeholders_paint_without_error(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, gate = open_fake(ctx, parent, many(20), delay=True)
    for piece in (dialog.title_skeleton, *dialog.skeletons):
        piece.set_phase(0.5)
    assert not dialog.grab().isNull()
    gate.set()


def test_a_failed_list_replaces_the_placeholders(qtbot, me):  # noqa: F811
    ctx, parent = me

    def broken(conn):
        raise RuntimeError("boom")

    dialog = open_details(ctx, parent, "me", broken, "anime")
    loaded(qtbot, dialog)
    assert not dialog.skeleton_box.isVisible() and not dialog.title_skeleton.isVisible()
    assert dialog.heading.isVisible() and dialog.heading.text() == "Couldn't load this list"


# -- size and opening ------------------------------------------------------------------


def test_the_sheet_is_sized_to_the_main_window_and_centered_in_it(qtbot, me):  # noqa: F811
    ctx, parent = me
    parent.resize(1500, 900)
    wide = details_dialog.window_size(parent)
    assert (wide.width(), wide.height()) == (900, 630)  # 60% by 70%
    parent.resize(300, 200)
    small = details_dialog.window_size(parent)
    assert (small.width(), small.height()) == (
        details_dialog.MIN_SIZE.width(),
        details_dialog.MIN_SIZE.height(),
    )
    parent.resize(5000, 3000)
    big = details_dialog.window_size(parent)
    assert (big.width(), big.height()) == (
        details_dialog.MAX_SIZE.width(),
        details_dialog.MAX_SIZE.height(),
    )
    parent.resize(1000, 700)
    dialog, _ = open_fake(ctx, parent, many(3))
    loaded(qtbot, dialog)
    assert dialog.size() == details_dialog.window_size(parent.size())
    assert dialog.window() is parent  # inside the window, not a window of its own
    middle = dialog.geometry().center() - parent.rect().center()
    assert abs(middle.x()) <= 2 and abs(middle.y()) <= 2


def test_the_strip_and_the_pager_take_the_mediums_color(qtbot, me):  # noqa: F811
    from taste.desktop import theme

    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(40, kind="music"))
    loaded(qtbot, dialog)
    assert dialog.strip.color.name().upper() == theme.CORAL
    assert dialog.pager.numbers[0].property("accent") == "music"
    shows = fake_details(kind="screen", rows=[details.Row("A film")])
    dialog2, _ = open_fake(ctx, parent, shows)
    loaded(qtbot, dialog2)
    assert dialog2.strip.color.name().upper() == theme.TEAL


def test_rows_go_two_across_when_wide_and_one_when_narrow(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(15))
    loaded(qtbot, dialog)
    dialog.resize(1100, 700)
    qtbot.waitUntil(lambda: dialog._columns == 2)
    grid = dialog.rows_grid
    first, second = (grid.indexOf(dialog.rows[i]) for i in (0, 1))
    assert grid.getItemPosition(first)[:2] == (0, 0) and grid.getItemPosition(second)[:2] == (0, 1)
    assert dialog.rows[0].width() < dialog.scroll.viewport().width()
    dialog.resize(560, 700)
    qtbot.waitUntil(lambda: dialog._columns == 1)
    assert grid.getItemPosition(grid.indexOf(dialog.rows[1]))[:2] == (1, 0)


def test_the_sheet_slides_up_and_fades_when_it_opens(qtbot, me, monkeypatch):  # noqa: F811
    ctx, parent = me
    monkeypatch.setattr(motion, "override", "full")
    dialog, _ = open_fake(ctx, parent, many(3))
    host = dialog.host
    assert host.alpha < 1.0
    assert dialog.y() > dialog.home.y()  # starts a little lower
    qtbot.waitUntil(lambda: host.alpha == 1.0 and dialog.pos() == dialog.home.topLeft())


def test_the_sheet_slides_down_and_fades_when_it_closes(qtbot, me, monkeypatch):  # noqa: F811
    ctx, parent = me
    monkeypatch.setattr(motion, "override", "full")
    dialog, _ = open_fake(ctx, parent, many(3))
    host = dialog.host
    qtbot.waitUntil(lambda: host.alpha == 1.0)
    assert dialog.graphicsEffect() is None and host.graphicsEffect() is None
    dialog.close()
    assert dialog.isVisible() and host.sheet is None  # leaving: still on screen
    qtbot.waitUntil(lambda: dialog.y() > dialog.home.y() or not dialog.isVisible(), timeout=2000)
    qtbot.waitUntil(lambda: not host.isVisible(), timeout=2000)


def test_reduced_motion_fades_without_travelling(qtbot, me, monkeypatch):  # noqa: F811
    ctx, parent = me
    monkeypatch.setattr(motion, "override", "reduced")
    dialog, _ = open_fake(ctx, parent, many(3))
    host = dialog.host
    assert host.alpha < 1.0
    assert dialog.pos() == dialog.home.topLeft()  # nothing travels
    qtbot.waitUntil(lambda: host.alpha == 1.0)
    assert dialog.pos() == dialog.home.topLeft()
    home = dialog.home.topLeft()
    dialog.close()
    seen = []
    while host.isVisible() and len(seen) < 400:
        if shiboken6.isValid(dialog):
            seen.append(dialog.pos())
        qtbot.wait(5)
    assert not host.isVisible()
    assert set(seen) <= {home}  # and nothing travels closing either


def test_with_motion_off_it_opens_and_closes_at_once(qtbot, me):  # noqa: F811
    ctx, parent = me
    dialog, _ = open_fake(ctx, parent, many(3))
    host = dialog.host
    assert host.alpha == 1.0 and dialog.pos() == dialog.home.topLeft()
    assert dialog.isVisible()
    dialog.close()
    assert not dialog.isVisible() and not host.isVisible()


# -- speed -----------------------------------------------------------------------------


def art_context() -> AppContext:
    """Every picture the rows ask for is on the fake server (a warm cache is the case that
    used to hurt: each row read and decoded its picture on the UI thread)."""
    session = FakeImageSession()
    data = image_bytes(120, 170)
    for i in range(1300):
        session.add(f"https://cdn.myanimelist.net/images/anime/{i}.jpg", data)
    return AppContext(image_session=session)


@pytest.fixture
def warm(qtbot):
    """The profile, a parent window, and a context whose pictures are all available."""
    profiles.create("me")
    parent = QWidget()
    qtbot.addWidget(parent)
    ctx = art_context()
    yield ctx, parent
    ctx.shutdown()


def timed_open(qtbot, ctx, parent, found) -> float:
    started = time.perf_counter()
    dialog = open_details(ctx, parent, "me", lambda conn: found, "music")
    qtbot.waitUntil(lambda: dialog.loaded and bool(dialog.rows), timeout=10000)
    dialog.grab()  # layout and paint, as the screen would
    elapsed = time.perf_counter() - started
    dialog.close()
    pump(20)
    return elapsed


def test_a_big_list_opens_as_fast_as_a_small_one(qtbot, warm):
    ctx, parent = warm
    parent.show()
    qtbot.waitExposed(parent)
    timed_open(qtbot, ctx, parent, many(15, art=True))  # builds the row widgets once
    small = [timed_open(qtbot, ctx, parent, many(15, art=True)) for _ in range(5)]
    big = [timed_open(qtbot, ctx, parent, many(1300, art=True)) for _ in range(5)]
    print(
        f"pop-up open to painted: 15 rows median {statistics.median(small) * 1000:.0f} ms, "
        f"1300 rows median {statistics.median(big) * 1000:.0f} ms"
    )
    assert statistics.median(big) < 0.6  # it was about 0.3 s for 100 rows alone
    assert statistics.median(big) < statistics.median(small) * 2.5 + 0.05


def test_turning_a_page_is_quick(qtbot, warm):
    ctx, parent = warm
    dialog, _ = open_fake(ctx, parent, many(600, art=True))
    loaded(qtbot, dialog)
    times = []
    for _ in range(12):
        started = time.perf_counter()
        dialog.next_page()
        dialog.grab()
        times.append(time.perf_counter() - started)
    pump(100)
    print(f"page turn median {statistics.median(times) * 1000:.0f} ms")
    assert statistics.median(times) < 0.12
    assert max(times) < 0.5


def test_the_switch_interval_lets_the_window_and_its_workers_trade_quickly():
    from taste import desktop

    before = sys.getswitchinterval()
    try:
        desktop.keep_ui_responsive()
        assert sys.getswitchinterval() == pytest.approx(desktop.UI_SWITCH_INTERVAL)
        assert desktop.UI_SWITCH_INTERVAL < 0.001  # the default is 0.005
    finally:
        sys.setswitchinterval(before)
