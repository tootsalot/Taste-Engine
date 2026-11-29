"""The weekly backup in the app: when it starts, what it says, and what it never does."""

from datetime import timedelta

import pytest

from taste import auto_backup, settings
from taste.desktop import main_window, sheets
from tests.test_desktop import SYNC_NOW, set_up_profile, window  # noqa: F401


@pytest.fixture
def me(window):  # noqa: F811
    set_up_profile(window)
    return window


def set_setting(win, key, value):
    conn = win.ctx.connect("me")
    try:
        settings.set_value(conn, key, value)
    finally:
        conn.close()


def test_the_first_paint_arms_the_check_a_few_seconds_later(me, qtbot):
    assert me.backup_timer.isSingleShot()
    assert 2000 <= main_window.AUTO_BACKUP_DELAY_MS <= 10000
    assert me.backup_timer.interval() == main_window.AUTO_BACKUP_DELAY_MS
    assert not me.backup_timer.isActive()
    me.show()
    qtbot.waitUntil(lambda: me.backup_timer.isActive(), timeout=5000)


def test_a_due_backup_is_made_in_a_tracked_worker(me, qtbot):
    worker = me.check_backup()
    assert worker is not None and worker in me.ctx.threads
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    found = auto_backup.backups("me")
    assert len(found) == 1
    assert found[0][0] == me.ctx.now()
    assert "ackup" not in me.toast.text()  # a backup that worked is quiet


def test_nothing_starts_when_the_last_backup_is_under_a_week_old(me):
    auto_backup.run("me", me.ctx.now() - timedelta(days=6))
    assert me.check_backup() is None
    assert len(auto_backup.backups("me")) == 1


def test_a_backup_a_week_old_is_replaced(me, qtbot):
    auto_backup.run("me", me.ctx.now() - timedelta(days=7))
    assert me.check_backup() is not None
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert len(auto_backup.backups("me")) == 2


def test_the_setting_can_turn_automatic_backups_off(me):
    set_setting(me, "auto_backup", False)
    assert me.check_backup() is None
    assert auto_backup.backups("me") == []


def test_the_setting_is_on_by_default_and_not_advanced():
    field = settings.BY_KEY["auto_backup"]
    assert field.default is True and not field.advanced and field.help.endswith(".")


def test_no_backup_starts_while_the_window_is_closing(me):
    me._closing = True
    assert me.check_backup() is None
    me._closing = False
    me.ctx.closing = True
    assert me.check_backup() is None
    assert auto_backup.backups("me") == []


def test_no_backup_starts_for_a_deleted_profile(me, monkeypatch):
    from taste import profiles

    # Not shut down first: that sets ctx.closing, which alone would make this pass. The
    # open window holds the file, so Windows won't let a test unlink it; the check asks
    # `profiles.exists`, so that is what says the CLI deleted it.
    assert not me.ctx.closing and not me._closing
    monkeypatch.setattr(profiles, "exists", lambda profile_id: False)
    assert me.check_backup() is None
    assert me.backup_worker is None
    assert auto_backup.backups("me") == []


def test_a_busy_app_asks_again_later_instead_of_backing_up(me, monkeypatch):
    monkeypatch.setattr(me, "is_busy", lambda: True)
    assert me.check_backup() is None
    assert me.backup_timer.isActive()  # tries again a little later
    assert auto_backup.backups("me") == []


def test_a_backup_check_runs_after_a_sync(me, qtbot):
    with qtbot.waitSignal(me.dashboard.sync_finished, timeout=15000):
        me.dashboard.start_sync("all")
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)


def test_the_timer_runs_the_check(me, qtbot):
    me.backup_timer.timeout.emit()
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)


def test_a_failed_backup_says_so_plainly_and_blocks_nothing(me, qtbot, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(auto_backup, "run", fail)
    me.check_backup()
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert "Couldn't back up" in me.toast.text()
    assert "No space left on device" in me.toast.text()
    assert not me.is_busy()
    assert me.dashboard.sync_button.isEnabled()
    assert me.profile_picker.isEnabled()


def test_one_backup_at_a_time(me, qtbot):
    first = me.check_backup()
    assert first is not None
    assert me.check_backup() is None
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)


def test_a_check_during_a_running_backup_asks_again_later(me, qtbot):
    # A profile switch while a backup runs reaches check_backup with a worker still going;
    # the new profile must not wait for the next launch.
    first = me.check_backup()
    assert first is not None
    me.backup_timer.stop()
    assert me.check_backup() is None
    assert me.backup_timer.isActive()
    assert me.backup_timer.interval() == main_window.AUTO_BACKUP_RETRY_MS
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)


def test_settings_says_when_the_last_backup_ran(me, qtbot):
    page = me.settings
    assert page.last_backup_line.text().startswith("No automatic backup yet")
    auto_backup.run("me", me.ctx.now())
    page.refresh()
    assert page.last_backup_line.text().startswith("Last automatic backup: today at")
    assert page.last_backup_line.textFormat().name == "PlainText"


def test_the_backup_line_shows_the_folders_size(me):
    auto_backup.run("me", me.ctx.now())
    me.settings.refresh_backup_line()
    assert "backups folder (under 1 MB)" in me.settings.last_backup_line.text()


def test_the_backup_line_does_not_raise_when_the_profile_is_gone(me, monkeypatch):
    from taste import profiles

    gone = []
    me.ctx.on_profile_gone = gone.append

    def missing(profile_id):
        raise profiles.ProfileError("deleted")

    auto_backup.run("me", me.ctx.now())
    monkeypatch.setattr(me.ctx, "connect", missing)
    me.settings.refresh_backup_line()  # a slot: it must hand this on, not raise
    assert gone == ["me"]


def test_back_up_now_backs_up_even_when_one_is_recent(me, qtbot):
    auto_backup.run("me", me.ctx.now() - timedelta(minutes=5))
    page = me.settings
    page.backup_now_button.click()
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert len(auto_backup.backups("me")) == 2
    assert me.toast.text() == "Backup saved."
    assert page.last_backup_line.text().startswith("Last automatic backup: today at")
    assert page.backup_now_button.isEnabled()


def test_back_up_now_works_with_automatic_backups_off(me, qtbot):
    set_setting(me, "auto_backup", False)
    me.settings.backup_now_button.click()
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert len(auto_backup.backups("me")) == 1


def test_back_up_now_is_refused_while_closing(me):
    me._closing = True
    assert me.back_up_now() is None
    assert auto_backup.backups("me") == []


def test_the_clock_used_is_the_apps_clock(me):
    assert me.ctx.now().timestamp() == SYNC_NOW


def test_switching_profile_checks_that_profile_for_a_backup(me, qtbot):
    from taste import profiles

    profiles.create("other")
    me._first_paint = True  # the window has been up a moment: the launch check ran
    me.reload_profiles(select="other")
    assert me.current_profile() == "other"
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert len(auto_backup.backups("other")) == 1
    assert auto_backup.backups("me") == []  # the one left behind isn't touched


def test_a_switch_leaves_a_recent_backup_alone(me, qtbot):
    from taste import profiles

    profiles.create("other")
    auto_backup.run("other", me.ctx.now() - timedelta(days=2))
    me._first_paint = True
    me.reload_profiles(select="other")
    assert me.backup_worker is None
    assert len(auto_backup.backups("other")) == 1


def test_a_switch_before_the_first_paint_waits_for_the_launch_check(me):
    from taste import profiles

    profiles.create("other")
    assert not me._first_paint
    me.reload_profiles(select="other")
    assert me.backup_worker is None  # the timer after the first paint does this one


# -- asking where backups should go ---------------------------------------------------


@pytest.fixture
def shown(me):
    me.show()  # a window the person can see: only then does the app ask
    return me


def asked(win):
    sheet = win._asking_backup_folder
    assert sheet is not None and sheets.current_sheet(win) is sheet
    return sheet


def test_the_first_backup_asks_where_and_waits_for_the_answer(shown, qtbot):
    assert shown.check_backup() is None
    sheet = asked(shown)
    assert sheet.heading.text() == "Where should backups go?"
    assert "never your keys" in sheet.text.text()
    assert sheet.path.text() == str(auto_backup.default_root())
    assert sheet.use_button.text() == "Use this folder"
    assert sheet.choose_button.text().startswith("Choose a folder")
    assert shown.backup_worker is None and auto_backup.backups("me") == []  # waiting
    sheet.use_button.click()
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)
    assert auto_backup.choice_made() and not auto_backup.is_custom()
    assert shown._asking_backup_folder is None


def test_it_is_asked_once(shown, qtbot):
    shown.check_backup()
    asked(shown).use_default()
    qtbot.waitUntil(lambda: shown.backup_worker is None and bool(auto_backup.backups("me")))
    for _, old in auto_backup.backups("me"):
        old.unlink()  # a week later, one is due again
    assert shown.check_backup() is not None  # straight to the backup, no question
    assert shown._asking_backup_folder is None
    qtbot.waitUntil(lambda: shown.backup_worker is None, timeout=15000)


def test_choosing_a_folder_sends_the_backup_there(shown, qtbot, tmp_path):
    chosen = tmp_path / "my backups"
    shown.check_backup()
    assert asked(shown).choose(chosen)
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)
    assert auto_backup.chosen_root() == chosen
    assert (chosen / "me").is_dir() and not (auto_backup.default_root() / "me").exists()
    assert shown.settings.backup_folder_line.text() == str(chosen)  # Settings follows


def test_closing_the_question_with_escape_keeps_the_default_and_records_it(shown, qtbot):
    shown.check_backup()
    asked(shown).reject()  # Esc, the x, or a click on the dimmed page
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)
    assert auto_backup.choice_made() and not auto_backup.is_custom()
    assert shown._asking_backup_folder is None


def test_a_folder_that_cant_be_used_says_why_and_the_question_stays(shown, qtbot):
    shown.check_backup()
    sheet = asked(shown)
    assert sheet.choose(auto_backup.default_root().parent / "profiles")  # the check started
    qtbot.waitUntil(lambda: not sheet.error.isHidden(), timeout=10000)
    assert "outside the app's data folder" in sheet.error.text()
    assert not sheet.checking and sheet.use_button.isEnabled() and sheet.progress.isHidden()
    assert shown._asking_backup_folder is sheet and not auto_backup.choice_made()


def test_a_question_the_program_closes_is_not_an_answer(shown):
    shown.check_backup()
    sheets.close_all(shown)  # a profile switch or a search, not the person
    assert shown._asking_backup_folder is None
    assert not auto_backup.choice_made() and shown.backup_worker is None
    shown.check_backup()
    asked(shown)  # asked again at the next check


def test_another_sheet_in_the_way_waits_instead_of_replacing_it(shown):
    other = sheets.notify(shown, "Reading", "Something the person is reading.")
    shown.backup_timer.stop()
    assert shown.check_backup() is None
    assert shown._asking_backup_folder is None and sheets.current_sheet(shown) is other
    assert shown.backup_timer.isActive()  # tries again in a minute
    other.reject()


def test_no_question_without_a_window(me, qtbot):
    assert not me.isVisible()
    assert me.check_backup() is not None  # the default folder, and no answer recorded
    assert not auto_backup.choice_made() and me._asking_backup_folder is None
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)


def test_no_question_while_the_window_is_closing(shown):
    shown._closing = True
    assert shown.check_backup() is None and shown._asking_backup_folder is None


def test_nothing_is_asked_when_backups_are_off(shown):
    set_setting(shown, "auto_backup", False)
    assert shown.check_backup() is None
    assert shown._asking_backup_folder is None


def test_turning_the_weekly_backup_on_asks_even_when_none_is_due(shown):
    auto_backup.run("me", shown.ctx.now())  # not due: the question isn't about a backup
    set_setting(shown, "auto_backup", True)
    shown._after_settings_saved(["auto_backup"])
    asked(shown).use_default()
    assert auto_backup.choice_made()
    assert shown.backup_worker is None  # nothing was due


def test_turning_it_off_or_changing_another_setting_asks_nothing(shown):
    set_setting(shown, "auto_backup", False)
    shown._after_settings_saved(["auto_backup"])
    shown._after_settings_saved(["rec_count"])
    assert shown._asking_backup_folder is None


def test_turning_it_on_again_after_an_answer_asks_nothing(shown):
    auto_backup.keep_default()
    shown._after_settings_saved(["auto_backup"])
    assert shown._asking_backup_folder is None


# -- a chosen folder that isn't there or can't be written -----------------------------


def test_a_missing_chosen_folder_fails_plainly_and_never_falls_back(me, qtbot, tmp_path):
    chosen = tmp_path / "usb drive" / "backups"
    auto_backup.set_folder(chosen)
    chosen.rmdir()
    chosen.parent.rmdir()  # the drive was unplugged
    me.check_backup()
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert "Couldn't back up me" in me.toast.text()
    assert str(chosen) in me.toast.text() and "isn't there" in me.toast.text()
    assert not auto_backup.default_root().exists()  # no quiet backup in the default folder
    assert not chosen.exists()


def test_an_unwritable_chosen_folder_names_the_folder(me, qtbot, monkeypatch, tmp_path):
    chosen = tmp_path / "locked"
    auto_backup.set_folder(chosen)

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(auto_backup, "run", refuse)
    me.check_backup()
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert "Permission denied" in me.toast.text() and str(chosen) in me.toast.text()


# -- Settings > Backups ---------------------------------------------------------------


def test_settings_shows_the_backup_folder_with_its_actions(me):
    page = me.settings
    assert page.backup_folder_line.text() == str(auto_backup.default_root())
    assert page.backup_folder_line.toolTip()  # the whole path, as plain text
    assert page.backup_default_button.isHidden()  # nothing to go back to
    assert page.backup_change_button.text() == "Change…"
    assert page.backup_open_button.text() == "Open"
    assert page.backup_now_button.text() == "Back up now"  # the other tiles stay
    assert page.backup_button.text().startswith("Back up this profile")
    assert page.restore_button.text().startswith("Restore")


def changed(qtbot, page, call):
    """Change or Use default checks the folder on a thread: run `call` (a method of the
    page) and wait for how it went. Returns whether the folder was taken."""
    with qtbot.waitSignal(page.backup_folder_set, timeout=15000) as done:
        assert call() is not None  # a check was started
    qtbot.waitUntil(lambda: page.backup_folder_worker is None, timeout=5000)
    return done.args[0]


def change(qtbot, page, path):
    return changed(qtbot, page, lambda: page.change_backup_folder(path))


def test_changing_the_folder_updates_the_tile_and_says_where_the_old_ones_are(me, qtbot, tmp_path):
    auto_backup.run("me", me.ctx.now())  # a backup in the default folder
    page = me.settings
    chosen = tmp_path / "elsewhere"
    assert change(qtbot, page, chosen)
    assert page.backup_folder_line.text() == str(chosen)
    assert me.toast.text() == (
        f"Backups now go to {chosen}. The earlier ones are still in {auto_backup.default_root()}."
    )
    assert auto_backup.backups("me", auto_backup.default_root()) != []  # nothing was moved
    assert page.last_backup_line.text().startswith("No automatic backup yet")  # new folder, empty
    assert str(chosen) in page.last_backup_line.text()


def test_changing_the_folder_with_nothing_to_leave_behind_says_less(me, qtbot, tmp_path):
    chosen = tmp_path / "elsewhere"
    change(qtbot, me.settings, chosen)
    assert me.toast.text() == f"Backups now go to {chosen}."


def test_use_the_default_goes_back_and_the_button_goes_away(me, qtbot, tmp_path):
    page = me.settings
    change(qtbot, page, tmp_path / "elsewhere")
    assert not page.backup_default_button.isHidden()
    assert changed(qtbot, page, page.use_default_backup_folder)
    assert page.backup_default_button.isHidden()
    assert page.backup_folder_line.text() == str(auto_backup.default_root())
    assert not auto_backup.is_custom() and auto_backup.choice_made()
    assert "Backups now go to" in me.toast.text()


def test_a_folder_settings_cant_use_is_refused_with_a_message(me, qtbot):
    assert not change(qtbot, me.settings, auto_backup.default_root().parent / "profiles")
    assert "outside the app's data folder" in me.toast.text()
    assert not auto_backup.is_custom()


def test_changing_the_folder_never_checks_it_on_the_ui_thread(me, qtbot, monkeypatch, tmp_path):
    """check_folder makes the folder and writes a probe file: slow on a network drive, so it
    ran on the UI thread and froze Settings (2026-11-28 audit). It runs on a worker now, the
    buttons wait meanwhile, and a second change is refused until it ends."""
    import threading

    page = me.settings
    chosen = tmp_path / "elsewhere"
    gate = threading.Event()
    real = auto_backup.check_folder
    threads = []

    def slow(path):
        threads.append(threading.current_thread() is threading.main_thread())
        assert gate.wait(10)
        return real(path)

    monkeypatch.setattr(auto_backup, "check_folder", slow)
    worker = page.change_backup_folder(chosen)
    assert worker is not None and worker in me.ctx.threads
    assert not chosen.exists()  # the click came back before the folder was made
    assert not page.backup_change_button.isEnabled()
    assert page.change_backup_folder(tmp_path / "other") is None  # one at a time
    assert page.use_default_backup_folder() is None
    assert not auto_backup.is_custom()  # nothing recorded until the check says so
    with qtbot.waitSignal(page.backup_folder_set, timeout=15000) as done:
        gate.set()
    assert done.args == [True] and threads == [False]
    qtbot.waitUntil(lambda: page.backup_folder_worker is None, timeout=5000)
    assert page.backup_change_button.isEnabled() and chosen.is_dir()
    assert page.backup_folder_line.text() == str(chosen) and auto_backup.is_custom()


def test_open_backup_folder_makes_the_default_and_refuses_a_missing_chosen_one(
    me, qtbot, monkeypatch, tmp_path
):
    from PySide6.QtGui import QDesktopServices

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    page = me.settings
    assert page.open_backup_folder()
    assert auto_backup.default_root().is_dir() and len(opened) == 1
    chosen = tmp_path / "gone"
    change(qtbot, page, chosen)
    chosen.rmdir()
    assert not page.open_backup_folder()
    assert "isn't there" in me.toast.text() and len(opened) == 1


def test_the_backup_line_names_a_chosen_folder(me, qtbot, tmp_path):
    chosen = tmp_path / "elsewhere"
    change(qtbot, me.settings, chosen)
    auto_backup.run("me", me.ctx.now(), root=chosen)
    me.settings.refresh_backup_line()
    assert str(chosen) in me.settings.last_backup_line.text()


# -- how often and how many ------------------------------------------------------------


def test_the_check_follows_how_often_the_profile_backs_up(me):
    auto_backup.run("me", me.ctx.now() - timedelta(days=2))
    assert me.check_backup() is None  # weekly: two days isn't due
    set_setting(me, "backup_every", "daily")
    worker = me.check_backup()
    assert worker is not None
    worker.wait(15000)


def test_a_monthly_profile_waits_thirty_days(me):
    set_setting(me, "backup_every", "monthly")
    auto_backup.run("me", me.ctx.now() - timedelta(days=29))
    assert me.check_backup() is None


def test_the_backup_keeps_as_many_as_the_profile_says(me, qtbot):
    set_setting(me, "backup_keep", "2")
    for day in (30, 20, 10):
        auto_backup.run("me", me.ctx.now() - timedelta(days=day))
    assert me.back_up_now() is not None
    qtbot.waitUntil(lambda: me.backup_worker is None, timeout=15000)
    assert len(auto_backup.backups("me")) == 2


def test_the_backups_card_holds_the_three_settings_and_the_folder_tiles(me):
    page = me.settings
    assert page.section_of["auto_backup"] == "backups"
    assert page.section_of["backup_every"] == page.section_of["backup_keep"] == "backups"
    tiles = [row.name.text() for row in page.heading_widgets["Backups"].rows]
    assert tiles == [
        "Back up automatically",
        "How often to back up",
        "Backups to keep",
        "Backup folder",
        "Back up this profile",
        "Restore a profile",
        "Last backup",
    ]
    assert "backups" in page.section_tabs.buttons
    assert page.rows["backup_keep"].advanced and not page.rows["backup_every"].advanced


def test_the_backup_line_says_how_often_and_how_many(me):
    set_setting(me, "backup_every", "daily")
    set_setting(me, "backup_keep", "8")
    me.settings.refresh()
    line = me.settings.last_backup_line.text()
    assert "each day" in line and "the last 8" in line


def test_the_question_names_the_profiles_schedule(shown):
    set_setting(shown, "backup_every", "monthly")
    set_setting(shown, "backup_keep", "12")
    shown.check_backup()
    assert asked(shown).text.text().startswith("Once a month Taste Engine saves")
    assert "The last twelve are kept." in asked(shown).text.text()


# -- a slow or missing drive never holds the window -------------------------------------


def test_a_chosen_folder_is_tried_and_recorded_off_the_ui_thread(
    shown, qtbot, tmp_path, monkeypatch
):
    """The folder was made and written to (a probe file) on the UI thread, twice: when it was
    picked and when the answer was recorded. A drive that answers slowly froze the window."""
    import threading

    seen = []
    real = auto_backup.check_folder

    def watching(path):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(path)

    monkeypatch.setattr(auto_backup, "check_folder", watching)
    chosen = tmp_path / "far away"
    shown.check_backup()
    assert asked(shown).choose(chosen)
    qtbot.waitUntil(lambda: auto_backup.chosen_root() == chosen, timeout=10000)
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)
    assert len(seen) == 2 and seen == [False, False]  # picked, then recorded: both on workers


def test_the_sheet_answers_only_once_the_folder_has_been_checked(
    shown, qtbot, tmp_path, monkeypatch
):
    import threading

    gate = threading.Event()
    real = auto_backup.check_folder

    def slow(path):
        gate.wait(10)
        return real(path)

    monkeypatch.setattr(auto_backup, "check_folder", slow)
    shown.check_backup()
    sheet = asked(shown)
    assert sheet.choose(tmp_path / "slow drive")
    assert sheet.checking and not sheet.progress.isHidden()
    assert not sheet.choose(tmp_path / "another") and not sheet.use_button.isEnabled()
    sheet.use_default()  # a click meanwhile does nothing: the folder's answer comes first
    assert shown._asking_backup_folder is sheet and not auto_backup.choice_made()
    gate.set()
    qtbot.waitUntil(lambda: shown._asking_backup_folder is None, timeout=10000)
    qtbot.waitUntil(lambda: auto_backup.chosen_root() == tmp_path / "slow drive", timeout=10000)
    qtbot.waitUntil(lambda: shown.backup_worker is None, timeout=15000)


def test_no_backup_goes_to_the_old_folder_while_the_choice_is_being_recorded(
    shown, qtbot, tmp_path, monkeypatch
):
    import threading

    gate = threading.Event()
    real = auto_backup.set_folder

    def slow(path):
        gate.wait(10)
        return real(path)

    monkeypatch.setattr(auto_backup, "set_folder", slow)
    chosen = tmp_path / "my backups"
    shown.check_backup()
    assert asked(shown).choose(chosen)
    qtbot.waitUntil(lambda: shown._saving_backup_folder, timeout=10000)
    assert shown.check_backup() is None  # a sync ending now must not back up to the default
    assert shown.backup_worker is None and auto_backup.backups("me") == []
    gate.set()
    qtbot.waitUntil(lambda: len(auto_backup.backups("me", chosen)) == 1, timeout=15000)
    assert auto_backup.backups("me", auto_backup.default_root()) == []


def test_a_question_closed_while_the_folder_is_checked_stays_closed(
    shown, qtbot, tmp_path, monkeypatch
):
    import threading

    gate = threading.Event()
    real = auto_backup.check_folder

    def slow(path):
        gate.wait(10)
        return real(path)

    monkeypatch.setattr(auto_backup, "check_folder", slow)
    shown.check_backup()
    sheet = asked(shown)
    assert sheet.choose(tmp_path / "slow drive")
    sheet.reject()  # Esc: the default is kept, and the folder that was being tried is dropped
    worker = sheet.check_worker
    gate.set()
    qtbot.waitUntil(lambda: worker.isFinished(), timeout=10000)
    qtbot.wait(50)
    assert sheet.picked is None and not auto_backup.is_custom()
    qtbot.waitUntil(lambda: len(auto_backup.backups("me")) == 1, timeout=15000)
