"""Desktop app tests: real widgets, offscreen Qt, fake HTTP, temp data folder."""

import csv
import sqlite3
from datetime import datetime, timezone

import pytest
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QStatusBar, QTableView, QWidget

from taste import profiles, settings
from taste.desktop import listen_for_others, notify_running_instance, sheets, theme, ui_state
from taste.desktop.context import AppContext
from taste.desktop.dialogs import ConfirmDeleteDialog, NewProfileDialog
from taste.desktop.main_window import PAGES, MainWindow
from taste.desktop.settings_page import FORM_SETTINGS
from taste.http_client import HttpClient
from taste.recommend import comparison
from taste.secrets_store import SecretStore
from tests.conftest import (
    FakeKeyring,
    FakeResponse,
    FakeTransport,
    load_fixture,
    wait_for_writes,
)
from tests.test_lastfm_sync import FakeLastfm

MAL_KEY = "fake-mal-client-id-desktop"
LASTFM_KEY = "fake-lastfm-key-desktop-0123"
SYNC_NOW = 1791500000  # 2026-10-09, the month the fixture plays fall in


def api_handler():
    lastfm = FakeLastfm("lastfm_recent_page1.json", "lastfm_recent_page2.json")

    def handler(url, params):
        if "myanimelist" in url and "/anime/" in url:
            return FakeResponse(404, {"error": "not_found"})  # show details: none in these tests
        if str(params.get("method", "")).startswith("artist."):
            empty = {"similarartists": {"artist": []}, "toptags": {"tag": []}}
            return FakeResponse(200, {**empty, "topalbums": {"album": []}})
        if "myanimelist" in url:
            name = "mal_animelist_page2.json" if "offset=3" in url else "mal_animelist_page1.json"
            return FakeResponse(200, load_fixture(name))
        if params.get("method") == "track.getinfo":
            return FakeResponse(200, {"track": {"duration": "0"}})  # Last.fm knows no length
        if params.get("method") == "user.getinfo":
            if params.get("api_key") != LASTFM_KEY:
                return FakeResponse(403, {"error": 10, "message": "Invalid API key"})
            return FakeResponse(200, {"user": {"name": params["user"]}})
        return lastfm(url, params)

    return handler


@pytest.fixture
def window(qtbot):
    handler = api_handler()

    def client_factory(secrets):
        return HttpClient(
            FakeTransport(handler), secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0
        )

    ctx = AppContext(
        store=SecretStore(backend=FakeKeyring()),
        client_factory=client_factory,
        sync_kwargs={"now": lambda: SYNC_NOW},
        clock=lambda: datetime.fromtimestamp(SYNC_NOW, timezone.utc),
    )
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    return win


def visible_text(win) -> str:
    """Everything the window shows as text, to check keys never appear."""
    parts = [w.text() for w in win.findChildren(QLabel)]
    parts += [w.text() for w in win.findChildren(QLineEdit)]
    parts += [w.toPlainText() for w in win.findChildren(QPlainTextEdit)]
    return "\n".join(parts)


def set_up_profile(win, pid="me"):
    assert win.new_profile((pid, "Me"))
    conn = win.ctx.connect(pid)
    try:
        comparison.mark_asked(conn)
    finally:
        conn.close()
    page = win.settings
    for source, key in (("mal", MAL_KEY), ("lastfm", LASTFM_KEY)):
        page.sources.usernames[source].setText("example_user")
        page.sources.rows[source].key.setText(key)
        page.sources.save_source(source)
    wait_for_writes(win.ctx)
    page.inputs["lastfm_capture_scope"].setCurrentIndex(
        page.inputs["lastfm_capture_scope"].findData("desktop_only")
    )
    page.inputs["genre_min_sample"].setValue(1)
    assert page.save_settings()
    wait_for_writes(win.ctx)
    return pid


def test_starts_with_welcome_when_no_profiles(window):
    assert window.stack.currentWidget() is window.empty
    assert not window.sidebar.isEnabled()


def test_create_profile_opens_settings(window):
    assert window.new_profile(("me", "Me"))
    assert profiles.exists("me")
    assert window.current_profile() == "me"
    assert window.profile_picker.currentText() == "Me"
    assert window.stack.currentWidget() is window.settings
    assert window.sidebar.currentRow() == PAGES.index("Settings")


def test_messages_show_as_a_toast_that_goes_away(window, qtbot, monkeypatch):
    monkeypatch.setattr("taste.desktop.main_window.STATUS_MS", 50)
    window.new_profile(("me", "Me"))
    assert window.toast.text().startswith("Created me.")
    assert not window.toast.isHidden() and window.toast.parent() is window.centralWidget()
    assert window.toast.textFormat() == Qt.TextFormat.PlainText
    qtbot.waitUntil(lambda: window.toast.isHidden(), timeout=3000)
    # 2.4: no top bar and no status bar; the version is in Settings, About.
    assert window.findChild(QStatusBar) is None  # (statusBar() would make one)
    assert window.findChild(QWidget, "TopBar") is None


def test_the_profile_switcher_switches_and_adds(window, monkeypatch):
    window.new_profile(("me", "Me"))
    window.new_profile(("work", "Work & Play"))
    picker = window.profile_picker
    assert picker.currentText() == "Work & Play"
    assert picker.text() == "Work && Play"  # a literal ampersand, not a shortcut mark
    titles = [a.text() for a in picker.menu_.actions() if not a.isSeparator()]
    assert titles == ["Me", "Work && Play", "New profile…", "Change picture…"]
    assert picker.menu() is None  # opened by hand: no Qt font warning on Windows
    picker.menu_.actions()[0].trigger()
    assert window.current_profile() == "me"
    asked = []
    monkeypatch.setattr(window, "_ask_new_profile", lambda: asked.append(1))
    next(a for a in picker.menu_.actions() if a.text() == "New profile…").trigger()
    assert asked == [1]
    window.set_nav_collapsed(True, remember=False)
    assert picker.text() == "" and not picker.icon().isNull()


def test_sidebar_collapses_to_icons_and_remembers(window, qtbot):
    window.new_profile(("me", "Me"))
    nav = window.sidebar
    assert not window.nav_collapsed
    assert [nav.item(i).text() for i in range(nav.count())] == list(PAGES)
    assert all(not nav.item(i).icon().isNull() for i in range(nav.count()))

    qtbot.mouseClick(window.nav_toggle, Qt.MouseButton.LeftButton)
    assert window.nav_collapsed
    assert window.nav.maximumWidth() < 80
    assert [nav.item(i).text() for i in range(nav.count())] == [""] * len(PAGES)
    assert [nav.item(i).toolTip() for i in range(nav.count())] == list(PAGES)
    nav.setCurrentRow(PAGES.index("Music"))  # still navigates
    assert window.stack.currentWidget() is window.reports

    again = MainWindow(window.ctx)  # the next launch opens the way it was left
    qtbot.addWidget(again)
    assert again.nav_collapsed
    qtbot.mouseClick(again.nav_toggle, Qt.MouseButton.LeftButton)
    assert not again.nav_collapsed and nav.count() == len(PAGES)


def shown(window, qtbot):
    window.resize(1000, 700)
    window.show()
    qtbot.waitExposed(window)


def test_sidebar_toggle_lines_up_with_the_page_icons(window, qtbot):
    window.new_profile(("me", "Me"))
    shown(window, qtbot)
    nav = window.sidebar
    for collapsed in (False, True):
        window.set_nav_collapsed(collapsed, remember=False)
        qtbot.wait(10)
        # Same kind of button, same padding: the same left edge puts the icons in line.
        toggle = window.nav_toggle.mapTo(window.nav, QPoint(0, 0)).x()
        for i in range(nav.count()):
            assert nav.item(i).mapTo(window.nav, QPoint(0, 0)).x() == toggle
            assert nav.item(i).width() == window.nav_toggle.width()
        # The sync dot sits in the icons' column: 10 px padding, half the 18 px icon, and
        # the row's 1 px border.
        dot = nav.status_dot.mapTo(window.nav, QPoint(0, 0)).x() + nav.status_dot.width() // 2
        assert dot == toggle + 20, f"dot off by {dot - toggle - 20} px (collapsed={collapsed})"


def test_the_current_page_icon_is_dark_on_its_pill(window):
    window.new_profile(("me", "Me"))
    icon = window.sidebar.item(PAGES.index("Settings")).icon()

    def colors(state):
        image = icon.pixmap(QSize(48, 48), QIcon.Mode.Normal, state).toImage()
        return {
            image.pixelColor(x, y).name().upper()
            for x in range(image.width())
            for y in range(image.height())
            if image.pixelColor(x, y).alpha() == 255
        }

    assert theme.ON_ACCENT in colors(QIcon.State.On)  # checked: dark on the colored pill
    assert theme.ON_ACCENT not in colors(QIcon.State.Off)
    assert theme.MUTED in colors(QIcon.State.Off)


def test_the_active_pill_follows_the_page(window, qtbot):
    window.new_profile(("me", "Me"))
    shown(window, qtbot)
    expected = {
        "Dashboard": theme.LILAC,
        "Anime": theme.LILAC,
        "Music": theme.CORAL,
        "Books": theme.AMBER,
        "Films and TV": theme.TEAL,
        "Settings": theme.LILAC,
    }
    for name, color in expected.items():
        window.sidebar.setCurrentRow(PAGES.index(name))
        button = window.sidebar.item(PAGES.index(name))
        image = button.grab().toImage()
        assert image.pixelColor(image.width() - 8, image.height() // 2).name().upper() == color
    other = window.sidebar.item(PAGES.index("Anime")).grab().toImage()
    assert other.pixelColor(other.width() - 8, other.height() // 2).name().upper() != theme.CORAL


def test_sidebar_rows_are_roomy_with_round_pill_corners(window, qtbot):
    """The overhaul: a style sheet's "min-height: 0" had let the rows shrink to 22 px,
    under twice the pill's corner radius, so Qt drew the active pill with square corners."""
    window.new_profile(("me", "Me"))
    shown(window, qtbot)
    assert theme.NAV_RADIUS * 2 <= theme.NAV_ROW
    for collapsed in (False, True):
        window.set_nav_collapsed(collapsed, remember=False)
        qtbot.wait(50)  # tests run with motion off: the width changes at once
        rows = [window.nav_toggle, *window.sidebar.buttons]
        assert {row.height() for row in rows} == {theme.NAV_ROW}, collapsed
        assert all(row.width() >= theme.NAV_RADIUS * 2 for row in rows)
        window.sidebar.setCurrentRow(PAGES.index("Music"))
        pill = window.sidebar.item(PAGES.index("Music")).grab().toImage()
        middle = pill.pixelColor(pill.width() - 6, pill.height() // 2).name().upper()
        corner = pill.pixelColor(1, 1).name().upper()
        assert middle == theme.CORAL and corner != theme.CORAL, collapsed  # rounded, not square
    window.set_nav_collapsed(False, remember=False)


def test_arrow_keys_move_between_pages(window, qtbot):
    window.new_profile(("me", "Me"))
    shown(window, qtbot)
    nav = window.sidebar
    nav.setCurrentRow(0)
    nav.focus_current()
    qtbot.keyClick(nav.item(0), Qt.Key.Key_Down)
    assert nav.currentRow() == 1 and window.stack.currentWidget() is window.for_you
    qtbot.keyClick(nav.item(1), Qt.Key.Key_Up)
    assert nav.currentRow() == 0
    # Handled by the buttons themselves, not an event filter on a child
    # widget (one took the app down at exit).
    from PySide6.QtWidgets import QWidget

    from taste.desktop.nav import NavList

    assert NavList.eventFilter is QWidget.eventFilter


def test_settings_sits_at_the_bottom_under_the_last_sync(window, qtbot):
    set_up_profile(window)
    shown(window, qtbot)
    nav = window.sidebar
    reports, settings_button = nav.item(PAGES.index("Music")), nav.item(PAGES.index("Settings"))
    assert settings_button.geometry().top() - reports.geometry().bottom() > 200
    assert nav.status_text.text() == "Not synced yet"
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    assert nav.status_text.text().startswith("Synced ")
    assert nav.status_dot.property("state") == "ok"
    assert nav.status_text.geometry().bottom() < settings_button.geometry().top()

    window.set_nav_collapsed(True, remember=False)
    assert nav.status_text.isHidden() and not nav.status_dot.isHidden()
    assert "MyAnimeList synced" in nav.status_dot.toolTip()  # the details, on hover


def test_bad_profile_id_is_refused(window):
    assert not window.new_profile(("../evil", ""))
    notice = sheets.current_sheet(window)  # said in a sheet in the window (was a QMessageBox)
    assert notice is not None and "Profile IDs use lowercase" in notice.text.text()
    assert window.current_profile() is None


def test_new_profile_dialog_only_accepts_safe_ids(qtbot):
    dialog = NewProfileDialog()
    qtbot.addWidget(dialog)
    qtbot.keyClicks(dialog.profile_id, "Me/../x")
    assert dialog.profile_id.text() == "ex"  # validator drops "M", "/" and "."


def test_settings_save_and_validation(window):
    window.new_profile(("me", ""))
    page = window.settings
    page.inputs["timezone"].setCurrentText("Mars/Olympus")
    page.inputs["display_name"].setText("Me Again")
    assert not page.save_settings()
    wait_for_writes(window.ctx)
    assert "Unknown time zone" in page.settings_message.text()
    conn = window.ctx.connect("me")
    assert settings.get(conn, "display_name") == "Me Again"  # valid fields still saved
    assert settings.get(conn, "timezone") == "America/Phoenix"
    conn.close()
    assert window.profile_picker.currentText() == "Me Again"


SIMPLE_SETTINGS = {
    "display_name",
    "mal_username",
    "lastfm_username",
    "timezone",
    "include_nsfw",
    "clock_format",
    "week_start",
    "show_hot_takes",
    "hot_takes_count",
    "hot_takes_skip_dropped",
    "sync_on_launch",
    "sync_while_open",
    "auto_backup",
    "backup_every",
    "lastfm_history",
    "lastfm_capture_scope",
    "rec_count",
    "rec_media_types",
    "rec_include_plan_to_watch",
}


def test_every_setting_explains_itself():
    assert all(s.help.endswith(".") for s in settings.SETTINGS)
    assert {s.key for s in settings.SETTINGS if not s.advanced} == SIMPLE_SETTINGS


def test_settings_open_in_simple_mode_with_descriptions(window):
    window.new_profile(("me", "Me"))
    page = window.settings
    assert page.mode == "simple" and page.mode_buttons["simple"].isChecked()
    for setting in FORM_SETTINGS:
        assert page.inputs[setting.key].isHidden() == setting.advanced, setting.key
        assert page.descriptions[setting.key].text() == setting.help
    # The usernames sit in the Sources card's rows, not in this form.
    assert "mal_username" not in page.inputs and "lastfm_username" not in page.inputs
    # Groups with nothing simple in them fold away, headings included.
    assert page.heading_widgets["Reports"].isHidden()
    assert not page.heading_widgets["Profile"].isHidden()
    # Recommendations' settings are on For You's Tune panel, not in this form (5.1).
    advanced = sum(setting.advanced for setting in FORM_SETTINGS)
    assert page.hidden_note.text() == f"{advanced} more settings in Advanced."


def test_advanced_mode_shows_everything_and_is_remembered(window, qtbot):
    window.new_profile(("me", "Me"))
    page = window.settings
    qtbot.mouseClick(page.mode_buttons["advanced"], Qt.MouseButton.LeftButton)
    assert page.mode == "advanced"
    assert not any(page.inputs[s.key].isHidden() for s in FORM_SETTINGS)
    assert page.hidden_note.isHidden()
    again = MainWindow(window.ctx)
    qtbot.addWidget(again)
    assert again.settings.mode == "advanced"


def test_saving_in_simple_mode_keeps_the_hidden_settings(window):
    window.new_profile(("me", "Me"))
    page = window.settings
    page.set_mode("advanced")
    page.inputs["genre_min_sample"].setValue(12)
    assert page.save_settings()
    page.set_mode("simple")
    page.inputs["display_name"].setText("Me Again")
    assert page.save_settings()
    wait_for_writes(window.ctx)
    conn = window.ctx.connect("me")
    assert settings.get(conn, "genre_min_sample") == 12
    assert settings.get(conn, "display_name") == "Me Again"
    conn.close()


def test_keys_saved_cleared_and_never_shown(window):
    set_up_profile(window)
    ring = window.ctx.store.backend
    sources = window.settings.sources
    assert ring.saved[("taste-engine", "me:LASTFM_API_KEY")] == LASTFM_KEY
    lastfm = sources.rows["lastfm"]
    assert lastfm.key.text() == ""  # never left in the field
    assert sources.rows["mal"].key.placeholderText() == "Saved in Credential Manager"
    assert "Windows Credential Manager" in sources.rows["mal"].key.toolTip()
    for row in range(len(PAGES)):
        window.sidebar.setCurrentRow(row)
        text = visible_text(window)
        assert LASTFM_KEY not in text and MAL_KEY not in text
    sources.remove_source("lastfm")
    assert ("taste-engine", "me:LASTFM_API_KEY") not in ring.saved
    assert lastfm.key.placeholderText() == "Paste your API key"
    assert lastfm.state.text() == "Add your API key"
    assert not lastfm.remove.isVisible() and lastfm.sync.isHidden() and lastfm.more.isHidden()


def test_connection_test_runs_in_background(window, qtbot):
    set_up_profile(window)
    sources = window.settings.sources
    worker = sources.test_connection("lastfm")
    qtbot.waitUntil(worker.isFinished, timeout=5000)
    qtbot.waitUntil(lambda: "connected as example_user" in sources.message.text())

    sources.rows["lastfm"].key.setText("wrong-key")
    sources.save_source("lastfm")
    worker = sources.test_connection("lastfm")
    qtbot.waitUntil(worker.isFinished, timeout=5000)
    qtbot.waitUntil(lambda: "Invalid API key" in sources.message.text())
    assert "wrong-key" not in visible_text(window)


def test_a_failed_source_is_explained_in_the_log_and_summed_up(window, qtbot):
    set_up_profile(window)
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    normal = api_handler()

    def refused(url, params):
        if "myanimelist" in url and "/animelist" in url:
            return FakeResponse(401, {"error": "invalid_token"})
        return normal(url, params)

    window.ctx.client_factory = lambda secrets: HttpClient(
        FakeTransport(refused), secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0
    )
    dash = window.dashboard
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        dash.start_sync("all")
    assert blocker.args[0] == {"mal": False, "lastfm": True}
    log = dash.log.toPlainText().splitlines()
    problem = next(line for line in log if line.startswith("Problem: MyAnimeList sync failed."))
    assert "refused the key or sign-in (HTTP 401)" in problem
    assert "Skipped: Nothing from MyAnimeList was saved this time" in problem
    assert log[-2:] == [
        "Summary: 1 problem during this sync.",
        "- MyAnimeList sync: MyAnimeList refused the key or sign-in (HTTP 401). "
        "Check it in Settings.",
    ]
    whole = dash.log.toPlainText()
    assert MAL_KEY not in whole and "invalid_token" not in whole
    assert dash.outcome is False


def test_full_sync_updates_dashboard_and_reports(window, qtbot):
    set_up_profile(window)
    window.sidebar.setCurrentRow(PAGES.index("Dashboard"))
    dash = window.dashboard
    with qtbot.waitSignal(dash.sync_finished, timeout=15000) as blocker:
        dash.start_sync("all")
        assert not dash.sync_button.isEnabled()
    assert blocker.args[0] == {"mal": True, "lastfm": True}
    assert dash.sync_button.isEnabled()
    assert "Last.fm: page 1 of 1" in dash.log.toPlainText()
    assert dash.log.toPlainText().endswith("Summary: everything finished without errors.")
    assert dash.crowd.shown()["anime"] == ("-1.64", "vs MAL · 3 shows")

    reports_page = window.reports
    # Charts only: the raw numbers live in the CSV exports, not in tables on screen.
    assert reports_page.findChildren(QTableView) == []
    window.sidebar.setCurrentRow(PAGES.index("Anime"))  # pages off screen redraw when shown
    anime_tiles = {t.caption.text(): t.value.text() for t in reports_page.anime.tiles}
    assert anime_tiles["vs MAL"] == "-1.64" and anime_tiles["your average"] != "-"
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    music_tiles = {t.caption.text(): t.value.text() for t in reports_page.music.tiles}
    assert music_tiles["Last.fm plays"] == "5"
    assert music_tiles["plays with a length"] == "0%"  # no track lengths fetched in this test
    # Averages per half point of the MAL mean, not one dot per show.
    assert [(b.mal_from, b.average) for b in reports_page.scores.bands] == [
        (6.5, 4.0),
        (7.0, 5.0),
        (8.0, 8.0),
    ]
    assert reports_page.genres.usual == -1.64  # "your usual" on the genre chart
    assert len(reports_page.genres.grids) == 1  # stacked, in a third of the page
    assert reports_page.drop_chart.value_labels and reports_page.music.day_chart.value_labels
    assert reports_page.plays_chart.scale and reports_page.hour_chart.scale
    assert reports_page.plays_chart.partial_last  # October has only just begun
    assert "Desktop listening only" in reports_page.scope.text()
    assert sum(reports_page.hour_chart.values) == 5
    assert reports_page.hour_card.note.text() == "In your time zone, America/Phoenix."
    lead = reports_page.music.stats.people[0]
    assert (lead.name, lead.plays) == ("the example band", 3)
    assert reports_page.music.people[0].name.text() == "the example band"
    menu = [a.text() for a in reports_page.export_menu.actions() if not a.isSeparator()]
    assert menu[0] == "All reports…" and len(menu) == 1 + 14


def test_plays_by_week_month_or_year_and_the_choice_is_kept(window, qtbot):
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    page = window.reports
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    assert page.period == "month" and page.period_switch.buttons["month"].isChecked()
    assert page.plays_card.title.text() == "Plays per month"
    assert page.plays_chart.labels == ["Oct 26"]
    assert page.plays_chart.tips == ["Oct 2026: 5 plays so far"]

    qtbot.mouseClick(page.period_switch.buttons["year"], Qt.MouseButton.LeftButton)
    assert page.plays_card.title.text() == "Plays per year"
    assert page.plays_chart.labels == ["2026"] and page.plays_chart.values == [5]
    assert page.plays_card.note.isHidden()

    page.set_period("week")
    assert page.plays_card.note.text() == "Weeks start on Sunday, your time."
    assert not page.plays_card.note.isHidden()
    assert sum(page.plays_chart.values) == 5
    assert all(tip.startswith("Week of ") for tip in page.plays_chart.tips)

    again = MainWindow(window.ctx)  # the next launch opens on the same view
    qtbot.addWidget(again)
    assert again.reports.period == "week"
    ui_state.save(plays_period="decade")  # an unknown value falls back to months
    third = MainWindow(window.ctx)
    qtbot.addWidget(third)
    assert third.reports.period == "month"


def test_export_one_and_all(window, qtbot, tmp_path):
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=60000):
        window.dashboard.start_sync("all")
    page = window.reports
    with qtbot.waitSignal(page.exported, timeout=60000) as exported:
        page.export_report("rpt_lastfm_by_hour", str(tmp_path / "hour.csv"))
    with open(exported.args[0], encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:3] == ["local_hour", "plays", "pct_of_plays"]
    assert len(rows) == 25
    with qtbot.waitSignal(page.exported, timeout=60000) as exported:
        page.export_all(str(tmp_path))
    assert len(list(exported.args[0].glob("*.csv"))) == 14


def test_delete_profile_needs_confirmation(window, qtbot):
    set_up_profile(window)
    dialog = ConfirmDeleteDialog("me")
    qtbot.addWidget(dialog)
    ok = dialog.buttons.buttons()[0]
    qtbot.keyClicks(dialog.confirm, "m")
    assert not ok.isEnabled()
    qtbot.keyClicks(dialog.confirm, "e")
    assert ok.isEnabled()

    assert not window.settings.delete_profile(confirmed=False)
    assert profiles.exists("me")
    assert window.settings.delete_profile(confirmed=True)
    assert not profiles.exists("me")
    assert window.ctx.store.backend.saved == {}
    assert window.stack.currentWidget() is window.empty


def test_delete_blocked_while_syncing(window):
    set_up_profile(window)
    window.settings.is_busy = lambda: True
    assert not window.settings.delete_profile(confirmed=True)
    assert profiles.exists("me")


def test_second_launch_brings_first_to_front(qtbot):
    shown = []
    server = listen_for_others("taste-engine-test-instance", lambda: shown.append(True))
    try:
        assert notify_running_instance("taste-engine-test-instance")
        qtbot.waitUntil(lambda: shown == [True], timeout=3000)
        assert not notify_running_instance("taste-engine-nobody-listening")
    finally:
        server.close()


def test_labels_never_render_html(window):
    from PySide6.QtCore import Qt

    window.new_profile(("me", "<b>bold</b> <img src=x>"))
    # 2.4: the name shows in the sidebar's profile switcher (a button: never rich text).
    assert window.profile_picker.text() == "<b>bold</b> <img src=x>"
    assert window.dashboard.title.textFormat() == Qt.TextFormat.PlainText
    assert window.dashboard.title.text() == "Dashboard"
    assert window.reports.scope.textFormat() == Qt.TextFormat.PlainText


def test_smoke_test_report(qapp, tmp_path):
    from taste.desktop import smoke_test

    path = tmp_path / "smoke.txt"
    assert smoke_test(qapp, str(path)) == 0
    report = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    assert report["pages"] == "7"  # five pages, the Search results page, and the welcome screen
    assert report["webp"] == "True" and report["jpeg"] == "True"
    assert report["gif"] == "True"  # some Last.fm covers are GIFs


def test_about_credits_and_notices(window, monkeypatch, tmp_path):
    from taste.desktop import settings_page

    window.new_profile(("me", "Me"))
    page = window.settings
    text = visible_text(window)
    assert "MIT License" in text and "LGPL 3.0" in text and "Space Grotesk" in text
    assert not page.notices_button.isEnabled()  # from source there's no notices file

    (tmp_path / "THIRD_PARTY_NOTICES.txt").write_text("notices", encoding="utf-8")
    monkeypatch.setattr(settings_page.sys, "frozen", True, raising=False)
    monkeypatch.setattr(settings_page.sys, "executable", str(tmp_path / "taste-engine.exe"))
    opened = []
    monkeypatch.setattr(
        "taste.desktop.settings_page.QDesktopServices.openUrl", lambda url: opened.append(url)
    )
    assert page.open_notices()
    assert opened[0].toLocalFile().endswith("THIRD_PARTY_NOTICES.txt")


def test_a_24_hour_clock_applies_once_saved(window, qtbot):
    from taste import local_time

    set_up_profile(window)
    page = window.settings
    combo = page.inputs["clock_format"]
    combo.setCurrentIndex(combo.findData("24h"))
    assert page.save_settings()
    wait_for_writes(window.ctx)
    assert local_time.time_text(22, 52) == "22:52"
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    line = window.dashboard.strip.text.text()
    assert "AM" not in line and "PM" not in line and ":" in line


def test_sync_on_launch_every_time_or_once_a_day(window, qtbot):
    from taste import settings as registry

    set_up_profile(window)
    assert window.sync_on_launch() is False  # off unless asked for
    conn = window.ctx.connect("me")
    registry.set_value(conn, "sync_on_launch", "daily")
    conn.close()
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        assert window.sync_on_launch() is True  # never synced: due
    assert window.sync_on_launch() is False  # synced just now: not again today
    conn = window.ctx.connect("me")
    registry.set_value(conn, "sync_on_launch", "launch")
    conn.close()
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        assert window.sync_on_launch() is True  # every launch


def test_closed_windows_launch_callback_never_creates_a_profile_in_a_new_folder(
    window, tmp_path, monkeypatch, qapp
):
    window.new_profile(("me", "Example"))
    original = profiles.db_path("me")
    window.close()
    qapp.processEvents()
    monkeypatch.setenv("TASTE_DATA_DIR", str(tmp_path / "new-computer"))
    assert not window.sync_on_launch()
    assert not profiles.exists("me")
    assert original.is_file()


def test_launch_sync_never_recreates_a_deleted_profile(window, qapp):
    window.new_profile(("me", "Example"))
    window.ctx.shutdown()
    qapp.processEvents()
    profiles.db_path("me").unlink()
    assert not window.sync_on_launch()
    assert not profiles.exists("me")


@pytest.mark.parametrize("closed", (False, True))
def test_late_recap_callback_never_recreates_a_profile(window, tmp_path, monkeypatch, qapp, closed):
    window.new_profile(("me", "Example"))
    window.ctx.shutdown()
    qapp.processEvents()
    if closed:
        window.close()
        monkeypatch.setenv("TASTE_DATA_DIR", str(tmp_path / "new-computer"))
    else:
        profiles.db_path("me").unlink()
    window._recaps_made("me")
    assert not profiles.exists("me")


def test_report_pages_can_open_on_the_latest_year(window, qtbot):
    from taste import settings as registry

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    conn = window.ctx.connect("me")
    registry.set_value(conn, "report_span", "year")
    conn.close()
    window.reload_profiles(select="me")  # the setting applies when a profile opens
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    from taste import musicstats

    conn = window.ctx.connect("me")
    newest = musicstats.years(conn)[0]
    conn.close()
    assert window.reports.music.span == newest != "all"


@pytest.mark.parametrize("damaged", ["big", [300], -5, 12345])
def test_a_damaged_window_preferences_file_falls_back_safely(qtbot, damaged):
    ui_state.save(image_cache_mb=damaged, recap_folder=7)
    ctx = AppContext(store=SecretStore(backend=FakeKeyring()))
    assert ctx.art.cache.max_bytes == 300 * 1024 * 1024
    from taste.desktop.recap_page import RecapPage

    page = RecapPage(ctx)
    qtbot.addWidget(page)
    assert page.folder() is None


def test_picture_cache_size_and_clear(window, qtbot):
    from taste.desktop import ui_state

    window.new_profile(("me", "Me"))
    page = window.settings
    page.set_mode("advanced", remember=False)
    assert not page.picture_row.isHidden()
    page.set_cache_size("1000")
    assert window.ctx.art.cache.max_bytes == 1000 * 1024 * 1024
    assert ui_state.load()["image_cache_mb"] == 1000  # one cache for every profile
    root = window.ctx.art.cache.root
    root.mkdir(parents=True, exist_ok=True)
    (root / "made-up.png").write_bytes(b"x" * 2048)
    qtbot.waitUntil(lambda: page.count_worker is None, timeout=5000)
    page.refresh_picture_use()  # counted on a worker, off the UI thread
    qtbot.waitUntil(lambda: page.count_worker is None, timeout=5000)
    assert page.picture_use.text() == "Using under 1 MB"
    # Pictures that failed this session get another try after a clear, too.
    window.ctx.art.cache._failed["https://cdn.myanimelist.net/images/anime/1/9.jpg"] = None
    window.ctx.art.failed["https://cdn.myanimelist.net/images/anime/1/9.jpg@10x10"] = 0.0
    page.clear_pictures()
    # The deletion runs off the UI thread now: wait for it (the assertions are unchanged).
    qtbot.waitUntil(lambda: page.picture_use.text() == "Using under 1 MB", timeout=5000)
    assert window.ctx.art.cache.size() == 0
    assert not window.ctx.art.cache._failed and not window.ctx.art.failed
    page.set_mode("simple", remember=False)
    assert page.picture_row.isHidden()  # an Advanced setting


def test_clearing_pictures_does_not_block_the_ui(window, qtbot, monkeypatch):
    """A 1 GB cache took long enough to delete that the window froze: the deletion runs in
    a tracked worker, the line says Clearing while it works, and downloads can't write
    into the cache until it is done."""
    import threading

    window.new_profile(("me", "Me"))
    page = window.settings
    cache = window.ctx.art.cache
    cache.root.mkdir(parents=True, exist_ok=True)
    (cache.root / "made-up.png").write_bytes(b"x" * 2048)
    release = threading.Event()
    real_clear = cache.clear

    def slow_clear():
        release.wait(10)
        real_clear()

    monkeypatch.setattr(cache, "clear", slow_clear)
    page.clear_pictures()  # returns at once even though the deletion is stuck
    assert page.picture_use.text() == "Clearing…"
    assert not page.clear_button.isEnabled()
    clearing = [t for t in window.ctx.threads if type(t).__name__ == "CallWorker"]
    assert len(clearing) == 1 and clearing[0].isRunning()  # tracked, so closing waits
    page.clear_pictures()  # a second click while it works starts nothing more
    assert len([t for t in window.ctx.threads if type(t).__name__ == "CallWorker"]) == 1
    release.set()
    qtbot.waitUntil(lambda: page.picture_use.text() == "Using under 1 MB", timeout=5000)
    assert page.clear_button.isEnabled()
    assert cache.size() == 0


def test_a_download_waits_while_the_cache_is_clearing(tmp_path):
    """Nothing is stored in the folder while it is being emptied."""
    import threading

    from taste import images

    cache = images.ImageCache(root=tmp_path / "pics", session=object())
    cache.root.mkdir()
    for n in range(3):
        (cache.root / f"{n}.png").write_bytes(b"x")
    inside = threading.Event()
    release = threading.Event()
    real_files = cache._files

    def slow_files():
        inside.set()
        release.wait(10)
        return real_files()

    cache._files = slow_files
    clearer = threading.Thread(target=cache.clear)
    clearer.start()
    assert inside.wait(5)
    stored = []
    writer = threading.Thread(
        target=lambda: stored.append(cache._store("https://cdn.myanimelist.net/a.jpg", b"y"))
    )
    writer.start()
    writer.join(0.3)
    assert writer.is_alive()  # held until the clear is over
    release.set()
    clearer.join(5)
    writer.join(5)
    assert stored and stored[0] is not None


def test_closing_during_a_stuck_sync_never_drops_the_running_thread(window, qtbot, monkeypatch):
    """Cancel only lands at the next progress message; a request in its 30 s timeout or a
    Retry-After wait outlasted the 15 s wait, and Qt aborted on the running thread. Now
    the window goes away and the app finishes closing once the thread has ended."""
    import threading

    from PySide6.QtCore import QThread

    class Stuck(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.release = threading.Event()
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

        def run(self) -> None:
            self.release.wait(10)

    stuck = Stuck()
    stuck.start()
    window.dashboard.worker = stuck
    monkeypatch.setattr(window, "_confirm_quit_during_sync", lambda: True)
    shutdowns = []
    monkeypatch.setattr(window.ctx, "shutdown", lambda: shutdowns.append(1))
    window.show()
    qtbot.waitExposed(window)
    assert window.close() is False  # not yet: the thread is still running
    assert stuck.cancelled and stuck.isRunning() and window.isHidden() and not shutdowns
    stuck.release.set()
    qtbot.waitUntil(lambda: shutdowns == [1], timeout=5000)  # closed once it ended
    stuck.wait()


def test_closing_returns_at_once_and_the_event_loop_keeps_running(window, qtbot, monkeypatch):
    """Two blocking 15 s waits in closeEvent made Windows show Not responding. Closing now
    cancels, hides, and polls: the call returns quickly, timers still fire while a thread
    winds down, and the close finishes after it ends."""
    import threading
    import time

    from PySide6.QtCore import QThread, QTimer

    class Stuck(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.release = threading.Event()

        def cancel(self) -> None:
            pass

        def run(self) -> None:
            self.release.wait(20)

    stuck = Stuck()
    stuck.start()
    window.dashboard.worker = stuck
    other = Stuck()
    window.ctx.track(other)
    other.start()
    monkeypatch.setattr(window, "_confirm_quit_during_sync", lambda: True)
    shutdowns = []
    monkeypatch.setattr(window.ctx, "shutdown", lambda: shutdowns.append(1))
    window.show()
    qtbot.waitExposed(window)
    ticks = []
    QTimer.singleShot(100, lambda: ticks.append(1))
    started = time.monotonic()
    assert window.close() is False
    assert time.monotonic() - started < 1.0
    assert window.isHidden() and not shutdowns
    qtbot.waitUntil(lambda: ticks == [1], timeout=2000)  # the loop ran while it waited
    assert stuck.isRunning() and not shutdowns
    stuck.release.set()
    qtbot.wait(300)
    assert not shutdowns  # the other thread is still running
    other.release.set()
    qtbot.waitUntil(lambda: shutdowns == [1], timeout=5000)
    qtbot.wait(300)
    assert shutdowns == [1]  # once
    stuck.wait()
    other.wait()


def test_a_launch_during_a_hidden_close_starts_a_fresh_app(window, qtbot, monkeypatch):
    """The window hides while a thread finishes and won't come back. A launch then must
    find no one listening, so it opens a new app instead of exiting silently."""
    import threading

    from PySide6.QtCore import QThread

    class Stuck(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.release = threading.Event()

        def cancel(self) -> None:
            pass

        def run(self) -> None:
            self.release.wait(10)

    name = "taste-engine-test-hidden-close"
    window.instance_server = listen_for_others(name, window.bring_to_front)
    stuck = Stuck()
    stuck.start()
    window.dashboard.worker = stuck
    monkeypatch.setattr(window, "_confirm_quit_during_sync", lambda: True)
    monkeypatch.setattr(window.ctx, "shutdown", lambda: None)
    window.show()
    qtbot.waitExposed(window)
    try:
        assert notify_running_instance(name)  # listening before the close
        assert window.close() is False and window.isHidden()
        assert not notify_running_instance(name)
    finally:
        stuck.release.set()
        stuck.wait()
        window.instance_server.close()


def test_closing_the_window_stops_a_parallel_sync(window, qtbot, monkeypatch):
    """Sync everything runs each source in its own thread. Closing mid-sync cancels the
    worker; every source thread has to stop at its next message, the window finishes
    closing once the worker has ended, and no run is left marked running."""
    import sqlite3
    import threading

    from taste import credentials
    from taste.http_client import HttpClient
    from taste.sources.hardcover_auth import Tokens

    pid = set_up_profile(window)
    store = window.ctx.store
    store.set(pid, "TMDB_READ_TOKEN", "fake-tmdb-read-token")
    store.set(pid, "TMDB_USER_TOKEN", "fake-tmdb-user-token")
    store.set(pid, "TMDB_ACCOUNT_ID", "1")
    credentials.save_hardcover(
        pid, store, Tokens("fake-hc-access", "fake-hc-refresh", "2099-01-01 00:00:00")
    )

    normal = api_handler()
    release = threading.Event()
    lock = threading.Lock()
    waiting: set[str] = set()  # which sources have a request in flight
    hosts = {
        "myanimelist": "mal",
        "audioscrobbler": "lastfm",
        "last.fm": "lastfm",
        "themoviedb": "tmdb",
        "hardcover": "hardcover",
    }

    def blocked(url, params):
        name = next((hosts[h] for h in hosts if h in url), url)
        with lock:
            waiting.add(name)
        assert release.wait(10), f"{name} was never released"
        if name in ("mal", "lastfm"):
            return normal(url, params)  # a sync that kept going would finish as a success
        return FakeResponse(500, {"error": "released after the window closed"})

    def client_factory(secrets):
        return HttpClient(
            FakeTransport(blocked), secrets=secrets, sleep=lambda s: None, jitter=lambda: 0.0
        )

    window.ctx.client_factory = client_factory
    monkeypatch.setattr(window, "_confirm_quit_during_sync", lambda: True)
    shutdowns = []
    real_shutdown = window.ctx.shutdown
    monkeypatch.setattr(window.ctx, "shutdown", lambda: (shutdowns.append(1), real_shutdown()))
    results = []
    window.show()
    qtbot.waitExposed(window)

    window.dashboard.start_sync("all")
    worker = window.dashboard.worker
    worker.done.connect(results.append)
    try:
        qtbot.waitUntil(lambda: len(waiting) == 4, timeout=10000)  # every source mid-request
        assert window.close() is False  # not yet: the worker is still running
        assert worker.isRunning() and window.isHidden() and not shutdowns
    finally:
        release.set()
    qtbot.waitUntil(lambda: shutdowns == [1], timeout=10000)  # closed once the worker ended
    worker.wait()

    assert not worker.isRunning()
    assert not [t for t in threading.enumerate() if t.name.startswith("sync-")]
    assert results and not any(results[0].values())  # nothing finished as a success
    check = sqlite3.connect(profiles.db_path(pid))
    try:
        left = check.execute("SELECT COUNT(*) FROM sync_runs WHERE status = 'running'").fetchone()
        runs = check.execute("SELECT COUNT(*) FROM sync_runs").fetchone()
    finally:
        check.close()
    assert runs[0] > 0 and left[0] == 0


def test_a_save_cut_short_never_loses_the_other_preferences(monkeypatch):
    """ui_state.json was written in place: a crash mid-write left a broken file, read as
    empty, and the save folder and every other preference were gone."""
    from pathlib import Path

    from taste.desktop import ui_state

    ui_state.save(recap_folder="C:/Example/Recaps", nav_collapsed=False)
    real_write = Path.write_text

    def cut_short(self, text, *args, **kwargs):
        real_write(self, text[: len(text) // 2], *args, **kwargs)
        raise OSError("power cut")

    monkeypatch.setattr(Path, "write_text", cut_short)
    ui_state.save(nav_collapsed=True)
    monkeypatch.setattr(Path, "write_text", real_write)
    assert ui_state.load()["recap_folder"] == "C:/Example/Recaps"


def test_the_status_dot_tooltip_is_plain_text(window):
    """Any tooltip that can hold data goes through plain_tip (Qt guesses rich
    text). The words beside the dot did; the dot didn't."""
    from taste.desktop.widgets import plain_tip

    nav = window.sidebar
    nav.set_status("Last.fm <b>synced</b>", "ok", "Example <i>source</i> synced today")
    assert nav.status_dot.toolTip() == plain_tip(
        "Last.fm <b>synced</b>\nExample <i>source</i> synced today"
    )


def test_a_long_sync_time_in_the_sidebar_wraps_then_ends_in_an_ellipsis(window, qtbot):
    """The line used to be cut off at the sidebar's edge ("Synced yesterday at 3:03 A")."""
    nav = window.sidebar
    shown(window, qtbot)
    text = "Synced yesterday at 3:03 AM"
    nav.set_status(text, "ok")
    qtbot.waitUntil(lambda: nav.status_text.width() > 0)
    label = nav.status_text
    assert label.text() == text

    def on_screen() -> str:
        return QLabel.text(label)  # what is drawn; text() is always the whole text

    metrics = label.fontMetrics()
    # Never wider than the label, whatever the text.
    assert all(metrics.horizontalAdvance(line) <= label.width() for line in on_screen().split("\n"))
    assert on_screen().replace("\n", " ") == text or "…" in on_screen()
    # Squeezed, it ends in "…" with the whole text on hover.
    nav.set_status(text + " and a long time more after that", "ok")
    label.resize(90, label.height())
    assert on_screen().endswith("…")
    assert "and a long time more" in label.toolTip()
    # Collapsed to the icon rail, the words hide and the dot's tooltip carries them.
    window.set_nav_collapsed(True, remember=False)
    assert label.isHidden() and "and a long time more" in nav.status_dot.toolTip()
    window.set_nav_collapsed(False, remember=False)


def test_workers_never_recreate_a_profile_deleted_meanwhile(qapp):
    """The Rev worker checked; the sync, suggestions, and connection workers didn't, and
    their connect made a fresh empty database, so a deleted profile came back."""
    from taste import profiles
    from taste.desktop.workers import ConnectionTestWorker, RecsWorker, SyncWorker
    from taste.secrets_store import SecretStore
    from tests.conftest import FakeKeyring

    store = SecretStore(backend=FakeKeyring())
    for make in (
        lambda: SyncWorker("gone", "all", store),
        lambda: RecsWorker("gone", store),
        lambda: ConnectionTestWorker("gone", "mal", store),
    ):
        profiles.create("gone")
        worker = make()  # the path is settled here, on the UI thread
        profiles.delete("gone", store=store)
        worker.run()  # here, not in a thread
        assert not profiles.db_path("gone").exists(), type(worker).__name__


def test_closing_waits_for_a_tracked_job_too(window, qtbot, monkeypatch):
    """ctx.shutdown waited 15 s per tracked thread and then let go of it; a Test
    connection in its 30 s timeout was then destroyed while running (Qt aborts)."""
    import threading

    from PySide6.QtCore import QThread

    class Slow(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.release = threading.Event()

        def run(self) -> None:
            self.release.wait(10)

    slow = Slow()
    window.ctx.track(slow)
    slow.start()
    shutdowns = []
    monkeypatch.setattr(window.ctx, "shutdown", lambda: shutdowns.append(1))
    window.show()
    qtbot.waitExposed(window)
    assert window.close() is False and window.isHidden() and not shutdowns
    slow.release.set()
    qtbot.waitUntil(lambda: shutdowns == [1], timeout=5000)
    slow.wait()


def test_ctrl_c_in_the_terminal_closes_the_window(window, qtbot):
    """Running from source, Ctrl+C raised KeyboardInterrupt inside a Qt callback and
    printed a traceback (seen 2026-10-19). Now it closes the window the normal way."""
    import signal

    from taste.desktop import quit_on_ctrl_c

    before = signal.getsignal(signal.SIGINT)
    try:
        window.show()
        qtbot.waitExposed(window)
        timer = quit_on_ctrl_c(window)
        assert timer.isActive()  # lets Python see the signal while Qt's loop runs
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=2000)
    finally:
        signal.signal(signal.SIGINT, before)


def test_clicking_the_profile_switcher_leaves_no_ring(window, qtbot):
    """2.5: it drew 32 px tall (the theme's min-height won over a fixed height), its menu
    was narrower than it, and a click left a focus ring around it after the menu closed."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    set_up_profile(window)
    window.show()
    qtbot.waitExposed(window)
    picker = window.profile_picker
    assert picker.height() == picker.HEIGHT == 48
    picker.setFocus()
    QTest.mouseClick(picker, Qt.MouseButton.LeftButton, pos=QPoint(40, 20))
    qtbot.waitUntil(picker.menu_.isVisible, timeout=2000)
    assert picker.menu_.minimumWidth() == picker.width()
    picker.menu_.hide()
    assert not picker.hasFocus()
    assert picker.focusPolicy() == Qt.FocusPolicy.TabFocus  # still reachable with Tab


def test_window_preferences_are_read_from_disk_once(monkeypatch):
    """Every animation asks for the motion level: the file was read and parsed twice for
    each picture that arrived and once for each tile that faded in."""
    from pathlib import Path

    from taste.desktop import motion, ui_state

    ui_state.save(motion="reduced")
    reads = []
    real_read = Path.read_text

    def counted(self, *args, **kwargs):
        reads.append(self.name)
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    assert [motion.chosen() for _ in range(50)] == ["reduced"] * 50
    assert reads.count(ui_state.FILE_NAME) == 0
    # What a caller does to its copy never reaches the next one.
    ui_state.load()["motion"] = "off"
    assert motion.chosen() == "reduced"
    ui_state.save(nav_collapsed=True)
    assert ui_state.load() == {"motion": "reduced", "nav_collapsed": True}


def test_changing_the_music_year_does_not_list_the_years_again(window, qtbot, monkeypatch):
    """Listing the years reads every play; each change of year on the Music report did it."""
    from taste import musicstats

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    view = window.reports.music
    years = view.stats.years
    assert years
    calls = []
    real_years = musicstats.years
    monkeypatch.setattr(musicstats, "years", lambda conn: calls.append(1) or real_years(conn))
    view.set_span(years[0])  # loads on a worker since 2026-11-26
    qtbot.waitUntil(lambda: view.stats.span == years[0], timeout=10000)
    assert view.stats.span == years[0] and view.stats.years == years
    assert calls == []


def test_two_quick_year_changes_show_only_the_last(window, qtbot, monkeypatch):
    """A change of year loads on a worker; one overtaken by a second click is dropped."""
    import threading

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    view = window.reports.music
    wait_for_jobs(window, qtbot)
    year = view.stats.years[0]
    assert view.stats.span == "all"
    gate = threading.Event()
    calls = counted_music_loads(monkeypatch, gate)
    shown = []
    real_show = view.show_stats
    monkeypatch.setattr(view, "show_stats", lambda s: shown.append(s.span) or real_show(s))
    first = view.set_span(year)
    second = view.set_span("all")
    assert first is not None and second is not None and first is not second
    assert first in window.ctx.threads and second in window.ctx.threads
    assert shown == []  # nothing loaded on the UI thread
    gate.set()
    qtbot.waitUntil(lambda: first.isFinished() and second.isFinished(), timeout=10000)
    qtbot.waitUntil(lambda: shown == ["all"], timeout=10000)
    qtbot.wait(100)  # any late delivery of the first result would land by now
    assert shown == ["all"] and calls == [1, 1]  # the year's numbers never drew
    assert view.stats.span == "all" and view.span == "all"


def test_no_year_change_starts_after_shutdown(window, qtbot):
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    view = window.reports.music
    year = view.stats.years[0]
    window.ctx.shutdown()
    assert view.set_span(year) is None
    assert view.span_worker is None and window.ctx.threads == []
    assert view.stats.span == "all" and view.span == "all"  # the switch went back too
    assert view.span_bar.switch.value() == "all"


def test_a_failed_year_change_puts_the_switch_back(window, qtbot, monkeypatch):
    """A year whose numbers can't be loaded never shows on the switch over other numbers."""
    from taste import musicstats

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    view = window.reports.music
    wait_for_jobs(window, qtbot)
    year = view.stats.years[0]

    def broken(*args, **kwargs):
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(musicstats, "load", broken)
    view.span_bar.show_span(year)  # what the click on the year does to the switch
    worker = view.set_span(year)
    assert worker is not None and view.span == year
    qtbot.waitUntil(lambda: worker.isFinished() and view.span == "all", timeout=10000)
    assert view.stats.span == "all" and view.span_bar.switch.value() == "all"


def counted_music_loads(monkeypatch, gate=None) -> list:
    """Count musicstats.load calls from any thread; with `gate`, each waits for it first."""
    from taste import musicstats

    calls = []
    real_load = musicstats.load

    def load(*args, **kwargs):
        calls.append(1)
        if gate is not None:
            assert gate.wait(10)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(musicstats, "load", load)
    return calls


def wait_for_jobs(window, qtbot) -> None:
    """Let preloads that a sync or Save settings started end before counting loads."""
    qtbot.waitUntil(lambda: not any(t.isRunning() for t in window.ctx.threads), timeout=10000)


def music_tiles(window) -> dict:
    return {t.caption.text(): t.value.text() for t in window.reports.music.tiles}


def test_music_preload_is_used_by_the_first_refresh(window, qtbot, monkeypatch):
    """The first Music view is built off the UI thread a moment after launch, once."""
    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    wait_for_jobs(window, qtbot)
    calls = counted_music_loads(monkeypatch)
    view = window.reports.music
    window.music_preload_timer.timeout.emit()  # what the first paint starts
    worker = view.preload_worker
    assert worker is not None and worker in window.ctx.threads
    qtbot.waitUntil(lambda: view.ready is not None, timeout=10000)
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    assert calls == [1]  # the preload's, none on the UI thread
    assert view.ready is None
    assert music_tiles(window)["Last.fm plays"] == "5"


def test_a_sync_during_launch_starts_a_new_preload(window, qtbot, monkeypatch):
    """A launch sync ends after the preload and drops it; a new one is built from the
    synced numbers, so the first Music view still doesn't load on the UI thread."""
    set_up_profile(window)  # no plays yet
    view = window.reports.music
    window.music_preload_timer.timeout.emit()
    qtbot.waitUntil(lambda: view.ready is not None, timeout=10000)
    wait_for_jobs(window, qtbot)
    calls = counted_music_loads(monkeypatch)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    qtbot.waitUntil(lambda: view.ready is not None, timeout=10000)
    assert calls == [1]  # the new preload's
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    assert calls == [1]
    assert music_tiles(window)["Last.fm plays"] == "5"


def test_a_later_sync_does_not_rebuild_a_music_preload_nobody_used(window, qtbot, monkeypatch):
    """Music's preload is a launch thing: the first one, and one rebuild when the launch
    sync lands. Later syncs (a scheduled one every few hours) build nothing for a page
    nobody has opened."""
    set_up_profile(window)
    view = window.reports.music
    window.music_preload_timer.timeout.emit()
    qtbot.waitUntil(lambda: view.ready is not None, timeout=10000)
    wait_for_jobs(window, qtbot)
    before = view.preload_worker
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")  # the launch sync: one rebuild
    wait_for_jobs(window, qtbot)
    assert view.preload_worker is not before
    calls = counted_music_loads(monkeypatch)
    before = view.preload_worker
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")  # a scheduled one: nothing
    wait_for_jobs(window, qtbot)
    assert view.preload_worker is before and view.ready is None and calls == []


def test_deleting_a_profile_waits_for_its_music_preload(window, qtbot, monkeypatch):
    """Windows can't delete a file a preload still holds open."""
    import threading

    set_up_profile(window)
    wait_for_jobs(window, qtbot)
    gate = threading.Event()
    counted_music_loads(monkeypatch, gate)
    worker = window.reports.music.preload("me")
    assert worker is not None and worker.profile_id == "me"
    qtbot.waitUntil(worker.isRunning, timeout=10000)
    threading.Timer(0.2, gate.set).start()
    assert window.settings.delete_profile(confirmed=True)
    assert worker.isFinished()
    assert not profiles.exists("me")


def test_a_stale_preload_is_discarded_after_a_profile_switch(window, qtbot, monkeypatch):
    import threading

    set_up_profile(window)
    with qtbot.waitSignal(window.dashboard.sync_finished, timeout=15000):
        window.dashboard.start_sync("all")
    set_up_profile(window, "other")  # no plays
    picker = window.profile_picker
    picker.setCurrentIndex(picker.findData("me"))
    wait_for_jobs(window, qtbot)
    gate = threading.Event()
    calls = counted_music_loads(monkeypatch, gate)
    view = window.reports.music
    window.music_preload_timer.timeout.emit()
    worker = view.preload_worker
    assert worker is not None
    picker.setCurrentIndex(picker.findData("other"))  # before the result is in
    with qtbot.waitSignal(worker.done, timeout=10000):
        gate.set()
    qtbot.waitUntil(worker.isFinished, timeout=10000)
    assert view.ready is None  # "me"'s numbers, dropped
    window.sidebar.setCurrentRow(PAGES.index("Music"))
    assert view.profile_id == "other"
    assert music_tiles(window)["Last.fm plays"] == "0"
    assert len(calls) == 2  # the dropped preload, then the page's own load


def test_no_job_starts_after_shutdown(window, qtbot):
    set_up_profile(window)
    window.ctx.shutdown()
    assert window.ctx.closing
    before = window.reports.music.preload_worker  # Save settings' preload, if any
    window.music_preload_timer.timeout.emit()
    window.reports.refresh_later()  # what a sync ending now would do
    assert window.reports.music.preload_worker is before
    assert window.ctx.threads == []
    assert window.reports.music.preload("me") is None


def test_no_job_starts_for_a_deleted_profile(window, qtbot):
    set_up_profile(window)
    wait_for_jobs(window, qtbot)
    assert window.ctx.may_start_job("me")
    before = window.reports.music.preload_worker
    profiles.delete("me", store=window.ctx.store)  # gone, while the switcher still shows it
    assert window.current_profile() == "me"
    assert not window.ctx.may_start_job("me")
    window.music_preload_timer.timeout.emit()
    window.reports.refresh_later()
    assert window.reports.music.preload("me") is None
    assert window.reports.music.preload("ghost") is None
    assert window.reports.music.preload_worker is before
    assert sorted(p.name for p in profiles.profiles_dir().glob("*.db")) == []


def test_a_page_refresh_after_the_profile_is_deleted_reads_the_profiles_again(window, qtbot):
    """A refresh is a Qt slot (a timer, a sync ending): ctx.connect's ProfileError used to
    reach nobody. Now the window says the profile is gone and reads the list again."""
    set_up_profile(window)
    wait_for_jobs(window, qtbot)
    profiles.delete("me", store=window.ctx.store)
    window.dashboard.refresh()  # raised ProfileError before
    window.reports.anime.set_span("all")
    qtbot.waitUntil(lambda: window.current_profile() is None, timeout=3000)
    assert window.toast.text() == "The profile me is gone from the data folder."
    assert not profiles.db_path("me").exists()


# -- audit fixes, 2026-11-27 ---------------------------------------------------


def test_a_deeply_nested_window_preferences_file_means_the_defaults(qapp):
    from taste.config import data_dir

    path = data_dir() / ui_state.FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    ui_state._cached = None
    assert ui_state.load() == {}


def test_connecting_to_a_missing_profile_never_creates_one(qapp):
    ctx = AppContext(store=SecretStore(backend=FakeKeyring()))
    with pytest.raises(profiles.ProfileError):
        ctx.connect("ghost")
    assert not profiles.db_path("ghost").exists()


def test_the_running_instance_listens_for_this_account_only(qtbot):
    import re
    import sys

    from PySide6.QtNetwork import QLocalServer

    from taste.desktop import instance_name

    name = instance_name()
    if sys.platform == "win32":
        assert re.fullmatch(r"taste-engine-S-1-[0-9-]+", name), name  # by account, not name
    server = listen_for_others("taste-engine-test-instance-access", lambda: None)
    try:
        assert server.isListening()
        assert server.socketOptions() & QLocalServer.SocketOption.UserAccessOption
    finally:
        server.close()


def test_uninstall_cleanup_deletes_the_folder_it_is_given(monkeypatch, tmp_path):
    from taste import config
    from taste.desktop import main

    profiles.create("me")
    mine = profiles.db_path("me")
    elsewhere = config.data_dir()  # a TASTE_DATA_DIR set for the user, not the dialog's
    monkeypatch.setenv("TASTE_DATA_DIR", str(elsewhere))  # put back after the test
    named = tmp_path / "named-by-the-uninstaller"
    (named / "profiles").mkdir(parents=True)
    (named / "ui_state.json").write_text("{}", encoding="utf-8")
    assert main(["taste-engine", "--delete-all-data", str(named)]) == 0
    assert not named.exists()
    assert mine.is_file() and elsewhere.is_dir()


def test_a_profile_that_cant_be_deleted_says_so(window, monkeypatch):
    set_up_profile(window)

    def locked(*args, **kwargs):
        raise PermissionError("in use by another program")

    monkeypatch.setattr(profiles, "delete", locked)
    assert not window.settings.delete_profile(confirmed=True)
    assert "couldn't be deleted" in window.settings.settings_message.text()
    assert window.current_profile() == "me"


def test_exports_are_waited_for_before_deleting_and_never_recreate_a_profile(window, qtbot):
    set_up_profile(window)
    page = window.reports
    with qtbot.waitSignal(page.exported, timeout=15000):
        worker = page.export_report("rpt_lastfm_by_hour", str(profiles.profiles_dir() / "a.csv"))
    assert worker.profile_id == "me"  # delete_profile waits for jobs of this profile
    window.ctx.forget("me")
    profiles.db_path("me").unlink()
    with qtbot.waitSignal(page.exported, timeout=15000) as exported:
        page.export_report("rpt_lastfm_by_hour", str(profiles.profiles_dir() / "b.csv"))
    assert exported.args[0] is None
    assert "deleted" in page.status.text()
    assert not profiles.db_path("me").exists()


def test_export_all_asks_before_replacing_an_earlier_export(window, qtbot, tmp_path):
    set_up_profile(window)
    page = window.reports
    with qtbot.waitSignal(page.exported, timeout=15000):
        page.export_all(str(tmp_path))
    earlier = tmp_path / "taste-engine-me"
    stamp = {p.name: p.stat().st_mtime_ns for p in earlier.glob("*.csv")}
    assert page.export_all(str(tmp_path), replace=False) is None
    assert {p.name: p.stat().st_mtime_ns for p in earlier.glob("*.csv")} == stamp
    with qtbot.waitSignal(page.exported, timeout=15000):
        assert page.export_all(str(tmp_path), replace=True) is not None


def test_a_restored_picture_is_redrawn_through_the_picture_checks(window, qtbot):
    from PySide6.QtGui import QImage

    window.new_profile(("me", "Me"))
    picture = profiles.picture_path("me")
    big = QImage(900, 600, QImage.Format.Format_RGB32)
    big.fill(0x336699)
    assert big.save(str(picture), "PNG")
    window._after_profile_restored("me")
    assert QImage(str(picture)).size() == QSize(256, 256)
    picture.write_bytes(b"not a picture at all")
    window._after_profile_restored("me")
    assert not picture.exists()  # unreadable: dropped, the lettered disc shows


def test_removing_a_picture_that_cant_be_removed_says_so(window, monkeypatch):
    from pathlib import Path

    window.new_profile(("me", "Me"))

    def locked(self, missing_ok=False):
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "unlink", locked)
    window.remove_picture()
    assert window.toast.text() == "Couldn't remove the picture. Try again in a moment."


def test_nothing_starts_once_closing(window, qtbot):
    set_up_profile(window)
    wait_for_jobs(window, qtbot)
    window.ctx.closing = True
    window.dashboard.start_sync("all")
    started = window.dashboard.is_syncing()
    if started:  # so closing the window afterwards never asks about a running sync
        window.dashboard.worker.wait(15000)
    assert not started
    assert window.make_recaps() is None
    window._start_past([])
    assert window.past_worker is None


def test_a_second_launch_during_close_doesnt_bring_the_window_back(window, qtbot):
    window.show()
    qtbot.waitExposed(window)
    window._closing = True
    window.hide()
    window.bring_to_front()
    assert window.isHidden()


def test_the_picture_count_survives_a_picture_going_mid_count(window, qtbot, monkeypatch):
    window.new_profile(("me", "Me"))
    page = window.settings
    calls = []

    def size():
        calls.append(1)
        if len(calls) == 1:
            raise FileNotFoundError("evicted by a download meanwhile")
        return 0

    qtbot.waitUntil(lambda: page.count_worker is None, timeout=5000)
    page.picture_use.setText("")
    monkeypatch.setattr(window.ctx.art.cache, "size", size)
    assert page.refresh_picture_use() is not None
    qtbot.waitUntil(lambda: page.picture_use.text() == "Using under 1 MB", timeout=5000)


def test_counting_pictures_does_not_block_the_ui(window, qtbot, monkeypatch):
    """Adding up a 1 GB cache on a slow drive held up Settings: the count runs in a
    worker, a second ask while it runs counts again afterwards, and a count that started
    before Clear never overwrites what Clear found."""
    import threading

    window.new_profile(("me", "Me"))
    page = window.settings
    qtbot.waitUntil(lambda: page.count_worker is None, timeout=5000)
    release = threading.Event()
    entered = threading.Event()
    calls: list[int] = []
    lock = threading.Lock()

    def slow_size():
        with lock:
            calls.append(1)
            stale = len(calls) == 1  # the count started before Clear
        entered.set()
        release.wait(10)
        return 5 << 20 if stale else 0

    monkeypatch.setattr(window.ctx.art.cache, "size", slow_size)
    page.picture_use.setText("before")
    assert page.refresh_picture_use() is not None  # returns at once
    assert page.picture_use.text() == "before"
    assert page.refresh_picture_use() is None  # one count at a time
    assert entered.wait(5)
    page.clear_pictures()  # the 5 MB count now running is stale
    release.set()
    qtbot.waitUntil(lambda: page.count_worker is None and page.clear_worker is None, timeout=5000)
    assert page.picture_use.text() == "Using under 1 MB"


def test_a_new_profile_picture_is_decoded_off_the_ui_thread(window, qtbot, monkeypatch, tmp_path):
    """Decoding and shrinking a big PNG took about a second on the UI thread. It runs in a
    tracked worker now; the switcher and a message follow when it's done."""
    import threading

    from PySide6.QtGui import QImage

    from taste.desktop import main_window, profile_switcher

    window.new_profile(("me", "Me"))
    source = tmp_path / "big.png"
    big = QImage(900, 600, QImage.Format.Format_RGB32)
    big.fill(0x336699)
    assert big.save(str(source), "PNG")
    release = threading.Event()
    real = profile_switcher.save_picture
    seen = []

    def slow(path, target):
        seen.append(threading.current_thread() is threading.main_thread())
        release.wait(10)
        return real(path, target)

    monkeypatch.setattr(main_window, "save_picture", slow)
    assert window.change_picture(str(source)) is True  # returns before the picture is made
    assert not profiles.picture_path("me").exists()
    assert window.toast.text() != "Picture saved."
    assert any(type(t).__name__ == "CallWorker" and t.isRunning() for t in window.ctx.threads)
    assert window.change_picture(str(source)) is False  # one at a time
    release.set()
    qtbot.waitUntil(lambda: window.toast.text() == "Picture saved.", timeout=10000)
    assert seen == [False]
    assert QImage(str(profiles.picture_path("me"))).size() == QSize(256, 256)


def test_a_profile_picture_that_cant_be_read_says_so_after_the_worker(window, qtbot, tmp_path):
    window.new_profile(("me", "Me"))
    source = tmp_path / "nope.png"
    source.write_bytes(b"not a picture")
    assert window.change_picture(str(source)) is True
    text = "That file isn't a picture Taste Engine can read."
    qtbot.waitUntil(lambda: window.toast.text() == text, timeout=10000)
    assert not profiles.picture_path("me").exists()


def test_a_pipe_made_by_another_account_is_not_a_running_instance(qtbot, monkeypatch):
    """Pipe names are shared by every Windows account: a pipe of our name made by
    someone else used to make the launch exit as if the app were already open."""
    import taste.desktop as desktop

    shown = []
    server = listen_for_others("taste-engine-test-foreign-pipe", lambda: shown.append(True))
    try:
        assert notify_running_instance("taste-engine-test-foreign-pipe")  # our own: answers
        qtbot.waitUntil(lambda: shown == [True], timeout=3000)
        monkeypatch.setattr(desktop, "pipe_server_is_mine", lambda socket: False)
        assert not notify_running_instance("taste-engine-test-foreign-pipe")
    finally:
        server.close()


def test_the_pipe_owner_check_on_windows(qtbot, monkeypatch):
    import os
    import sys

    import taste.desktop as desktop

    if sys.platform != "win32":
        pytest.skip("the owner check is Windows only; elsewhere it always answers yes")
    from PySide6.QtNetwork import QLocalSocket

    name = "taste-engine-test-owner-check"
    server = listen_for_others(name, lambda: None)
    socket = QLocalSocket()
    try:
        socket.connectToServer(name)
        assert socket.waitForConnected(1000)
        assert desktop.pipe_server_pid(int(socket.socketDescriptor())) == os.getpid()
        assert desktop.process_sid(os.getpid()) == desktop.user_sid()
        assert desktop.pipe_server_is_mine(socket)
        # A server run by another account is refused.
        monkeypatch.setattr(desktop, "process_sid", lambda pid: "S-1-5-21-1-2-3-9999")
        assert not desktop.pipe_server_is_mine(socket)
        monkeypatch.setattr(desktop, "process_sid", lambda pid: desktop.DENIED)
        assert not desktop.pipe_server_is_mine(socket)
        # When it can't be told, the old behavior stands: treat it as ours.
        monkeypatch.setattr(desktop, "process_sid", lambda pid: None)
        assert desktop.pipe_server_is_mine(socket)

        def broken(handle):
            raise OSError("nope")

        monkeypatch.setattr(desktop, "pipe_server_pid", broken)
        assert desktop.pipe_server_is_mine(socket)
    finally:
        socket.abort()
        server.close()


# -- audit B, 2026-11-28 ---------------------------------------------------------


def test_a_launch_that_loses_the_race_exits_before_it_builds_a_window(qapp, monkeypatch):
    """Two launches at once (a double click) both found nobody listening, both built a
    window (which starts the recap worker and reads the profile), and the loser then exited
    with its jobs running. The listener comes first now, so the loser leaves with nothing
    made."""
    import sys

    import taste.desktop as desktop
    from taste.desktop import main_window

    class NotListening:
        def isListening(self):  # noqa: N802 (Qt naming)
            return False

    asked = []
    answers = iter([False, True])  # nobody yet; then the other launch is up and answers

    def notify(name):
        asked.append(name)
        return next(answers)

    built = []

    class Window:
        def __init__(self, *args, **kwargs):
            built.append(1)

    monkeypatch.setattr(desktop, "notify_running_instance", notify)
    monkeypatch.setattr(desktop, "listen_for_others", lambda name, on_show: NotListening())
    monkeypatch.setattr(main_window, "MainWindow", Window)
    before = sys.getswitchinterval()
    try:
        assert desktop.main(["taste-engine"]) == 0
    finally:
        sys.setswitchinterval(before)
    assert len(asked) == 2 and built == []


def test_a_launch_during_the_window_being_built_is_answered_without_a_window(qapp, monkeypatch):
    """The listener is up before the window exists; a "show" that arrives then does nothing
    (the window shows itself when it is ready) instead of failing."""
    import sys

    import taste.desktop as desktop
    from taste.desktop import main_window

    seen = {}

    class Server:
        def isListening(self):  # noqa: N802 (Qt naming)
            return True

        def close(self):
            pass

    def listen(name, on_show):
        seen["on_show"] = on_show
        return Server()

    class Window:
        def __init__(self, *args, **kwargs):
            seen["on_show"]()  # a second launch knocks while this window is being made
            self.shown = []

        def bring_to_front(self):
            self.shown.append(1)

        def show(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(desktop, "notify_running_instance", lambda name: False)
    monkeypatch.setattr(desktop, "listen_for_others", listen)
    monkeypatch.setattr(main_window, "MainWindow", Window)
    monkeypatch.setattr(desktop, "quit_on_ctrl_c", lambda window: None)
    monkeypatch.setattr(type(qapp), "exec", lambda self: 0)
    before = sys.getswitchinterval()
    try:
        assert desktop.main(["taste-engine"]) == 0
    finally:
        sys.setswitchinterval(before)


def test_announcing_recaps_marks_all_or_none(window, monkeypatch):
    """Marking one recap at a time left the first ones marked when a later one failed (the
    database stayed busy), and their banners were never shown."""
    from taste import db, recap
    from taste.desktop import main_window

    window.new_profile(("me", "Me"))
    conn = db.connect(profiles.db_path("me"), setup=False)
    try:
        for key in ("2026-07", "2026-08", "2026-09"):
            conn.execute(
                "INSERT INTO recap_runs (period_kind, period_key, built_at, fingerprint, cards, "
                "announced, final) VALUES ('month', ?, '2026-10-01 00:00:00', 'x', 3, 0, 1)",
                (key,),
            )
        real = recap.mark_announced
        calls = []

        def flaky(connection, period):
            calls.append(period)
            if len(calls) == 2:
                raise sqlite3.OperationalError("database is locked")
            real(connection, period)

        monkeypatch.setattr(recap, "mark_announced", flaky)
        with pytest.raises(sqlite3.OperationalError):
            main_window._announce(conn)
        assert [p.key for p in recap.unannounced(conn)] == ["2026-09", "2026-08", "2026-07"]
        monkeypatch.setattr(recap, "mark_announced", real)
        assert [p.key for p in main_window._announce(conn)] == ["2026-09", "2026-08", "2026-07"]
        assert recap.unannounced(conn) == []
        assert main_window._announce(conn) == []  # nothing left: no lock taken, nothing marked
    finally:
        conn.close()
