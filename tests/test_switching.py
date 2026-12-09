"""Switching pages, For You's lists, the sidebar, and spans is smooth (the owner's recording of
2026-11-28): a page never shows empty, nothing is laid out again on every frame, a click on
what is already chosen does nothing. Real widgets, offscreen, motion on where it matters."""

import pytest
from PySide6.QtCore import QEventLoop, QRect, QTimer

from taste.desktop import for_you, motion, sheets
from taste.desktop.main_window import NAV_COLLAPSED_WIDTH, NAV_WIDTH, PAGES
from taste.desktop.widgets import Segmented
from tests.test_for_you import images, refreshed, synced, window  # noqa: F401


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def veils(widget):
    return [w for w in widget.findChildren(motion.Veil) if not w.isHidden()]


@pytest.fixture
def shown(window, qtbot, images):  # noqa: F811
    synced(window, qtbot)
    window.resize(1400, 900)
    window.show()
    qtbot.waitExposed(window)
    return window


# -- a page shows at once, with what it drew last ---------------------------------------------


def test_a_page_switch_shows_the_page_at_once_with_no_veil(shown, monkeypatch):
    monkeypatch.setattr(motion, "override", "full")
    shown.sidebar.setCurrentRow(PAGES.index("For You"))
    assert shown.stack.currentWidget() is shown.for_you
    assert veils(shown.stack) == []  # never a blank (or half-dimmed) first frame
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    assert shown.stack.currentWidget() is shown.dashboard and veils(shown.stack) == []


@pytest.mark.real_reads
def test_a_stale_dashboard_shows_what_it_drew_and_updates_when_read(shown, qtbot):
    shown.sidebar.setCurrentRow(PAGES.index("For You"))
    dash = shown.dashboard
    before = dash.strip.text.text()
    assert before and not dash.is_syncing()
    dash.refresh_later()  # a sync ended while it was off screen
    assert dash.stale
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    # At once: the page is in front, holding its last numbers, and the read is on a worker.
    assert shown.stack.currentWidget() is dash and dash.strip.text.text() == before
    assert dash.read_worker is not None
    qtbot.waitUntil(lambda: not dash.read_worker.isRunning(), timeout=5000)
    qtbot.wait(50)
    assert dash.strip.text.text()  # drawn again from the read
    assert dash.read_worker.profile_id == shown.current_profile()


@pytest.mark.real_reads
def test_a_stale_for_you_reads_the_lists_on_a_worker(shown, qtbot):
    refreshed(shown, qtbot)
    page = shown.for_you
    anime = page.lists["anime"]
    tiles = list(anime.tiles)
    assert tiles
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    page.refresh_later()
    shown.sidebar.setCurrentRow(PAGES.index("For You"))
    assert shown.stack.currentWidget() is page and anime.tiles == tiles  # nothing emptied
    assert page.read_worker is not None
    qtbot.waitUntil(lambda: not page.read_worker.isRunning(), timeout=5000)
    qtbot.wait(50)
    assert anime.tiles == tiles  # the same picks: the same tiles, not rebuilt


@pytest.mark.real_reads
def test_the_page_in_front_after_a_sync_reads_on_a_worker(shown, qtbot, monkeypatch):
    """At the end of a sync the Dashboard in front redrew with a synchronous read (175 ms
    with the window frozen, 2026-11-28 audit). Now it keeps its numbers and reads on a thread;
    For You's lists likewise."""
    import threading

    from taste.desktop import dashboard

    on_ui_thread = []

    def watching(name, real):
        def wrapper(*args, **kwargs):
            on_ui_thread.append((name, threading.current_thread() is threading.main_thread()))
            return real(*args, **kwargs)

        return wrapper

    monkeypatch.setattr(dashboard, "read_page", watching("dashboard", dashboard.read_page))
    monkeypatch.setattr(for_you, "read_lists", watching("for_you", for_you.read_lists))

    dash = shown.dashboard
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    assert shown.stack.currentWidget() is dash
    before = dash.strip.text.text()
    dash.read_worker = None
    on_ui_thread.clear()
    with qtbot.waitSignal(dash.sync_finished, timeout=30000):
        dash.start_sync("all")
    # The sync ended with the Dashboard in front: its read is on a worker, and nothing was
    # read on this thread meanwhile.
    assert dash.read_worker is not None
    qtbot.waitUntil(lambda: not dash.read_worker.isRunning(), timeout=10000)
    qtbot.wait(50)
    assert ("dashboard", False) in on_ui_thread and ("dashboard", True) not in on_ui_thread
    assert dash.strip.text.text() and before

    on_ui_thread.clear()
    shown.sidebar.setCurrentRow(PAGES.index("For You"))
    page = shown.for_you
    page.read_worker = None
    page.refresh_later()  # the lists changed while For You is in front
    assert page.read_worker is not None  # asked for on a worker
    qtbot.waitUntil(lambda: not page.read_worker.isRunning(), timeout=10000)
    qtbot.wait(50)
    assert ("for_you", False) in on_ui_thread and ("for_you", True) not in on_ui_thread


def test_an_answer_for_an_older_read_is_dropped(shown, monkeypatch):
    applied = []
    monkeypatch.setattr(shown.for_you, "_apply", lambda *args: applied.append("for_you"))
    monkeypatch.setattr(shown.dashboard, "_apply", lambda *args: applied.append("dashboard"))
    page = shown.for_you
    page._generation = 5
    page._lists_read((3, shown.current_profile(), None), "")  # older: never applied
    shown.dashboard._generation = 5
    shown.dashboard._page_read((3, shown.current_profile(), None), "")
    assert applied == []
    page._lists_read((5, shown.current_profile(), None), "")  # the newest one is
    assert applied == ["for_you"]


# -- For You's lists are built once and kept ----------------------------------------------------


def test_a_list_that_has_not_changed_keeps_its_tiles(shown, qtbot):
    refreshed(shown, qtbot)
    page = shown.for_you
    anime = page.lists["anime"]
    page.tabs.setCurrentWidget(anime)
    tiles = list(anime.tiles)
    assert tiles
    page.reload()
    page.reload()
    assert anime.tiles == tiles and not anime.dirty
    # Switching lists and back shows the same grid.
    page.tabs.setCurrentWidget(page.lists["film"])
    page.tabs.setCurrentWidget(anime)
    assert anime.tiles == tiles


def test_lists_that_are_not_in_front_are_made_in_the_background(shown, qtbot, monkeypatch):
    monkeypatch.setattr(for_you, "FIRST_BATCH", 2)
    monkeypatch.setattr(for_you, "BATCH", 1)
    refreshed(shown, qtbot)
    page = shown.for_you
    discover = page.lists["music_discover"]
    qtbot.waitUntil(lambda: len(discover.tiles) == len(discover.recs) > 2, timeout=5000)
    # Made, but nothing downloaded for a list nobody has looked at.
    assert not any(t.art.has_picture() for t in discover.tiles)
    assert all(t.art._deferred or t.art.url is None for t in discover.tiles)
    page.tabs.setCurrentWidget(discover)  # in front: a finished grid at once
    assert len(discover.tiles) == len(discover.recs)


def test_a_new_tile_asks_for_its_picture_once_at_the_size_it_will_show(shown, qtbot):
    refreshed(shown, qtbot)
    shown.sidebar.setCurrentRow(PAGES.index("For You"))
    anime = shown.for_you.lists["anime"]
    shown.for_you.tabs.setCurrentWidget(anime)
    qtbot.waitUntil(lambda: anime.tile_width > 0, timeout=3000)
    tile = for_you.PosterTile(shown.ctx, "anime", anime.recs[0], 0, anime.tile_width)
    qtbot.addWidget(tile)
    # Built at the grid's tile width: the picture's size is the final one from the start.
    assert tile.art.art_size.width() == anime.tile_width - 2 * for_you.TILE_PAD
    assert tile.width() == anime.tile_width


# -- the sidebar slides without the pages laying out on every frame ---------------------------


def test_the_sidebar_slides_while_the_pages_take_their_final_width_once(shown, monkeypatch):
    monkeypatch.setattr(motion, "override", "full")
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    pump(100)
    area = shown.dashboard.scroll
    resizes = []
    area.viewport_size.connect(resizes.append)
    start = shown.stack.width()
    assert shown.stack.x() == NAV_WIDTH
    shown.toggle_nav()  # collapse
    pump(motion.DURATION // 2)
    middle = shown.stack.geometry()
    assert NAV_COLLAPSED_WIDTH < middle.x() < NAV_WIDTH  # moving along with the edge
    assert middle.width() == start + NAV_WIDTH - NAV_COLLAPSED_WIDTH  # already its end width
    pump(motion.DURATION + 200)
    assert shown.stack.geometry() == QRect(
        NAV_COLLAPSED_WIDTH, 0, start + NAV_WIDTH - NAV_COLLAPSED_WIDTH, shown.stack.height()
    )
    # One resize (the end width, at the start), not one per frame of a 320 ms slide.
    assert len(resizes) <= 2
    assert shown.nav.width() == NAV_COLLAPSED_WIDTH
    shown.toggle_nav()  # and back: Ctrl+B does the same
    pump(motion.DURATION + 200)
    assert shown.stack.x() == NAV_WIDTH and shown.nav.width() == NAV_WIDTH


# -- a click on what is already chosen does nothing -------------------------------------------


def test_clicking_the_current_sidebar_row_does_not_fade_anything(shown, monkeypatch):
    monkeypatch.setattr(motion, "override", "full")
    calls = []
    monkeypatch.setattr(motion, "crossfade", lambda *a, **k: calls.append(a))
    row = PAGES.index("Dashboard")
    shown.sidebar.setCurrentRow(row)
    shown.sidebar.item(row).click()
    shown.sidebar.item(row).click()
    assert calls == [] and veils(shown.stack) == []
    reports = PAGES.index("Anime")
    shown.sidebar.setCurrentRow(reports)
    shown.sidebar.item(reports).click()
    assert calls == [] and veils(shown.reports) == []


def test_clicking_the_segment_that_is_on_sends_nothing(qtbot):
    switch = Segmented([("a", "A"), ("b", "B")])
    qtbot.addWidget(switch)
    switch.show()
    switch.set_value("a")
    heard = []
    switch.changed.connect(heard.append)
    switch.buttons["a"].click()
    assert heard == []
    switch.buttons["b"].click()
    switch.buttons["b"].click()
    assert heard == ["b"]


# -- a span is read on a worker, and the page keeps what it shows meanwhile -------------------


def test_a_span_change_reads_off_the_ui_thread_and_keeps_the_page(shown, qtbot):
    view = shown.reports.anime
    shown.sidebar.setCurrentRow(PAGES.index("Anime"))
    stats = view.stats
    assert stats is not None and stats.span == "all"
    year = "2025"  # this made-up world has no span switch buttons; the numbers still load
    worker = view.set_span(year)
    assert worker is not None and view.stats is stats  # still showing the old span's numbers
    qtbot.waitUntil(lambda: view.stats.span == year, timeout=5000)
    assert view.span_bar.shown == year


def test_a_span_answer_that_is_out_of_date_is_dropped(shown, qtbot):
    view = shown.reports.anime
    shown.sidebar.setCurrentRow(PAGES.index("Anime"))
    first = view.set_span("2025")
    view.set_span("all")  # a second click: the first answer is out of date
    qtbot.waitUntil(lambda: not first.isRunning(), timeout=5000)
    qtbot.wait(100)
    assert view.stats.span == "all"


# -- the sync log floats over the page --------------------------------------------------------


def test_the_log_floats_over_the_cards_and_moves_nothing(shown, qtbot):
    shown.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    dash = shown.dashboard
    qtbot.wait(100)
    cards = [c for c in dash.cards if c.isVisible()]
    assert cards
    before = [c.geometry() for c in cards]
    strip_height = dash.strip.height()
    dash.strip.log.setPlainText("one\ntwo\nthree")
    dash.strip.toggle.setVisible(True)
    dash.strip.show_log(True)
    qtbot.wait(50)
    assert not dash.strip.log.isHidden()
    assert [c.geometry() for c in cards] == before  # nothing pushed down
    assert dash.strip.height() == strip_height
    log = dash.strip.log
    assert log.parentWidget() is not dash.strip  # not in the strip's own flow
    top = dash.strip.mapTo(log.parentWidget(), dash.strip.rect().bottomLeft()).y()
    assert log.y() >= top and log.width() >= dash.strip.width() - 2
    dash.strip.show_log(False)
    assert [c.geometry() for c in cards] == before


# -- no native dialogs ---------------------------------------------------------------------


def test_restore_asks_for_the_id_in_a_sheet(shown, qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from taste import backup

    target = tmp_path / "moving.tasteprofile"
    backup.create(shown.current_profile(), target)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(target), ""))
    asked = []

    def look():
        sheet = sheets.current_sheet(shown)
        asked.append(sheet)
        sheet.field.setText("again")
        sheet.accept()

    QTimer.singleShot(200, look)
    shown.settings.restore_profile()
    qtbot.waitUntil(lambda: bool(asked), timeout=3000)
    assert isinstance(asked[0], sheets.TextSheet)
    qtbot.waitUntil(lambda: not shown.settings.is_transferring(), timeout=15000)
    assert shown.current_profile() == "again"


def test_the_tmdb_approval_question_is_a_sheet(shown, qtbot, monkeypatch):
    card = shown.settings.sources
    seen = []

    def answer():
        sheet = sheets.current_sheet(shown)
        seen.append(sheet)
        sheet.accept()

    monkeypatch.setattr("taste.desktop.sources_card.QDesktopServices.openUrl", lambda url: True)
    QTimer.singleShot(200, answer)
    assert card._approve_in_browser("https://www.themoviedb.org/auth/access?request_token=x")
    assert isinstance(seen[0], sheets.ConfirmSheet)


def test_a_picture_on_disk_shows_without_a_download_for_a_list_not_in_front(qtbot, tmp_path):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QPixmapCache

    from taste import images as image_cache
    from taste.desktop.art import ArtLoader, ArtTile
    from tests.fake_images import FakeImageSession, image_bytes

    url = "https://cdn.myanimelist.net/images/anime/1/201.jpg"
    session = FakeImageSession()
    session.add(url, image_bytes(fmt="JPEG"), "image/jpeg")
    loader = ArtLoader(image_cache.ImageCache(root=tmp_path / "pictures", session=session))
    QPixmapCache.clear()
    tile = ArtTile(loader, QSize(60, 90))
    qtbot.addWidget(tile)
    tile.set_art(url, "A", eager=False)
    assert session.urls() == [] and not tile.has_picture()  # nothing downloaded for a hidden tile
    tile.show()  # looked at: now it loads
    qtbot.waitUntil(tile.has_picture, timeout=3000)
    assert len(session.urls()) == 1
    QPixmapCache.clear()  # out of memory, still on disk
    other = ArtTile(loader, QSize(60, 90))
    qtbot.addWidget(other)
    other.set_art(url, "A", eager=False)
    qtbot.waitUntil(other.has_picture, timeout=3000)  # read back with no network, never shown
    assert len(session.urls()) == 1
    loader.shutdown()
