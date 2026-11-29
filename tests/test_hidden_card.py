"""Settings' Hidden picks card: what "Not interested" hid, and undoing it.

Real widgets, offscreen Qt, the made-up anime and music world in tests/fake_recs.py.
"""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QScrollBar

from taste import recommend
from taste.desktop.context import AppContext
from taste.desktop.main_window import PAGES, MainWindow
from taste.desktop.widgets import ElidedLabel
from taste.http_client import HttpClient
from taste.secrets_store import SecretStore
from tests.conftest import FakeKeyring, FakeTransport, wait_for_writes
from tests.fake_recs import NOW, FakeDeezer, FakeLastfmApi, FakeMal, listening_history
from tests.test_enrich import NOW_DT
from tests.test_fill import library, pump  # noqa: F401
from tests.test_for_you import detail, images, refreshed, synced, tiles  # noqa: F401
from tests.test_lastfm_sync import FakeLastfm


@pytest.fixture
def calls():
    return []


@pytest.fixture
def window(qtbot, images, calls):  # noqa: F811
    mal = FakeMal()
    recent = FakeLastfm()
    recent.scrobbles = listening_history()
    music = FakeLastfmApi(recent)
    photos = FakeDeezer()

    def handler(url, params):
        calls.append(url)  # every request the fake APIs answer
        if "deezer" in url:
            return photos(url, params)
        return mal(url, params) if "myanimelist" in url else music(url, params)

    def client_factory(secrets):
        return HttpClient(
            FakeTransport(handler), secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0
        )

    ctx = AppContext(
        store=SecretStore(backend=FakeKeyring()),
        client_factory=client_factory,
        sync_kwargs={"now": lambda: NOW + 1},
        recs_kwargs={"now": NOW_DT},
        image_session=images,
        clock=lambda: NOW_DT,
    )
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    yield win
    ctx.shutdown()


def card(win):
    return win.settings.hidden_picks


def shown_titles(win):
    return [row.title.text() for row in card(win).visible_rows()]


def all_text(widget):
    return " ".join(w.text() for w in widget.findChildren(QLabel))


def hide_from_for_you(win, qtbot, key):
    tab = win.for_you.lists["anime"]
    tab.select([t.rec.item_key for t in tab.tiles].index(key))
    qtbot.mouseClick(detail(win, "anime").dismiss_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(win.ctx.writes.idle, timeout=15000)


def test_hiding_from_for_you_lists_the_title_on_the_card(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    assert not card(window).empty.isHidden() and card(window).rows == []
    assert "Nothing hidden" in card(window).empty.text()
    hide_from_for_you(window, qtbot, "203")
    rows = card(window).rows
    assert [r.title.text() for r in rows] == ["Example Drama A Season 2"]
    assert isinstance(rows[0].title, ElidedLabel)
    assert rows[0].medium.text() == "Anime"
    assert rows[0].when.text() and "UTC" not in rows[0].when.text()
    assert rows[0].undo.text() == "Undo" and rows[0].undo.property("compact")
    assert card(window).empty.isHidden()
    assert "other seasons" in card(window).note.text()
    # The title is saved with the dismissal, so the card never has to guess it.
    conn = window.ctx.connect("me")
    try:
        saved = conn.execute("SELECT title FROM rec_dismissed WHERE item_key = '203'").fetchone()
    finally:
        conn.close()
    assert saved[0] == "Example Drama A Season 2"


def test_undo_brings_a_title_back_from_the_cache(window, qtbot, calls):
    synced(window, qtbot)
    refreshed(window, qtbot)
    hide_from_for_you(window, qtbot, "203")
    assert "203" not in [t.rec.item_key for t in tiles(window, "anime")]
    before = len(calls)
    page = window.for_you
    started = []
    page.refresh_started.connect(lambda: started.append(True))
    with qtbot.waitSignal(page.refresh_finished, timeout=15000):
        qtbot.mouseClick(card(window).rows[0].undo, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(window.ctx.writes.idle, timeout=15000)
        assert card(window).rows == [] and not card(window).empty.isHidden()
        assert started  # the recompute began (it may already be over)
    assert len(calls) == before  # recomputed from what's cached, no request at all
    assert window.toast.text() == (
        "Example Drama A Season 2 is no longer hidden. The lists update shortly."
    )
    assert "203" in [t.rec.item_key for t in tiles(window, "anime")]


def test_undo_during_a_sync_recomputes_after_it(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    hide_from_for_you(window, qtbot, "203")
    window.for_you.is_blocked = lambda: True  # as while a sync runs
    card(window).rows[0].undo.click()
    qtbot.waitUntil(window.ctx.writes.idle, timeout=15000)
    assert window._recompute_pending and not window.for_you.is_refreshing()
    window.for_you.is_blocked = window._blocks_recs
    with qtbot.waitSignal(window.for_you.refresh_finished, timeout=15000):
        window._update_busy()
    assert not window._recompute_pending


def test_an_adult_anime_is_counted_not_named_with_the_setting_off(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)  # "Include NSFW anime" is on by default
    hide_from_for_you(window, qtbot, "206")
    assert shown_titles(window) == ["Example Adult Show"]
    assert card(window).left_out.isHidden()
    window.settings.inputs["include_nsfw"].setChecked(False)
    with qtbot.waitSignal(window.for_you.refresh_finished, timeout=15000):
        assert window.settings.save_settings()
    assert card(window).rows == []
    assert card(window).left_out.text() == "1 hidden title not shown (Include NSFW anime is off)"
    assert not card(window).left_out.isHidden()
    assert "Adult" not in all_text(card(window))
    assert "Adult" not in "".join(w.toolTip() for w in card(window).findChildren(QLabel))


def test_the_card_shows_in_simple_and_advanced(window):
    window.new_profile(("me", "Me"))
    page = window.settings
    for mode in ("simple", "advanced"):
        page.set_mode(mode, remember=False)
        assert not card(window).isHidden()
        assert card(window).parent() is not None


def test_the_card_follows_the_profile(window):
    window.new_profile(("me", "Me"))
    conn = window.ctx.connect("me")
    try:
        recommend.dismiss(conn, "film", "11", "Invented Film")
    finally:
        conn.close()
    window.new_profile(("other", "Other"))
    assert card(window).rows == []
    window.profile_picker.setCurrentIndex(window.profile_picker.findData("me"))
    assert shown_titles(window) == ["Invented Film"]


def test_many_hidden_picks_come_a_page_at_a_time(window, qtbot):
    window.new_profile(("me", "Me"))
    conn = window.ctx.connect("me")
    try:
        for i in range(40):
            recommend.dismiss(conn, "film", str(i), f"Invented Film {i}")
    finally:
        conn.close()
    card(window).refresh()
    paged = card(window)
    assert len(paged.rows) == 40 and paged.PAGE_SIZE == 15
    assert len(shown_titles(window)) == 15 and not paged.pager.isHidden()
    assert paged.pager.pages == 3 and not paged.pager.previous.isEnabled()
    first_page = shown_titles(window)
    paged.pager.next.click()
    assert len(shown_titles(window)) == 15 and shown_titles(window) != first_page
    paged.pager.next.click()
    assert len(shown_titles(window)) == 10  # the last page holds what is left
    assert not paged.pager.next.isEnabled()
    paged.pager.previous.click()
    paged.pager.previous.click()
    assert shown_titles(window) == first_page


def test_a_short_list_has_no_pager_and_the_last_page_survives_an_undo(window):
    window.new_profile(("me", "Me"))
    conn = window.ctx.connect("me")
    try:
        for i in range(16):
            recommend.dismiss(conn, "film", str(i), f"Invented Film {i}")
    finally:
        conn.close()
    paged = card(window)
    paged.refresh()
    paged.go_to(1)
    assert len(shown_titles(window)) == 1
    paged.undo("film", paged.rows[15].item.item_key)
    wait_for_writes(window.ctx)
    assert len(paged.rows) == 15 and paged.page == 0  # the page it was on is gone
    assert len(shown_titles(window)) == 15 and paged.pager.isHidden()


def hide_many(win, count=40):
    conn = win.ctx.connect(win.current_profile())
    try:
        for i in range(count):
            name = f"Invented Hidden Pick With A Rather Long Name Number {i}" * (1 + i % 2)
            recommend.dismiss(conn, ("film", "tv", "book")[i % 3], str(9000 + i), name)
    finally:
        conn.close()
    win.settings.hidden_picks.refresh()


def test_many_hidden_picks_stay_compact_and_never_scroll_sideways(library):  # noqa: F811
    win = library
    hide_many(win)
    page = win.settings
    win.sidebar.setCurrentRow(PAGES.index("Settings"))
    page.show_section("hidden-picks")
    for mode in ("simple", "advanced"):
        page.set_mode(mode, remember=False)
        for size in ((2560, 1380), (1920, 1040)):
            win.resize(*size)
            pump()
            # No bare-background limit here: a settings section is as tall as its cards (the
            # owner, 2026-11-28), so a window taller than 15 rows leaves the rest bare. What
            # is checked is that the rows of a page keep to one compact line each.
            shown = page.hidden_picks.visible_rows()
            assert len(shown) == page.hidden_picks.PAGE_SIZE, (mode, size)
            assert shown[0].undo.x() < page.hidden_picks.width() // 2 + 200, (mode, size)
        for size in ((1180, 820), (1280, 800)):
            win.resize(*size)
            pump(150)
            for bar in page.findChildren(QScrollBar):
                if bar.orientation() == Qt.Orientation.Horizontal and bar.isVisible():
                    assert bar.maximum() == 0, (mode, size)


def test_a_long_list_builds_widgets_for_the_page_in_front_only(qtbot, monkeypatch):
    """500 hidden titles took 0.4 s to build each time Settings reloaded: only a page of
    rows gets widgets (more when paged to), and the rest are data."""
    from taste.desktop.hidden_card import HiddenPicksCard
    from taste.recommend import Hidden
    from taste.secrets_store import SecretStore
    from tests.fake_images import FakeImageSession

    ctx = AppContext(store=SecretStore(backend=FakeKeyring()), image_session=FakeImageSession())
    from taste import profiles

    profiles.create("me", "Me")
    found = [
        Hidden("anime", f"k{i}", f"Example {i}", "Anime", "2026-11-01 10:00:00") for i in range(500)
    ]
    monkeypatch.setattr(recommend, "hidden_titles", lambda conn, include_nsfw: (found, 0))
    card_ = HiddenPicksCard(ctx)
    qtbot.addWidget(card_)
    card_.set_profile("me")
    card_.refresh()
    try:
        assert len(card_.rows) == 500
        assert sum(row.built for row in card_.rows) == card_.PAGE_SIZE
        assert [row.title.text() for row in card_.visible_rows()][:2] == ["Example 0", "Example 1"]
        card_.go_to(1)  # the next page gets its widgets when it is first shown
        assert sum(row.built for row in card_.rows) == 2 * card_.PAGE_SIZE
        assert card_.visible_rows()[0].title.text() == "Example 15"
    finally:
        ctx.shutdown()
