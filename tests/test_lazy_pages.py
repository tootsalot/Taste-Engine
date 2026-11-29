"""Reports builds each medium's page the first time it is shown, not at launch."""

import pytest

from taste.desktop.main_window import PAGES
from tests.test_desktop import set_up_profile, window  # noqa: F401


@pytest.fixture
def win(window):  # noqa: F811
    return window


def test_a_new_window_builds_no_report_page(win):
    page = win.reports
    assert page.built == set()
    assert page.data is None  # nothing loaded for pages nobody opened


def test_a_profile_loads_nothing_for_reports_until_it_is_shown(win):
    set_up_profile(win)
    page = win.reports
    # Only Music may exist (its first numbers are loaded in the background after a save
    # or a sync, so opening it is quick); no page is drawn and nothing is read for it.
    assert page.built <= {"music"} and page.data is None
    win.sidebar.setCurrentRow(PAGES.index("Anime"))
    assert "anime" in page.built
    assert page.data is not None


def test_each_section_is_built_when_first_opened(win):
    set_up_profile(win)
    page = win.reports
    win.sidebar.setCurrentRow(PAGES.index("Books"))
    assert "books" in page.built and not page.built & {"anime", "screen"}
    win.sidebar.setCurrentRow(PAGES.index("Music"))
    assert page.built == {"books", "music"}
    assert page.stack.currentWidget() is page.pages["music"]


@pytest.mark.parametrize("name", ["anime", "music", "books", "screen"])
def test_reaching_for_a_view_builds_it(win, name):
    page = win.reports
    assert getattr(page, name) is not None
    assert page.built == {name}


def test_the_music_shortcuts_build_music(win):
    page = win.reports
    assert page.plays_chart is page.music.plays_chart
    assert page.built == {"music"}


def test_a_period_chosen_before_music_exists_is_applied_when_it_does(win):
    page = win.reports
    page.set_period("year")
    assert page.built == set()
    assert page.period_switch.buttons["year"].isChecked()
    assert page.plays_card.title.text() == "Plays per year"
