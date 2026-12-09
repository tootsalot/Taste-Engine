"""More like this in the window: the button on For You's panel and on a details sheet, the
tab showing the results under "More like X", and Back to For You bringing the list back.
Real widgets, offscreen Qt, the fake MAL and Last.fm of tests/test_for_you.py."""

from PySide6.QtCore import Qt

from taste.desktop import sheets
from taste.desktop.for_you import like_score_text
from taste.desktop.item_dialog import open_item
from taste.recommend import Rec
from taste.search import Hit
from tests.test_for_you import detail, images, refreshed, synced, tiles, window  # noqa: F401


def keys(win, kind):
    return [t.rec.item_key for t in tiles(win, kind)]


def wait_for_results(qtbot, tab):
    qtbot.waitUntil(lambda: tab.like is not None and not tab.note.text().startswith("Finding"),
                    timeout=15000)  # fmt: skip


def test_more_like_this_swaps_the_tab_and_back_brings_the_list(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    tab = page.lists["anime"]
    before = keys(window, "anime")
    card = detail(window, "anime")
    assert card.more_button is not None and card.more_button.text() == "More like this"
    page.more_like("anime", "101", "Example Drama A")
    assert tab.like_bar.isVisibleTo(tab) and tab.like_title.text() == "More like Example Drama A"
    wait_for_results(qtbot, tab)
    # MAL's links from Example Drama A, by votes; the show I'm watching stays out.
    assert keys(window, "anime") == ["201", "202", "104"]
    assert tab.note.text() == "3 shows MyAnimeList links to Example Drama A, most similar first."
    first = tiles(window, "anime")[0]
    assert first.score.text() == "8.20"
    shown = detail(window, "anime")
    assert shown.rec.reasons == ["20 people on MAL who liked Example Drama A say to watch it."]
    assert shown.caption.text() == "MAL score" and not shown.chance.isVisible()
    assert page.tabs.tabText(0).startswith("Anime · ")  # the list's count, not the results'
    qtbot.mouseClick(tab.back_button, Qt.MouseButton.LeftButton)
    assert not tab.like_bar.isVisibleTo(tab)
    assert keys(window, "anime") == before
    assert "Example Drama A" not in tab.note.text()


def test_a_result_can_lead_to_more_like_it(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    tab = page.lists["anime"]
    page.more_like("anime", "101", "Example Drama A")
    wait_for_results(qtbot, tab)
    qtbot.mouseClick(detail(window, "anime").more_button, Qt.MouseButton.LeftButton)
    assert tab.like_title.text() == "More like Example Candidate One"
    wait_for_results(qtbot, tab)
    assert tab.recs == []
    assert tab.empty.text() == "MyAnimeList has nothing linked to Example Candidate One yet."


def test_a_reload_while_results_show_keeps_them_and_updates_the_list_behind(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    tab = page.lists["anime"]
    page.more_like("anime", "101", "Example Drama A")
    wait_for_results(qtbot, tab)
    page.reload()
    assert keys(window, "anime") == ["201", "202", "104"]
    qtbot.mouseClick(tab.back_button, Qt.MouseButton.LeftButton)
    assert keys(window, "anime") == ["201", "203", "104", "206"]


def test_the_details_sheet_offers_it_and_opens_for_you(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    refreshed(window, qtbot)
    window.show_page("Dashboard")
    sheet = open_item(window.ctx, window, "me", Hit("anime", 101, "Example Drama A", "", None))
    qtbot.waitUntil(lambda: sheet.loaded, timeout=15000)
    assert sheet.more_button is not None
    qtbot.mouseClick(sheet.more_button, Qt.MouseButton.LeftButton)
    assert sheets.host_in(sheets.container_for(window)).sheet is None
    assert window.stack.currentWidget() is window.for_you
    tab = window.for_you.lists["anime"]
    assert window.for_you.tabs.currentWidget() is tab
    wait_for_results(qtbot, tab)
    assert keys(window, "anime") == ["201", "202", "104"]


def test_a_track_sheet_does_not_offer_it(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    sheet = open_item(window.ctx, window, "me", Hit("track", 1, "Example Track", "", None))
    assert sheet.more_button is None


def test_music_cards_offer_it_for_the_artist(window, qtbot):  # noqa: F811
    synced(window, qtbot)
    refreshed(window, qtbot)
    page = window.for_you
    page._switch_to("music_rediscover")
    card = detail(window, "music_rediscover")
    assert card.more_button is not None
    qtbot.mouseClick(card.more_button, Qt.MouseButton.LeftButton)
    assert page.tabs.currentWidget() is page.lists["music_discover"]
    tab = page.lists["music_discover"]
    assert tab.like_title.text() == f"More like {card.rec.title}"
    wait_for_results(qtbot, tab)


def test_like_score_text():
    like = {"like": {"seed": "X", "medium": "anime"}}
    assert like_score_text("anime", Rec("anime", "1", "A", score=8.04, facts=like)) == (
        "8.04",
        "MAL score",
    )
    assert like_score_text("film", Rec("film", "1", "A", score=7.1, facts=like)) == (
        "7.1",
        "TMDB score",
    )
    assert like_score_text("book", Rec("book", "1", "A", score=4.1, facts=like)) == (
        "4.10★",
        "Hardcover average",
    )
    assert like_score_text(
        "music_discover", Rec("artist", "a", "A", facts={"best_match": 0.9})
    ) == (
        "90%",
        "Last.fm match",
    )
    assert like_score_text("anime", Rec("anime", "1", "A", facts=like)) == (
        "-",
        "no crowd score yet",
    )
