"""The Dashboard: art, scores, genre lean, and the sync strip. Real widgets, fake APIs."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt

from taste import activity, runner
from taste.desktop import theme
from taste.desktop.dashboard import SHELF_MAX
from taste.desktop.dashboard_cards import finished_tip
from taste.desktop.main_window import PAGES
from taste.desktop.plots import LeanBar
from taste.overview import FinishedShow
from tests import test_for_you
from tests.fake_images import image_bytes
from tests.fake_recs import MAL_CDN
from tests.test_desktop import MAL_KEY, set_up_profile
from tests.test_for_you import synced

# The For You world (fake MAL, Last.fm, and images), shared as fixtures.
images = test_for_you.images
window = test_for_you.window


def captions(shelf):
    return [(item.title.text(), item.caption.text()) for item in shelf.items]


def test_before_a_sync_every_card_says_what_fills_it(window):
    window.new_profile(("me", "Me"))
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    dash = window.dashboard
    assert dash.sync_button.text() == "Sync everything"
    # Nothing connected yet: the arrow's menu points to Settings instead.
    assert [a.text() for a in dash.sync_menu.actions()] == ["Add your sources in Settings"]
    # No dash rendered as a giant bar: the number hides until there's a score.
    assert dash.crowd.shown() == {}  # no number until a source has data
    assert "Sync a source" in dash.crowd.empty.text() and not dash.crowd.empty.isHidden()
    assert dash.score_chart.values == [] and dash.score_chart.empty_text == "No scores yet"
    assert dash.recent.items == [] and "Sync MyAnimeList" in dash.recent.empty.text()
    assert dash.repeat.items == [] and "Sync Last.fm" in dash.repeat.empty.text()
    assert "Sync MyAnimeList" in dash.genres.empty.text()
    assert dash.strip.text.text() == "Nothing synced yet. Add your sources in Settings."
    assert dash.log.isHidden() and dash.strip.toggle.isHidden()
    # With nothing synced, a getting-started panel fills the page instead of empty cards.
    assert not dash.welcome.isHidden() and dash.recent.isHidden()
    assert set(dash.welcome.buttons) == {"Open Settings", "Sync everything"}
    dash.welcome.buttons["Open Settings"].click()
    assert window.stack.currentWidget() is window.settings


def test_a_sync_fills_the_cards(window, qtbot, images):
    images.add(MAL_CDN.format(101), image_bytes(fmt="JPEG"), "image/jpeg")
    synced(window, qtbot)
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    dash = window.dashboard

    shown = dash.crowd.shown()
    assert list(shown) == ["anime", "music"]  # no films or books in this world
    assert shown["anime"] == ("-0.28", "vs MAL · 4 shows")
    assert shown["music"][1] == "of plays outside your top 10 artists"
    assert dash.welcome.isHidden() and not dash.recent.isHidden()
    # This month so far: the ten plays at "now"; the one ten days earlier was in September.
    assert dash.month.tiles["plays"].head.value.text() == "10"
    assert dash.month.top_artist.text() == "Top artist: Example Seed One, 10 plays"
    # No finish dates on the fake list, and its last edits came before the first sync,
    # so no show counts as finished this month.
    assert dash.month.tiles["shows"].isHidden()  # a zero is left out, not shown
    # Ten four-minute plays: 40 minutes, from the track lengths the sync looked up.
    # One line of words per tile (the owner, 2026-11-28): the hours share the plays line.
    assert dash.month.tiles["plays"].head.caption.text() == "plays · under an hour of music"
    assert dash.week_chart.values[-1] == 10 and dash.week_chart.partial_last
    tip = dash.crowd.cells["anime"].toolTip()
    assert "lower than MAL on" in tip and "rounded to a whole number" in tip
    assert dash.score_chart.values == [0, 0, 0, 0, 1, 0, 1, 1, 1, 0]
    assert dash.score_chart.value_labels  # each bar shows its count
    eight = dash.score_chart.bar_rects()[7]
    assert dash.score_chart.tip_at(eight.center().x()) == "8: 1 show"  # just that bar
    assert dash.score_chart.toolTip() == ""

    # The fake list has no finish dates, so all four share the same last edit time.
    assert captions(dash.recent) == [
        ("Example Action F", "You 8 · MAL 7.60"),
        ("Example Comedy B", "You 5 · MAL 7.00"),
        ("Example Drama A", "You 9 · MAL 8.00"),
        ("Example Mixed C", "You 7 · MAL 7.50"),
    ]
    drama = dash.recent.items[2]
    assert drama.title.textFormat() == Qt.TextFormat.PlainText
    window.resize(1600, 900)  # posters load once they're on screen
    window.show()
    qtbot.waitExposed(window)
    qtbot.waitUntil(drama.art.has_picture, timeout=5000)

    # Only Seed One's album was played in the last 30 days (Old Days was 400 days ago).
    assert captions(dash.repeat) == [("Seed One LP", "Example Seed One\n10 plays")]
    assert "Last.fm" in dash.repeat.toolTip()

    # Same numbers as the Reports page: against the MAL community.
    assert dash.genres.rows("generous") == [("Action", "+0.40"), ("Drama", "+0.25")]
    assert dash.genres.rows("harsh") == [("Comedy", "-1.25")]
    assert dash.genres.headings() == ["Furthest above MAL", "Furthest below MAL"]
    assert dash.genres.usual == -0.28  # the dashed "usual" line


def test_shelves_fill_the_width_and_download_only_what_shows(window, qtbot, images):
    window.new_profile(("me", "Me"))
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    window.resize(1000, 800)
    window.show()
    qtbot.waitExposed(window)
    window.dashboard.show_cards(True)  # a new profile shows the getting-started panel
    qtbot.wait(100)  # let the cards take their place first
    shelf = window.dashboard.recent
    urls = [MAL_CDN.format(300 + i) for i in range(SHELF_MAX)]
    shelf.set_items([(url, f"Show {i}", "You 8", "") for i, url in enumerate(urls)], "")

    def showing():
        return sum(item.isVisible() for item in shelf.items)

    narrow = showing()
    assert 3 <= narrow < SHELF_MAX  # as many as fit, not all of them
    qtbot.waitUntil(lambda: len(images.urls()) == narrow, timeout=5000)
    qtbot.wait(100)
    assert set(images.urls()) == set(urls[:narrow])  # hidden ones never download

    window.resize(1700, 800)  # a wider window shows more, and those load now
    qtbot.waitUntil(lambda: showing() > narrow, timeout=3000)
    qtbot.waitUntil(lambda: set(images.urls()) == set(urls[: showing()]), timeout=5000)


def test_long_titles_end_in_an_ellipsis_under_a_poster(window):
    window.new_profile(("me", "Me"))
    shelf = window.dashboard.recent
    long_title = "That Time I Got Reincarnated as a Slime Season 3 Part 2"
    shelf.set_items([(None, long_title, "You 8 · MAL 8.10", "")], "")
    item = shelf.items[0]
    lines = item.title.text().split("\n")
    assert len(lines) == 2 and lines[1].endswith("…")
    assert long_title in item.toolTip()  # the whole title is still a hover away


def test_the_log_stays_folded_and_opens_when_asked(window, qtbot):
    set_up_profile(window)
    dash = window.dashboard
    with qtbot.waitSignal(dash.sync_finished, timeout=15000):
        dash.start_sync("all")
        # The status line and progress bar show the sync; the log waits to be asked.
        assert dash.log.isHidden() and not dash.progress.isHidden()
        assert not dash.strip.toggle.isHidden()
    assert dash.log.isHidden() and dash.progress.isHidden()
    assert dash.strip.dot.property("state") == "ok"
    # Synced together, so said once; hovering names each source.
    text = dash.strip.text.text()
    assert text.startswith("Everything synced ") and "UTC" not in text
    tip = dash.strip.text.toolTip()
    assert "MyAnimeList synced " in tip and "Last.fm synced " in tip

    toggle = dash.strip.toggle
    assert not toggle.isHidden() and toggle.text() == "Show log"
    qtbot.mouseClick(toggle, Qt.MouseButton.LeftButton)
    assert not dash.log.isHidden() and toggle.text() == "Hide log"
    qtbot.mouseClick(toggle, Qt.MouseButton.LeftButton)
    assert dash.log.isHidden()


def test_a_sync_with_problems_says_so_on_the_status_line(window, qtbot):
    set_up_profile(window)
    window.settings.sources.remove_source("mal")
    dash = window.dashboard
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        dash.start_sync("mal")
    assert blocker.args[0] == {"mal": False}
    assert dash.log.isHidden()  # folded; Show log has what happened
    log = dash.log.toPlainText()
    assert "Problem: MyAnimeList sync failed. Why: MyAnimeList needs: " in log
    assert "Summary: 1 problem during this sync." in log
    assert dash.strip.toggle.text() == "Show log" and not dash.strip.toggle.isHidden()
    assert dash.strip.dot.property("state") == "error"
    assert dash.strip.text.property("role") == "error"  # the line itself turns red
    assert "problems" in dash.strip.text.text()
    with qtbot.waitSignal(dash.sync_finished, timeout=15000):
        window.settings.sources.rows["mal"].key.setText(MAL_KEY)
        window.settings.sources.save_source("mal")
        dash.start_sync("mal")
    assert dash.strip.text.property("role") == "muted"  # back to normal once it works


def test_the_sync_menu_lists_each_connected_source(window, qtbot):
    set_up_profile(window)  # MyAnimeList and Last.fm
    dash = window.dashboard
    menu = {a.text(): a for a in dash.sync_menu.actions()}
    # Quick and full first, a separator, then TMDB and Hardcover aren't connected.
    assert list(menu) == [
        "Quick sync (new and changed)",
        "Full sync (refresh details)",
        "",
        "MyAnimeList",
        "Last.fm",
    ]
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        menu["Last.fm"].trigger()
        assert not dash.sync_button.isEnabled()
    assert blocker.args[0] == {"lastfm": True}  # that one source only
    assert dash.sync_button.isEnabled()
    text = dash.strip.text.text()
    assert text.startswith("Last.fm synced ") and text.endswith("MyAnimeList: never synced.")


def test_quick_sync_runs_every_source_and_recomputes_suggestions_without_fetching(
    window, qtbot, monkeypatch
):
    set_up_profile(window)
    dash = window.dashboard
    seen = []
    original = runner.refresh_recommendations

    def record(*args, **kwargs):
        seen.append(kwargs.get("fetch", True))
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "refresh_recommendations", record)
    quick = next(a for a in dash.sync_menu.actions() if a.text().startswith("Quick"))
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        quick.trigger()
        assert dash.worker.quick
    assert blocker.args[0] == {"mal": True, "lastfm": True}
    assert seen == [False]


def test_poster_tooltips_name_the_main_title_when_the_card_shows_english():
    show = FinishedShow("In English", "Romaji Title", "2026-01-01 00:00:00", 8, 7.6, None)
    assert finished_tip(show) == "In English\nRomaji Title\nYou 8 · MAL 7.60"
    assert finished_tip(replace(show, title="Romaji Title")) == ""  # default tooltip


def test_lean_bars_put_zero_where_the_data_needs_it(qtbot):
    # All below the crowd (a harsh critic): zero sits at the right edge, bars grow left.
    harsh = LeanBar(-1.0, low=-2.0, high=0.0)
    qtbot.addWidget(harsh)
    harsh.resize(204, 14)
    rect = harsh.bar_rect()
    assert rect.right() == pytest.approx(202) and rect.width() == pytest.approx(100)
    # Mixed signs: zero in proportion, positive bars grow right.
    mixed = LeanBar(0.5, low=-1.0, high=1.0)
    qtbot.addWidget(mixed)
    mixed.resize(204, 14)
    rect = mixed.bar_rect()
    assert rect.left() == pytest.approx(102) and rect.width() == pytest.approx(50)
    assert LeanBar(0.0, low=0.0, high=0.0).bar_rect().isEmpty()


def test_stylesheet_shows_keyboard_focus_and_draws_control_arrows():
    for rule in (
        "QPushButton:focus",
        'QPushButton[role="link"]:focus',
        "QSpinBox::up-button",
        "QComboBox::drop-down",
    ):
        assert rule in theme.STYLESHEET
    # Qt frames each status bar item, which drew a stray line after the version text.
    assert "QStatusBar" not in theme.STYLESHEET  # 2.4: no status bar


def test_scroll_bars_are_thin_with_no_default_groove():
    sheet = theme.STYLESHEET
    # Unstyled, Qt fills the track around the handle with a gray dotted pattern.
    assert "QScrollBar::add-page" in sheet and "QScrollBar::sub-page" in sheet
    assert "QScrollBar::handle:vertical:hover" in sheet


# -- This month's top artist and top show ------------------------------------------------


def month_glance(*, shows=3, books=2, films=4, artist=True, show=True, mal_id=301):
    """A made-up month, to put in the card without a database."""
    period = activity.Period("month", "2026-11")
    top = (
        activity.Finished(
            1, "Example Plain Drama With A Long Title", "2026-11-03", 9.0, 8.1, None, 12, 1440,
            mal_id=mal_id,
        )
        if show
        else None
    )  # fmt: skip
    return activity.Glance(
        period,
        plays=1234,
        hours=activity.Hours(80.0, 1.0),
        shows_finished=shows,
        top_artist=("Example Seed One", 410) if artist else None,
        top_show=top,
        books=books,
        films=films,
    )


def month_card(window, qtbot, width):
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from taste.desktop.dashboard_cards import MonthCard

    holder = QWidget()
    qtbot.addWidget(holder)
    box = QVBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    card = MonthCard(window.ctx)
    box.addWidget(card)
    holder.resize(width, 260)
    holder.show()
    qtbot.waitExposed(holder)
    return holder, card


def center_x(widget, card):
    return widget.mapTo(card, widget.rect().center()).x()


def test_top_artist_and_show_are_centered_on_their_own_tiles(window, qtbot):
    """One row and two by two, two tiles and four: each line is in the middle of the tile
    above it (the owner, 2026-11-28)."""
    seen = set()
    for tiles in ("two", "four"):
        for width in (380, 520, 700, 900, 1200, 1700, 2400, 3400):
            holder, card = month_card(window, qtbot, width)
            glance = month_glance() if tiles == "four" else month_glance(books=0, films=0)
            card.set_glance(glance)
            qtbot.wait(20)
            seen.add(card.columns)
            for tile, pick in (("plays", card.top_artist), ("shows", card.top_show)):
                assert pick.isVisible(), (tiles, width)
                gap = center_x(card.tiles[tile], card) - center_x(pick, card)
                assert abs(gap) <= 2, (tiles, width, card.columns, tile, gap)
                # Straight under its own tile, and inside the card.
                above = card.tiles[tile].geometry().bottom()
                assert pick.mapTo(card, pick.rect().topLeft()).y() > above
                assert pick.mapTo(card, pick.rect().topLeft()).x() >= 0
                assert pick.mapTo(card, pick.rect().bottomRight()).x() <= card.width()
            # Nothing under the books and films tiles.
            assert set(card.slots) == {"plays", "shows"}
            holder.close()
    assert {2, 4} <= seen  # both layouts were checked


def test_top_pick_has_its_picture_label_name_and_count(window, qtbot):
    holder, card = month_card(window, qtbot, 1400)
    card.set_glance(month_glance())
    artist, show = card.top_artist, card.top_show
    assert artist.caption.text() == "Top artist" and show.caption.text() == "Top show"
    assert artist.name.text() == "Example Seed One" and artist.detail.text() == "410 plays"
    assert show.detail.text() == "You gave it 9"
    assert artist.text() == "Top artist: Example Seed One, 410 plays"
    assert show.art.letter == "E" and artist.art.letter == "E"  # the lettered placeholder
    assert artist.art.art_size.width() == artist.art.art_size.height()  # a cover
    assert show.art.art_size.height() > show.art.art_size.width()  # a poster
    # Plain text, and the whole sentence in the tooltip where a name is cut short.
    assert artist.name.textFormat() == Qt.TextFormat.PlainText
    holder.resize(520, 260)
    card.set_glance(month_glance())
    qtbot.wait(20)
    assert "Example Plain Drama With A Long Title" in show.name.toolTip()
    one = month_glance(artist=True)
    card.set_glance(replace(one, top_artist=("Solo", 1)))
    assert card.top_artist.detail.text() == "1 play"


def test_top_pick_names_are_readable_on_the_card():
    from PySide6.QtGui import QColor

    from taste.desktop.dashboard_cards import tinted

    def luminance(color):
        def channel(v):
            v /= 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        r, g, b, _ = color.getRgb()
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

    card = luminance(QColor(theme.SURFACE))
    for hue in (theme.CORAL, theme.LILAC, theme.AMBER, theme.TEAL):
        name = luminance(tinted(hue))
        assert (name + 0.05) / (card + 0.05) >= 4.5, hue
        assert tinted(hue) != QColor(theme.TEXT)  # it does lean toward the medium's color


def test_top_picks_without_data_say_so_and_do_not_click(window, qtbot):
    holder, card = month_card(window, qtbot, 1400)
    card.set_glance(month_glance(artist=False, show=False))
    assert card.slots["plays"].text() == "No plays yet"
    assert card.slots["shows"].text() == "No scored shows yet"
    assert card.top_artist.isHidden() and card.top_show.isHidden()
    # A show with no MAL id (nothing to open) shows its words but is not a link.
    card.set_glance(month_glance(mal_id=None))
    assert not card.top_show.isHidden() and card.top_show.hit is None
    assert card.top_show.focusPolicy() == Qt.FocusPolicy.NoFocus
    picks = []
    card.picked.connect(picks.append)
    qtbot.mouseClick(card.top_show, Qt.MouseButton.LeftButton)
    assert picks == []


def test_clicking_a_top_pick_opens_its_details(window, qtbot):
    holder, card = month_card(window, qtbot, 1400)
    card.set_glance(month_glance())
    picks = []
    card.picked.connect(picks.append)
    qtbot.mouseClick(card.top_artist, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(card.top_show, Qt.MouseButton.LeftButton)
    artist, show = picks
    assert (artist.medium, artist.key) == ("artist", "Example Seed One")
    assert (show.medium, show.key) == ("anime", 301)
    assert card.top_artist.focusPolicy() == Qt.FocusPolicy.TabFocus  # Enter and Space too
    picks.clear()
    qtbot.keyClick(card.top_show, Qt.Key.Key_Return)
    assert [h.key for h in picks] == [301]


def test_the_dashboards_top_artist_opens_the_real_details_window(window, qtbot, images):
    from taste.desktop.item_dialog import ItemDialog

    synced(window, qtbot)
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    dash = window.dashboard
    assert dash.month.top_artist.hit is not None
    qtbot.mouseClick(dash.month.top_artist, Qt.MouseButton.LeftButton)
    dialog = window.findChild(ItemDialog)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.loaded, timeout=10000)
    assert dialog.heading.text() == "Example Seed One"
    dialog.close()
