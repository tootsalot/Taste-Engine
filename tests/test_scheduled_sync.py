"""Sync while the app is open: a timer that starts Sync everything when nothing else runs."""

import pytest

from taste import settings
from taste.desktop import main_window
from tests.conftest import wait_for_writes
from tests.test_desktop import set_up_profile, window  # noqa: F401


@pytest.fixture
def me(window):  # noqa: F811
    set_up_profile(window)
    return window


class StubWorker:
    def cancel(self):
        pass


def choose(win, value):
    """Pick the schedule in Settings and save it, as a click would."""
    page = win.settings
    box = page.inputs["sync_while_open"]
    box.setCurrentIndex(box.findData(value))
    assert page.save_settings()
    wait_for_writes(win.ctx)


def store(win, value, profile="me"):
    conn = win.ctx.connect(profile)
    try:
        settings.set_value(conn, "sync_while_open", value)
    finally:
        conn.close()


def test_the_setting_is_off_by_default_with_three_choices_and_help():
    field = settings.BY_KEY["sync_while_open"]
    assert field.default == "off" and not field.advanced and field.help.endswith(".")
    assert list(field.choices) == ["off", "3h", "6h"]
    assert list(field.choices.values()) == ["Off", "Every 3 hours", "Every 6 hours"]
    assert field.label == "Sync while the app is open"


def test_nothing_is_scheduled_by_default(me):
    assert not me.sync_timer.isActive()


def test_saving_a_schedule_starts_changes_and_stops_the_timer(me):
    choose(me, "3h")
    assert me.sync_timer.isActive()
    assert me.sync_timer.interval() == 3 * main_window.HOUR_MS
    choose(me, "6h")
    assert me.sync_timer.interval() == 6 * main_window.HOUR_MS
    choose(me, "off")
    assert not me.sync_timer.isActive()


def test_saving_something_else_keeps_the_countdown(me, monkeypatch):
    choose(me, "3h")
    me.sync_timer.start(me.sync_timer.interval())  # as if some time had passed
    started = me.sync_timer.remainingTime()
    page = me.settings
    page.inputs["display_name"].setText("Me Again")
    assert page.save_settings()
    wait_for_writes(me.ctx)
    assert me.sync_timer.isActive()
    assert me.sync_timer.remainingTime() <= started


def test_a_tick_starts_sync_everything(me, qtbot):
    store(me, "3h")
    me._apply_sync_schedule()
    with qtbot.waitSignal(me.dashboard.sync_finished, timeout=15000):
        assert me._scheduled_sync() is True
        assert me.dashboard.is_syncing()


def test_the_timer_itself_runs_a_tick(me, qtbot, monkeypatch):
    monkeypatch.setattr(main_window, "HOUR_MS", 20)  # three "hours" are 60 ms
    store(me, "3h")
    with qtbot.waitSignal(me.dashboard.sync_started, timeout=15000):
        me._apply_sync_schedule(restart=True)
        assert me.sync_timer.interval() == 60
    me.sync_timer.stop()  # one tick is enough; the rest would start sync after sync
    qtbot.waitUntil(lambda: not me.dashboard.is_syncing(), timeout=15000)


def test_a_tick_while_something_else_runs_waits_for_the_next_one(me, qtbot, monkeypatch):
    busy = {"on": True}
    monkeypatch.setattr(me, "is_busy", lambda: busy["on"])
    assert me._scheduled_sync() is False
    assert not me.dashboard.is_syncing()
    busy["on"] = False
    with qtbot.waitSignal(me.dashboard.sync_finished, timeout=15000):
        assert me._scheduled_sync() is True


def test_a_tick_never_starts_a_second_sync(me, qtbot):
    with qtbot.waitSignal(me.dashboard.sync_finished, timeout=15000):
        me.dashboard.start_sync("all")
        assert me._scheduled_sync() is False


@pytest.mark.parametrize("blocker", ["refresh", "model_check", "transfer"])
def test_a_refresh_a_model_check_or_a_backup_transfer_holds_it_off(me, monkeypatch, blocker):
    if blocker == "refresh":
        monkeypatch.setattr(me.for_you, "is_refreshing", lambda: True)
    elif blocker == "model_check":
        monkeypatch.setattr(me, "model_worker", StubWorker())
    else:
        monkeypatch.setattr(me.settings, "is_transferring", lambda: True)
    assert me._scheduled_sync() is False
    assert not me.dashboard.is_syncing()


def test_a_closing_app_starts_nothing(me):
    me._closing = True
    assert me._scheduled_sync() is False
    me._closing = False
    me.ctx.closing = True
    assert me._scheduled_sync() is False
    assert not me.dashboard.is_syncing()


def test_a_profile_with_nothing_connected_starts_nothing(window):  # noqa: F811
    window.new_profile(("blank", "Blank"))
    assert window._scheduled_sync() is False
    assert not window.dashboard.is_syncing()


def test_no_profile_means_no_timer(window):  # noqa: F811
    assert window.current_profile() is None
    assert not window.sync_timer.isActive()
    assert window._scheduled_sync() is False


def test_the_schedule_follows_profile_switches(window):  # noqa: F811
    set_up_profile(window, "one")
    store(window, "3h", "one")
    window.new_profile(("two", "Two"))
    assert not window.sync_timer.isActive()  # two is off
    store(window, "6h", "two")
    window.reload_profiles(select="two")
    assert window.sync_timer.interval() == 6 * main_window.HOUR_MS
    window.reload_profiles(select="one")
    assert window.sync_timer.interval() == 3 * main_window.HOUR_MS
    store(window, "off", "one")
    window.reload_profiles(select="one")
    assert not window.sync_timer.isActive()


def test_a_deleted_profile_stops_the_timer(me):
    choose(me, "3h")
    assert me.settings.delete_profile(confirmed=True)
    assert me.current_profile() is None
    assert not me.sync_timer.isActive()
