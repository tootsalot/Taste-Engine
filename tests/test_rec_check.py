"""Reports' card on how well For You predicts me (made-up checks)."""

from taste.recommend import comparison
from tests import test_for_you
from tests.test_for_you import refreshed, synced

images = test_for_you.images
window = test_for_you.window


def rated(count=120):
    return {
        "count": count,
        "model": {"within_one": 0.62, "top_hits": 0.5, "mae": 0.9},
        "crowd": {"within_one": 0.41, "top_hits": 0.3, "mae": 1.4},
    }


def test_rated_check_puts_the_model_beside_the_crowd_in_plain_words():
    text = comparison.check_text("anime", rated())
    assert text.startswith("Tested on 120 of your ratings")
    assert "within 1 point of your score 62% of the time, against 41% for the MAL score" in (
        text.replace("Within", "within")
    )
    assert "ranked 5 in 10 near the top, against 3 in 10" in text
    assert "missed by 0.90 points, against 1.40 for the MAL score alone" in text
    assert "missed by 0.45 stars, against 0.70" in comparison.check_text("book", rated())
    assert "half a star" in comparison.check_text("book", rated())
    assert "Hardcover rating" in comparison.check_text("book", rated())
    assert "TMDB score" in comparison.check_text("tv", rated())
    assert comparison.check_text("film", {"count": 7}) == (
        "Not enough ratings to check yet (7 so far)."
    )
    assert "Refresh For You" in comparison.check_text("anime", None)
    assert "MAE" not in comparison.check_text("anime", rated())


def test_music_check_counts_the_artists_found():
    check = {"started": 12, "reachable": 5, "count": 50, "model_found": 2, "plain_found": 1,
             "pool": 400, "model_in_pool": 4, "plain_in_pool": 3}  # fmt: skip
    text = comparison.check_text("music_discover", check)
    assert text.startswith("Of the 12 artists you started playing in the last 90 days")
    assert "suggested 2 in its top 50 and 4 in its top 400" in text
    assert "Similar artists alone found 1 and 3" in text
    assert "5 of them were on any similar-artist list" in text
    empty = {"started": 0, "model_found": None, "plain_found": None}
    assert "No new artists" in comparison.check_text("music_discover", empty)
    assert "Refresh For You" in comparison.check_text("music_discover", None)


def test_reports_pages_show_the_saved_checks_after_a_refresh(window, qtbot):
    synced(window, qtbot)
    reports = window.reports
    reports.show_section("anime")
    refreshed(window, qtbot)
    for section in ("anime", "music", "books", "screen"):
        reports.show_section(section)
        text = reports._view(section).check_card.text.text()
        assert text, section
        assert "Refresh For You" not in text, section
    assert reports.screen.check_card.text.text().startswith("Films: ")
    assert "\n\nTV: " in reports.screen.check_card.text.text()
