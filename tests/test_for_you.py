"""The For You page: real widgets, offscreen Qt, fake APIs and images, temp data folder."""

import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import QLabel, QWidget

from taste import recommend, settings
from taste.desktop.context import AppContext
from taste.desktop.for_you import (
    LISTS,
    RecCard,
    chance_text,
    columns_for,
    model_note,
    model_tip,
    safe_link,
    score_text,
)
from taste.desktop.main_window import PAGES, MainWindow
from taste.http_client import HttpClient
from taste.recommend import Rec
from taste.secrets_store import SecretStore
from tests.conftest import FakeKeyring, FakeTransport
from tests.fake_images import FakeImageSession, image_bytes
from tests.fake_recs import (
    LASTFM_CDN,
    NOW,
    FakeDeezer,
    FakeLastfmApi,
    FakeMal,
    listening_history,
)
from tests.test_desktop import set_up_profile
from tests.test_enrich import NOW_DT
from tests.test_lastfm_sync import FakeLastfm


@pytest.fixture
def images():
    QPixmapCache.clear()
    session = FakeImageSession()
    session.add(
        "https://cdn.myanimelist.net/images/anime/1/201.jpg", image_bytes(fmt="JPEG"), "image/jpeg"
    )
    yield session
    QPixmapCache.clear()


class WindowWatcher(QObject):
    """Records every widget shown as its own window, apart from the ones meant to be.

    A widget shown before it has a parent becomes a real top-level window: on Windows
    it flashes up as an empty little window with a title bar until it's reparented.
    """

    EXPECTED = ("MainWindow", "QMenu", "QTipLabel", "QMessageBox")

    def __init__(self) -> None:
        super().__init__()
        self.stray: list[str] = []

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt naming)
        if (
            event.type() == QEvent.Type.Show
            and isinstance(obj, QWidget)
            and obj.isWindow()
            and type(obj).__name__ not in self.EXPECTED
        ):
            text = obj.text() if hasattr(obj, "text") else None
            self.stray.append(type(obj).__name__ + (f" {text!r}" if text is not None else ""))
        return False


@pytest.fixture
def stray_windows(qapp):
    watcher = WindowWatcher()
    qapp.installEventFilter(watcher)
    yield watcher.stray
    qapp.removeEventFilter(watcher)


@pytest.fixture
def window(qtbot, images):
    mal = FakeMal()
    recent = FakeLastfm()
    recent.scrobbles = listening_history()
    music = FakeLastfmApi(recent)
    photos = FakeDeezer()  # knows nobody: suggested artists keep their placeholder

    def handler(url, params):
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


def synced(win, qtbot):
    set_up_profile(win)
    with qtbot.waitSignal(win.dashboard.sync_finished, timeout=15000):
        win.dashboard.start_sync("all")
    return win


def refreshed(win, qtbot):
    page = win.for_you
    with qtbot.waitSignal(page.refresh_finished, timeout=15000) as blocker:
        assert page.start_refresh() is not None
    return blocker.args[0]


def tiles(win, kind):
    return win.for_you.lists[kind].tiles


def detail(win, kind):
    """The panel showing the selected suggestion in full."""
    return win.for_you.lists[kind].detail


def texts(card, role):
    return [w.text() for w in card.findChildren(QLabel) if w.property("role") == role]


def test_for_you_is_second_in_the_sidebar(window):
    assert PAGES.index("For You") == 1
    window.new_profile(("me", "Me"))
    window.sidebar.setCurrentRow(1)
    assert window.stack.currentWidget() is window.for_you
    page = window.for_you
    assert page.updated.text() == "Never refreshed"
    assert page.status.isHidden()  # no empty band between the heading and the tabs
    assert "Sync MyAnimeList, then press Refresh" in page.lists["anime"].empty.text()
    assert page.lists["anime"].note.text() == ""


def test_refresh_runs_in_the_background_and_fills_the_cards(window, qtbot):
    synced(window, qtbot)
    window.sidebar.setCurrentRow(PAGES.index("For You"))
    page = window.for_you
    with qtbot.waitSignal(page.refresh_finished, timeout=15000) as blocker:
        page.start_refresh()
        # While it runs: the button and the sync buttons wait, the progress bar shows.
        assert not page.refresh_button.isEnabled()
        assert not window.dashboard.sync_button.isEnabled()
        assert not page.progress.isHidden()
        assert not window.profile_picker.isEnabled()
    assert blocker.args[0] == {
        "anime": 4,
        "music_discover": 4,
        "music_rediscover": 1,
        "film": 0,
        "tv": 0,
        "book": 0,
        "everything": 0,
    }
    assert page.refresh_button.isEnabled()
    assert window.dashboard.sync_button.isEnabled()
    assert page.progress.isHidden()
    assert "Recommendations ready" in page.status.text()
    assert not page.status.isHidden()
    assert page.updated.text().startswith("Updated ")
    assert "UTC" not in page.updated.text()  # in the profile's time zone, in plain words

    anime = tiles(window, "anime")
    assert [t.rec.item_key for t in anime] == ["201", "203", "104", "206"]
    # The whole score you would most likely give (MAL scores are whole numbers).
    assert anime[0].score.text() == "8" and anime[0].property("selected")
    # The first suggestion is open in the panel: everything the old card said, and more room.
    first = detail(window, "anime")
    assert first.rec.item_key == "201"
    assert first.title.text() == "Example Candidate One"
    assert first.score.text() == "8"
    assert first.caption.text() == "You'd probably give it this (8.2). People on MAL gave it 8.20."
    assert first.chance.isHidden()  # four scored shows are too few to estimate it
    assert first.open_button.text() == "Open on MyAnimeList"
    assert texts(first, "reason") == [
        "You loved Example Drama A and really liked Example Action F. This one is a lot like them.",
        "You often like drama anime.",
    ]
    # The numbers behind the reason are on the panel itself, and a hover away.
    assert "20 MAL users who liked Example Drama A recommend this." in texts(first, "caption")
    assert "20 MAL users who liked Example Drama A recommend this." in first.toolTip()
    qtbot.mouseClick(anime[2], Qt.MouseButton.LeftButton)  # click a tile: it opens instead
    assert detail(window, "anime").rec.item_key == "104"
    assert anime[2].property("selected") and not anime[0].property("selected")
    assert texts(detail(window, "anime"), "badge") == ["On your Plan to Watch"]
    assert page.tabs.tabText(0) == "Anime · 4"


def test_tiles_take_as_many_columns_as_fit(window, qtbot):
    tile = 150 + 2 * 8 + 10  # picture, padding, and the gap
    assert [columns_for(w) for w in (100, tile * 3, tile * 8)] == [1, 3, 8]
    synced(window, qtbot)
    refreshed(window, qtbot)
    window.sidebar.setCurrentRow(PAGES.index("For You"))
    tab = window.for_you.lists["anime"]

    def rows_and_columns():
        return [tab.grid.getItemPosition(tab.grid.indexOf(t))[:2] for t in tab.tiles]

    window.resize(2560, 1400)  # the full-screen size this was designed for
    window.show()
    qtbot.waitExposed(window)
    qtbot.waitUntil(lambda: tab.columns >= 4, timeout=3000)
    assert rows_and_columns() == [(0, 0), (0, 1), (0, 2), (0, 3)]
    assert not tab.panel.isHidden()  # the selected one, in full, beside the grid
    window.resize(1100, 800)  # narrower: the same tiles, fewer to a row
    qtbot.waitUntil(lambda: tab.columns < 4, timeout=3000)
    assert rows_and_columns()[tab.columns] == (1, 0)


def test_music_tabs_build_when_shown_and_carry_the_scope_note(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    discover = page.lists["music_discover"]
    # Made in the background (so switching to the list is instant); pictures wait for a look.
    qtbot.waitUntil(lambda: len(discover.tiles) == len(discover.recs) > 0, timeout=3000)
    page.tabs.setCurrentWidget(discover)
    assert [t.rec.title for t in discover.tiles][:2] == ["Example New X", "Example Dismissed Z"]
    # The closest seed (80%), not the model's match that ranks it (the best is 1.00).
    assert discover.tiles[0].score.text() == "80%"
    assert discover.detail.score.text() == "80%"
    assert discover.detail.caption.text() == "Strong match"
    assert "Match strength 1.00" in discover.detail.toolTip()
    assert discover.detail.open_button.text() == "Open on Last.fm"
    assert "Desktop listening only" in discover.note.text()
    page.tabs.setCurrentWidget(page.lists["music_rediscover"])
    rediscover = page.lists["music_rediscover"]
    assert [t.rec.title for t in rediscover.tiles] == ["Example Old Favorite"]
    assert rediscover.tiles[0].score.text() == "20 plays"
    assert rediscover.detail.score.text() == "20"
    assert "Desktop listening only" in rediscover.note.text()


def test_posters_load_in_the_background(window, qtbot, images):
    synced(window, qtbot)
    refreshed(window, qtbot)
    first = tiles(window, "anime")[0]
    qtbot.waitUntil(first.art.has_picture, timeout=5000)
    qtbot.waitUntil(detail(window, "anime").art.has_picture, timeout=5000)
    # Suggestions without a downloadable picture keep their placeholder letter.
    qtbot.waitUntil(window.ctx.art.is_idle, timeout=5000)
    assert not tiles(window, "anime")[1].art.has_picture()
    # Only known hosts (the Dashboard asks for album covers too), and nothing for
    # the music tabs, which nobody has opened yet.
    urls = images.urls()
    hosts = ("https://cdn.myanimelist.net/", "https://lastfm.freetls.fastly.net/")
    assert urls and all(url.startswith(hosts) for url in urls)
    assert LASTFM_CDN.format("newx") not in urls


def test_not_interested_hides_a_card_for_good(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    tab = page.lists["anime"]
    tab.select(1)
    assert detail(window, "anime").rec.item_key == "203"
    qtbot.mouseClick(detail(window, "anime").dismiss_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(window.ctx.writes.idle, timeout=15000)
    assert [t.rec.item_key for t in tiles(window, "anime")] == ["201", "104", "206"]
    assert detail(window, "anime").rec.item_key == "104"  # the next one opens in its place
    assert page.tabs.tabText(0) == "Anime · 3"
    assert "Hidden Example Drama A Season 2" in page.status.text()
    refreshed(window, qtbot)  # and it stays hidden after a refresh
    assert "203" not in [t.rec.item_key for t in tiles(window, "anime")]


def test_open_link_goes_to_the_browser(window, qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(
        "taste.desktop.for_you.QDesktopServices.openUrl", lambda url: opened.append(url.toString())
    )
    synced(window, qtbot)
    refreshed(window, qtbot)
    qtbot.mouseClick(detail(window, "anime").open_button, Qt.MouseButton.LeftButton)
    assert opened == ["https://myanimelist.net/anime/201"]
    assert not window.for_you.open_link("https://example.com/phish")
    assert opened == ["https://myanimelist.net/anime/201"]


def test_changing_a_rec_setting_recomputes_without_the_network(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    # The Tune panel saves a list setting, then asks for the same recompute Settings did.
    conn = window.ctx.connect("me")
    settings.set_value(conn, "rec_include_plan_to_watch", False)
    conn.close()
    with qtbot.waitSignal(page.refresh_finished, timeout=15000) as blocker:
        page.settings_saved.emit(["rec_include_plan_to_watch"])
    assert blocker.args[0]["anime"] == 3
    assert "104" not in [t.rec.item_key for t in tiles(window, "anime")]

    # Other settings don't trigger a recompute.
    window.settings.inputs["top_n_all_time"].setValue(40)
    assert window.settings.save_settings()
    assert not page.is_refreshing()


def test_a_list_saved_before_3_0_comes_back_from_the_cache(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    # 2.5 saved anime runs without the adult-visibility stamp, so 3.0 holds them back.
    conn = window.ctx.connect(window.current_profile())
    try:
        conn.execute("UPDATE rec_runs SET params_json = '{}' WHERE kind = 'anime'")
    finally:
        conn.close()
    window.show()  # the page notices when it's shown
    window.show_page("Dashboard")
    page.reload()
    assert page.withheld and not tiles(window, "anime")
    assert not page.is_refreshing()  # off screen it waits, so a launch sync isn't blocked
    with qtbot.waitSignal(page.refresh_finished, timeout=15000) as blocker:
        window.show_page("For You")
    assert blocker.args[0]["anime"] == 4
    assert not page.withheld and len(tiles(window, "anime")) == 4
    page.reload()
    assert not page.is_refreshing()


@pytest.mark.parametrize("old_version", ["3.0", "4.0-dev"])
def test_old_everything_run_opens_and_rebuilds_once_from_cache(
    window, qtbot, monkeypatch, old_version
):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    old_title = "Invented old cross pick"
    conn = window.ctx.connect(window.current_profile())
    try:
        old_run = recommend.save_run(
            conn,
            "everything",
            [
                Rec(
                    "anime",
                    "anime:99999",
                    old_title,
                    score=8,
                    facts={"medium": "anime", "source_item_key": "99999", "list_kind": "anime"},
                )
            ],
            {"experimental": True},
        )
        if old_version == "3.0":
            conn.execute("UPDATE rec_runs SET params_json = '{}' WHERE rec_run_id = ?", (old_run,))
        old_count = conn.execute(
            "SELECT COUNT(*) FROM rec_runs WHERE kind = 'everything'"
        ).fetchone()[0]
        assert recommend.withheld(conn, "everything")
        assert recommend.latest(conn, "everything") == ([], {}, None)
    finally:
        conn.close()

    window.show()
    window.show_page("Dashboard")
    page.reload()
    page.switch.buttons["everything"].click()
    tab = page.lists["everything"]
    assert page.withheld and not tab.all_recs and not tab.tiles
    assert not page.is_refreshing()
    starts = []
    start_refresh = page.start_refresh

    def start_cached_refresh(fetch=True):
        starts.append(fetch)
        return start_refresh(fetch=fetch)

    def refuse_network_client(*args, **kwargs):
        raise AssertionError("An old cross-media run must rebuild without a network client")

    monkeypatch.setattr(page, "start_refresh", start_cached_refresh)
    monkeypatch.setattr(window.ctx, "client_factory", refuse_network_client)
    with qtbot.waitSignal(page.refresh_finished, timeout=15000):
        window.show_page("For You")
    assert starts == [False]
    assert page.worker.recs_kwargs["fetch"] is False
    assert not page.withheld and not page.is_refreshing()
    assert old_title not in [widget.text() for widget in page.findChildren(QLabel)]
    assert all(rec.title != old_title for rec in tab.all_recs)
    conn = window.ctx.connect(window.current_profile())
    try:
        assert recommend.latest(conn, "everything")[1]["cross_media"] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM rec_runs WHERE kind = 'everything'").fetchone()[0]
            == old_count + 1
        )
        page.reload()
        window.show_page("Dashboard")
        window.show_page("For You")
        page.reload()
        assert starts == [False] and not page.is_refreshing()
        assert (
            conn.execute("SELECT COUNT(*) FROM rec_runs WHERE kind = 'everything'").fetchone()[0]
            == old_count + 1
        )
    finally:
        conn.close()


def test_rec_settings_moved_to_the_tune_panel(window):
    window.new_profile(("me", "Me"))
    panel = window.for_you.panel
    moved = {k for k in recommend.REC_SETTINGS if k.startswith("rec_") or k == "film_prior_votes"}
    # Plan to Watch is the panel's own filter now; the old setting only seeds it.
    assert moved - {"rec_include_plan_to_watch"} <= set(panel.inputs)
    assert not moved & set(window.settings.inputs)
    types = panel.inputs["rec_media_types"]
    assert [box.text() for box in types.boxes.values()] == [
        "TV",
        "Movie",
        "ONA",
        "OVA",
        "Special",
        "TV special",
        "Music",
    ]


def test_unticking_an_anime_type_saves_and_recomputes(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    page.show_tuning(True)
    assert page.panel.inputs["rec_media_types"].value() == ["tv", "movie", "ona", "ova"]
    with qtbot.waitSignal(page.refresh_finished, timeout=15000):
        page.panel.inputs["rec_media_types"].boxes["movie"].setChecked(False)
    conn = window.ctx.connect("me")
    assert settings.get(conn, "rec_media_types") == "tv,ona,ova"
    conn.close()

    # Unticking everything is refused instead of quietly emptying the anime list.
    for box in page.panel.inputs["rec_media_types"].boxes.values():
        box.setChecked(False)
    qtbot.waitUntil(lambda: "at least one" in page.panel.settings_note.text(), timeout=3000)
    conn = window.ctx.connect("me")
    assert settings.get(conn, "rec_media_types") == "tv,ona,ova"
    conn.close()


def test_sync_blocks_refresh(window, qtbot):
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
        assert not window.for_you.refresh_button.isEnabled()
        assert window.for_you.start_refresh() is None
    assert window.for_you.refresh_button.isEnabled()


def test_card_text_is_never_html(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    conn = window.ctx.connect("me")
    conn.execute("UPDATE stg_mal_anime SET title = '<b>bold</b>' WHERE mal_anime_id = 201")
    conn.close()
    with qtbot.waitSignal(window.for_you.refresh_finished, timeout=15000):
        window.for_you.start_refresh(fetch=False)
    title = detail(window, "anime").title
    assert tiles(window, "anime")[0].title.textFormat() == Qt.TextFormat.PlainText
    assert title.textFormat() == Qt.TextFormat.PlainText
    assert title.text() == "<b>bold</b>"


def test_helpers():
    assert safe_link("https://www.last.fm/music/Example") == "https://www.last.fm/music/Example"
    assert safe_link("http://myanimelist.net/anime/1") is None
    assert safe_link("https://myanimelist.net.evil.example/x") is None
    assert safe_link(None) is None
    assert safe_link("https://someone@myanimelist.net/anime/1") is None
    assert safe_link("https://myanimelist.net:8443/anime/1") is None
    assert safe_link("https://myanimelist.net:99999/anime/1") is None  # a bad port, no error
    assert safe_link("https://[myanimelist.net/anime/1") is None
    anime = Rec("anime", "1", "T", score=7.675, facts={"mal_mean": 8.26})
    # The whole score you'd likely give, with the exact prediction beside MAL's mean.
    assert score_text("anime", anime) == (
        "8",
        "You'd probably give it this (7.7). People on MAL gave it 8.26.",
    )
    older = Rec("anime", "1", "T", score=7.675)  # saved before facts existed
    assert score_text("anime", older) == ("8", "You'd probably give it this (7.7).")
    assert score_text("anime", Rec("anime", "1", "T", score=7.44))[0] == "7"
    label = {"match_label": "Strong match", "best_match": 0.9}
    # Two seeds both 90% similar sum to 1.62, but the card shows the closest seed.
    assert score_text("music_discover", Rec("artist", "x", "X", score=1.62, facts=label)) == (
        "90%",
        "Strong match",
    )
    # Runs saved before best_match show the words alone, never the sum as a percentage.
    older = Rec("artist", "x", "X", score=1.62, facts={"match_label": "Strong match"})
    assert score_text("music_discover", older) == ("Strong match", "")
    assert score_text("music_discover", Rec("artist", "x", "X", score=0.95)) == ("Match", "")
    assert score_text("music_rediscover", Rec("artist", "x", "X", score=1234.0)) == (
        "1,234",
        "plays",
    )
    assert score_text("anime", Rec("anime", "1", "T")) == ("-", "")
    assert chance_text(0.684) == "Chance you'd love it (8 or more): 68%"
    assert chance_text(0.5, "book") == "Chance you'd love it (4★ or more): 50%"
    metrics = {"held_out": 87, "community": 1.43, "overall": 1.40, "model": 1.35}
    # Old numeric checks remain readable; the page requests the new plain check.
    assert model_note("anime", metrics).startswith("Usual: recompute")
    assert "off by" not in model_tip("anime", metrics)
    assert settings.BY_KEY["rec_count"].default == 30


def test_sync_everything_also_refreshes_recommendations(window, qtbot):
    set_up_profile(window)
    dash = window.dashboard
    progress = []
    dash.progress.valueChanged.connect(progress.append)
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        dash.start_sync("all")
    assert blocker.args[0] == {"mal": True, "lastfm": True}
    log = dash.log.toPlainText()
    assert "Recommendations: details for shows you liked, 2 of 2" in log
    assert (
        "Recommendations ready: 4 anime, 4 new artists, 1 to rediscover, "
        "0 films, 0 TV shows, 0 books." in log
    )
    window.sidebar.setCurrentRow(PAGES.index("For You"))  # it catches up when shown
    assert window.for_you.tabs.tabText(0) == "Anime · 4"  # For You picked them up
    assert len(tiles(window, "anime")) == 4
    assert progress  # the bar followed the recommendation steps too


def test_no_stray_windows_flash_up(stray_windows, window, qtbot):
    # Building the window, syncing (which refreshes recommendations), refreshing again,
    # and opening every page and tab must never show a widget as its own window.
    synced(window, qtbot)
    refreshed(window, qtbot)
    for row in range(len(PAGES)):
        window.sidebar.setCurrentRow(row)
    for index in range(window.for_you.tabs.count()):
        window.for_you.tabs.setCurrentIndex(index)
    window.reports.refresh()
    assert stray_windows == [], "\n".join(sorted(set(stray_windows)))


def test_a_card_with_every_line_opens_no_window(stray_windows, qtbot, images):
    rec = Rec(
        "anime", "1", "Example Show", "TV · 2020 · 12 eps", 8.1, badge="On your Plan to Watch",
        reasons=["Because you loved Example Drama A."],
        facts={"mal_mean": 8.0, "chance_8_plus": 0.55, "details": ["a number"]},
    )  # fmt: skip
    ctx = AppContext(image_session=images)
    card = RecCard(ctx, "anime", rec)
    qtbot.addWidget(card)
    card.show()  # the card itself is a window here; nothing inside it may be one
    assert not card.chance.isHidden() and not card.caption.isHidden()
    assert stray_windows == ["RecCard"]
    ctx.shutdown()


def test_a_cross_card_with_seed_and_term_labels_opens_no_window(stray_windows, qtbot, images):
    from tests.test_mix_ui import picks

    ctx = AppContext(image_session=images)
    try:
        card = RecCard(ctx, "everything", picks()[1])
        qtbot.addWidget(card)
        card.show()
        assert card.seeds and card.shared_terms
        assert all(widget.parent() is not None for widget in (*card.seeds, *card.shared_terms))
        assert stray_windows == ["RecCard"]
    finally:
        ctx.shutdown()


def test_syncing_one_source_leaves_recommendations_alone(window, qtbot):
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("mal")
    assert "Recommendations" not in window.dashboard.log.toPlainText()
    assert window.for_you.updated.text() == "Never refreshed"


def test_the_panel_says_what_a_pick_is_and_how_popular(window, qtbot):
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    page.tabs.setCurrentWidget(page.lists["anime"])
    card = detail(window, "anime")
    assert card.about.text().startswith("A made-up story about")
    assert "Written by MAL Rewrite" not in card.about.text()
    assert any("members on MAL" in t for t in texts(card, "chip"))
    page.tabs.setCurrentWidget(page.lists["music_discover"])
    card = detail(window, "music_discover")
    assert card.about.text().endswith("is a made-up band & friends.")
    assert texts(card, "chip")[0] == "123.5k listeners on Last.fm"
    assert page.tabs.tabText(page.tabs.indexOf(page.lists["book"])).startswith("Books")


def test_a_tile_laid_out_before_the_grid_has_a_width_asks_for_no_negative_size(qtlog):
    """At launch the grid can size a pick before the panel has a width (0 or 12 px),
    which gave its picture a negative size: dozens of Qt warnings in the terminal."""
    from taste.desktop.context import AppContext
    from taste.desktop.for_you import PosterTile
    from taste.recommend import Rec

    ctx = AppContext(image_session=FakeImageSession())
    tile = PosterTile(ctx, "anime", Rec("anime", "1", "Example Show"), 0)
    for width in (0, 12):
        tile.set_width(width)
    warnings = [r.message for r in qtlog.records if "Negative sizes" in r.message]
    assert warnings == []
    assert tile.art.width() >= 1 and tile.art.height() >= 1
    tile.deleteLater()
    ctx.shutdown()


def test_tv_tab_follows_films_and_dismisses_tv_only(window, qtbot):
    from taste.desktop import theme
    from taste.desktop.for_you import ACCENTS, PORTRAIT

    set_up_profile(window)
    conn = window.ctx.connect("me")
    pick = Rec(kind="tv", item_key="41", title="Example River", score=8.2, facts={"tmdb_mean": 7.8})
    recommend.save_run(conn, "tv", [pick], {"rated": 2})
    recommend.save_run(conn, "film", [Rec(kind="film", item_key="41", title="Example Film")])
    conn.close()
    page = window.for_you
    page.reload()
    assert [page.tabs.tabText(i).split(" · ")[0] for i in range(page.tabs.count())] == [
        "Anime",
        "Discover music",
        "Rediscover",
        "Films",
        "TV",
        "Books",
        "Across media",
    ]
    assert ACCENTS["tv"] == theme.TEAL and "tv" in PORTRAIT
    page.tabs.setCurrentWidget(page.lists["tv"])
    assert page.lists["tv"].detail.score.text() == "8.2"
    assert "People on TMDB gave it 7.8." in page.lists["tv"].detail.caption.text()
    assert "Not enough ratings to check yet" in page.lists["tv"].note.text()
    page.lists["tv"].detail.dismiss_button.click()
    qtbot.waitUntil(window.ctx.writes.idle, timeout=15000)
    conn = window.ctx.connect("me")
    assert recommend.latest(conn, "tv")[0] == []
    assert len(recommend.latest(conn, "film")[0]) == 1
    conn.close()


def test_the_lists_switch_with_a_pill_in_each_mediums_color(window):
    """2.4: the list switch is the app's pill switch; the tab bar stays hidden."""
    from PySide6.QtGui import QColor

    from taste.desktop import theme

    page = window.for_you
    assert page.tabs.tabBar().isHidden()
    assert list(page.switch.buttons) == [kind for kind, _ in LISTS]
    page.switch.buttons["film"].click()
    assert page.tabs.currentWidget() is page.lists["film"]
    assert page.switch.pill.color == QColor(theme.TEAL)
    page.tabs.setCurrentIndex(0)
    assert page.switch.value() == "anime" and page.switch.pill.color == QColor(theme.LILAC)


def test_drawing_a_list_again_keeps_the_tiles_that_did_not_change(window, qtbot):
    """Every tile (and the panel) was built again after each hidden pick and each list a
    refresh saved: 135 ms for a list of 60, with every picture set up again."""
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    tab = page.lists["anime"]
    tab.select(1)
    before = {t.rec.item_key: t for t in tiles(window, "anime")}
    panel = detail(window, "anime")
    page.reload()  # as a refresh does for each list it saves
    after = tiles(window, "anime")
    assert all(before[t.rec.item_key] is t for t in after)
    assert detail(window, "anime") is panel
    assert [t.index for t in after] == list(range(len(after)))
    # Hiding one removes its tile alone; the rest stay, in order, and one is outlined.
    qtbot.mouseClick(panel.dismiss_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(window.ctx.writes.idle, timeout=15000)
    after = tiles(window, "anime")
    assert "203" not in [t.rec.item_key for t in after]
    assert all(before[t.rec.item_key] is t for t in after)
    assert [t.index for t in after] == list(range(len(after)))
    assert [t.property("selected") for t in after] == [False, True, False]
    after[2].clicked.emit(after[2].index)  # a kept tile still opens its own pick
    assert detail(window, "anime").rec.item_key == after[2].rec.item_key


def test_a_changed_pick_gets_a_new_tile(qtbot):
    from taste.desktop.for_you import RecList

    ctx = AppContext(image_session=FakeImageSession())
    tab = RecList("anime")
    qtbot.addWidget(tab)
    first = [Rec("anime", "1", "Example Show", score=8.0), Rec("anime", "2", "Example Film")]
    tab.set_recs(first, True)
    tab.render(ctx, lambda url: None, lambda kind, key: None)
    one, two = tab.tiles
    tab.set_recs([Rec("anime", "1", "Example Show", score=9.0), first[1]], True)
    tab.render(ctx, lambda url: None, lambda kind, key: None)
    assert tab.tiles[0] is not one and tab.tiles[0].score.text() == "9"
    assert tab.tiles[1] is two
    assert tab.detail.rec.score == 9.0  # the panel follows the new numbers too
    ctx.shutdown()


# -- audit fixes, 2026-11-27 ---------------------------------------------------


def test_a_late_result_never_waits_on_the_next_refresh(window, qtbot, monkeypatch):
    """A refresh whose thread had ended let the next one start before its result came;
    the old result then waited on the new refresh, freezing the window until it ended."""
    import threading
    import time

    from taste import runner

    window.new_profile(("me", "Me"))
    page = window.for_you
    release = threading.Event()
    calls = []

    def refresh(conn, profile_id, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            release.wait(10)
        return {"anime": 0}

    monkeypatch.setattr(runner, "refresh_recommendations", refresh)
    first = page.start_refresh(fetch=False)
    first.wait()  # ended, its result not yet delivered
    second = page.start_refresh(fetch=False)
    assert second is not None and second is not first
    timer = threading.Timer(3, release.set)  # the old code waited this long
    timer.start()
    try:
        started = time.monotonic()
        qtbot.wait(50)  # the first result arrives now
        assert time.monotonic() - started < 2
        assert page.worker is second and page.is_refreshing()
    finally:
        release.set()
        timer.cancel()
        second.wait()
        qtbot.wait(50)


def test_a_saved_pick_of_an_unknown_medium_still_shows():
    from taste.desktop.for_you import medium_label

    assert medium_label("anime") == "Anime"
    assert medium_label("music_discover") == "Music"
    assert medium_label("podcast") == "Podcast"
    assert medium_label(None) == "Pick"
