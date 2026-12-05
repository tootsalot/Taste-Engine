"""Settings' tabs: what they hold, how they follow Simple and Advanced, how they are
remembered and walked with the keys, the tile each setting sits in, and the Save button
that waits for a change."""

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from taste import settings
from taste.desktop import motion, ui_state
from taste.desktop.main_window import PAGES, MainWindow
from taste.desktop.settings_page import MOVED_GROUP, SECTION_KEYS, SECTIONS, section_key
from tests.conftest import wait_for_writes
from tests.test_desktop import window  # noqa: F401
from tests.test_motion import veils


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def shown_window(window, qtbot):  # noqa: F811
    window.new_profile(("me", "Me"))
    window.resize(1600, 1000)
    window.show()
    qtbot.waitExposed(window)
    window.sidebar.setCurrentRow(PAGES.index("Settings"))
    return window.settings


def ancestors(widget: QWidget) -> list[QWidget]:
    chain = []
    while widget is not None:
        chain.append(widget)
        widget = widget.parentWidget()
    return chain


def test_the_sections_are_the_registry_groups_and_the_cards_that_are_not_settings():
    names = [name for _, name in SECTIONS]
    assert names[0] == "Sources"
    assert names[1 : 1 + len(settings.FORM_GROUPS)] == settings.FORM_GROUPS
    assert names[1 + len(settings.FORM_GROUPS) :] == ["Display", "Hidden picks", "About"]
    assert len(set(SECTION_KEYS)) == len(SECTION_KEYS)
    assert section_key("Syncing and storage") == "syncing-and-storage"


def test_every_registry_setting_is_in_exactly_one_section(window):  # noqa: F811
    window.new_profile(("me", "Me"))
    page = window.settings
    # Recommendations' settings moved to For You's Tune panel: that section only says so.
    kept = [s for s in settings.SETTINGS if s.group != MOVED_GROUP]
    assert set(page.section_of) == {s.key for s in kept}
    for setting in kept:
        # Its section is its group's, and the Sources group's usernames are in Sources.
        assert page.section_of[setting.key] == (
            "sources" if setting.group == "Sources" else section_key(setting.group)
        )
    for key, widget in page.inputs.items():
        homes = [
            name for name, section in page.section_widgets.items() if section in ancestors(widget)
        ]
        assert homes == [page.section_of[key]], key
    for source, field in page.sources.usernames.items():
        homes = [n for n, w in page.section_widgets.items() if w in ancestors(field)]
        assert homes == ["sources"], source


def test_the_section_tabs_follows_simple_and_advanced(window):  # noqa: F811
    window.new_profile(("me", "Me"))
    page = window.settings
    page.set_mode("simple", remember=False)
    # Reports and Recaps hold nothing but Advanced settings: they leave the list.
    assert page.section_tabs.shown() == [
        key for key in SECTION_KEYS if key not in ("reports", "recaps")
    ]
    page.set_mode("advanced", remember=False)
    assert page.section_tabs.shown() == SECTION_KEYS
    # Showing Reports, then going to Simple, moves to the section before it.
    page.show_section("reports")
    assert page.current_section == "reports"
    page.set_mode("simple", remember=False)
    assert page.current_section == "last.fm"
    assert page.section_widgets["last.fm"].isVisibleTo(page)
    assert not page.section_widgets["reports"].isVisibleTo(page)


def test_only_the_chosen_section_shows(window):  # noqa: F811
    window.new_profile(("me", "Me"))
    page = window.settings
    for key in page.section_tabs.shown():
        page.show_section(key)
        shown = [k for k, w in page.section_widgets.items() if not w.isHidden()]
        assert shown == [key]
        assert page.section_tabs.current() == key


def test_the_last_section_is_remembered(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    assert page.current_section == "sources"  # the first time
    page.section_tabs.buttons["backups"].click()
    assert page.current_section == "backups"
    assert ui_state.settings_section() == "backups"
    again = MainWindow(window.ctx)
    qtbot.addWidget(again)
    assert again.settings.current_section == "backups"
    assert again.settings.section_tabs.current() == "backups"
    # A remembered section Simple hides is not shown (and an unknown one neither).
    ui_state.save(settings_section="reports", settings_mode="simple")
    third = MainWindow(window.ctx)
    qtbot.addWidget(third)
    assert third.settings.current_section == "sources"
    ui_state.save(settings_section="nowhere")
    fourth = MainWindow(window.ctx)
    qtbot.addWidget(fourth)
    assert fourth.settings.current_section == "sources"


def test_the_arrow_keys_walk_the_tabs(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    shown = page.section_tabs.shown()
    buttons = page.section_tabs.buttons
    buttons["sources"].setFocus()
    QTest.keyClick(buttons["sources"], Qt.Key.Key_Right)
    assert page.current_section == shown[1]
    assert window.focusWidget() is buttons[shown[1]]  # focus goes with the choice
    QTest.keyClick(buttons[shown[1]], Qt.Key.Key_Right)
    assert page.current_section == shown[2]
    QTest.keyClick(buttons[shown[2]], Qt.Key.Key_Left)
    QTest.keyClick(buttons[shown[1]], Qt.Key.Key_Left)
    assert page.current_section == "sources"
    QTest.keyClick(buttons["sources"], Qt.Key.Key_Left)  # round to the last one
    assert page.current_section == shown[-1]
    QTest.keyClick(buttons[shown[-1]], Qt.Key.Key_Right)  # and back to the first
    assert page.current_section == "sources"
    assert ui_state.settings_section() == "sources"
    # Simple's tabs have no Reports or Recaps for the keys to stop at.
    page.set_mode("advanced", remember=False)
    page.set_mode("simple", remember=False)
    buttons["last.fm"].click()
    buttons["last.fm"].setFocus()
    QTest.keyClick(buttons["last.fm"], Qt.Key.Key_Right)
    assert page.current_section == "recommendations"


def test_only_the_chosen_pill_is_in_the_tab_order(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    page.section_tabs.buttons["display"].click()
    focusable = [
        key
        for key, button in page.section_tabs.buttons.items()
        if button.focusPolicy() == Qt.FocusPolicy.StrongFocus
    ]
    assert focusable == ["display"]


def test_choosing_a_section_fades_its_cards_in(window, qtbot, monkeypatch):  # noqa: F811
    page = shown_window(window, qtbot)
    monkeypatch.setattr(motion, "override", "full")
    page.section_tabs.buttons["profile"].click()
    assert page.current_section == "profile" and len(veils(page.scroll.viewport())) == 1
    pump(motion.PAGE_FADE + 150)
    assert veils(page.scroll.viewport()) == []
    monkeypatch.setattr(motion, "override", "off")
    page.section_tabs.buttons["about"].click()
    assert page.current_section == "about" and veils(page.scroll.viewport()) == []


def test_save_shows_only_while_something_is_changed(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    assert page.save_button.isHidden()
    page.inputs["display_name"].setText("Me Again")
    assert not page.save_button.isHidden()
    page.inputs["display_name"].setText("Me")  # back to what is saved
    assert page.save_button.isHidden()
    page.inputs["dashboard_cards"].boxes["genres"].setChecked(
        not page.inputs["dashboard_cards"].boxes["genres"].isChecked()
    )  # a row of checkboxes
    assert not page.save_button.isHidden()
    page.inputs["dashboard_cards"].boxes["genres"].setChecked(
        not page.inputs["dashboard_cards"].boxes["genres"].isChecked()
    )
    assert page.save_button.isHidden()
    page.inputs["include_nsfw"].setChecked(not page.inputs["include_nsfw"].isChecked())
    assert not page.save_button.isHidden()
    page.save_button.click()
    wait_for_writes(window.ctx)
    assert page.save_button.isHidden()
    assert page.settings_message.text() == "Settings saved."
    page.inputs["display_name"].setText("")  # valid: it falls back to the id
    page.inputs["timezone"].setCurrentText("Mars/Olympus")  # invalid still counts as changed
    assert not page.save_button.isHidden()


def test_help_is_quiet_and_wraps_in_full(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    page.set_mode("advanced", remember=False)
    page.show_section("syncing-and-storage")
    qtbot.wait(100)
    long = page.descriptions["lastfm_history"]
    assert len(long.text()) > 300 and long.text() == settings.BY_KEY["lastfm_history"].help
    assert long.wordWrap() and not long.text().endswith("…")
    assert long.toolTip() == ""  # nothing is cut, so nothing to add on hover
    assert long.accessibleDescription() == long.text()
    assert long.property("role") == "caption"
    # Every line of it is on show: the label is as tall as its wrapped text.
    assert long.height() >= long.heightForWidth(long.width())


def test_every_setting_is_a_tile_with_its_control_on_its_row(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    page.set_mode("advanced", remember=False)
    for key in page.section_tabs.shown():
        page.show_section(key)
        qtbot.wait(100)
        for name, tile in page.rows.items():
            if page.section_of[name] != key:
                continue
            control = page.inputs[name]
            top_left = control.mapTo(tile, control.rect().topLeft())
            if hasattr(control, "boxes"):
                # A row of checkboxes sits under its sentence, in the same tile.
                assert top_left.y() >= page.descriptions[name].geometry().bottom(), name
            else:
                # Beside its name, level with it, at the tile's right edge.
                assert top_left.x() > page.descriptions[name].geometry().left(), name
                assert control.mapTo(tile, control.rect().topRight()).x() > tile.width() * 0.4, name
                middle = top_left.y() + control.height() / 2
                assert abs(middle - tile.height() / 2) <= 3, name
            right_gap = tile.width() - control.mapTo(tile, control.rect().topRight()).x()
            assert right_gap < 40 or hasattr(control, "boxes"), name  # at the right edge
    # Tiles of one row are as tall as the tallest one.
    page.show_section("reports")
    qtbot.wait(100)
    window.resize(1920, 1040)
    qtbot.wait(200)
    card = page.heading_widgets["Reports"]
    assert card.columns == 2
    by_row: dict[int, set[int]] = {}
    for tile in card.visible_rows():
        row, _, _, _ = card.grid.getItemPosition(card.grid.indexOf(tile))
        by_row.setdefault(row, set()).add(tile.height())
    assert all(len(heights) == 1 for heights in by_row.values()), by_row


def test_a_sections_cards_are_only_as_tall_as_their_settings(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    window.resize(2560, 1380)
    page.set_mode("advanced", remember=False)
    page.show_section("display")
    qtbot.wait(150)
    card = page.appearance_card
    assert card.height() < page.scroll.viewport().height() / 3
    # Every card of a section is on show at once (nothing hides under a tall first card).
    page.show_section("syncing-and-storage")
    qtbot.wait(150)
    shown = page.section_widgets["syncing-and-storage"]
    heading = page.heading_widgets["Syncing and storage"]
    assert heading.height() < page.scroll.viewport().height() / 2
    assert shown.geometry().bottom() < page.scroll.viewport().height()
    # And the cards stop at CONTENT_MAX on a very wide window.
    window.resize(3840, 2100)
    qtbot.wait(150)
    assert heading.width() <= 1800


def test_a_narrow_page_wraps_the_tabs_onto_a_second_line(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    page.set_mode("advanced", remember=False)
    window.resize(1180, 820)
    pump(150)
    shown = page.section_tabs.shown()
    buttons = page.section_tabs.buttons
    lead, last = buttons[shown[0]], buttons[shown[-1]]
    assert last.y() > lead.y()  # a second line
    assert last.y() < page.scroll.y()  # and both above the cards
    assert page.scroll.horizontalScrollBar().maximum() == 0
    window.resize(2560, 1380)
    pump(150)
    assert lead.y() == last.y()  # all on one line
    assert lead.x() < last.x()
    # The count of Advanced settings follows the tabs in Simple.
    page.set_mode("simple", remember=False)
    pump(100)
    assert page.hidden_note.isVisible()
    assert page.hidden_note.x() > buttons[page.section_tabs.shown()[-1]].x()


def test_the_last_backup_tile_follows_the_automatic_switch(window, qtbot):  # noqa: F811
    page = shown_window(window, qtbot)
    names = [row.name.text() for row in page.heading_widgets["Backups"].rows]
    assert "Last backup" in names and "Automatic backup" not in names
    page.refresh_backup_line()
    assert "each week" in page.last_backup_line.text()
    conn = window.ctx.connect("me")
    try:
        settings.set_value(conn, "auto_backup", False)
    finally:
        conn.close()
    page.refresh_backup_line()
    text = page.last_backup_line.text()
    assert "each week" not in text and "automatic backups are off" in text
