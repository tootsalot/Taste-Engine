"""Clicks that write go through ctx.writes, off the UI thread: a sync holding the write
lock never freezes the window, a failed write says so and puts the page back, and
writes apply in the order they were clicked."""

import sqlite3
import time

import pytest

from taste import db, profiles, recommend, settings
from taste.recommend import Rec
from tests.test_desktop import set_up_profile, window  # noqa: F401


@pytest.fixture
def me(window):  # noqa: F811
    set_up_profile(window)
    return window


@pytest.fixture
def hold(me):
    """Another connection holding the profile's write lock, as a sync's page does.
    Called once the test has seeded what it needs."""
    holders = []

    def take():
        holder = db.connect(profiles.db_path("me"), setup=False)
        holder.execute("BEGIN IMMEDIATE")
        holders.append(holder)
        return holder

    yield take
    for holder in holders:
        if holder.in_transaction:
            holder.execute("COMMIT")
        holder.close()


@pytest.fixture
def held(hold):
    return hold()


def stored(win, key):
    conn = win.ctx.connect("me")
    try:
        return settings.get(conn, key)
    finally:
        conn.close()


def picks(win, *keys):
    conn = win.ctx.connect("me")
    try:
        recs = [Rec(kind="anime", item_key=k, title=f"Example Show {k}", score=8.0) for k in keys]
        recommend.save_run(conn, "anime", recs, {"rated": 2})
    finally:
        conn.close()
    win.for_you.reload()
    win.show_page("For You")
    return win.for_you.lists["anime"]


def dismissed(win):
    conn = win.ctx.connect("me")
    try:
        return [r[0] for r in conn.execute("SELECT item_key FROM rec_dismissed ORDER BY rowid")]
    finally:
        conn.close()


def test_a_save_during_a_held_write_lock_returns_at_once_and_lands_after(me, held, qtbot):
    page = me.settings
    page.inputs["display_name"].setText("Me Later")
    started = time.monotonic()
    assert page.save_settings()
    assert time.monotonic() - started < 1.0  # it used to wait up to the 10 s busy timeout
    assert not me.ctx.writes.idle()
    assert page.settings_message.text() == "Saving..."
    qtbot.wait(300)  # the window keeps running while the write waits its turn
    assert stored(me, "display_name") == "Me"
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "display_name") == "Me Later"
    assert page.settings_message.text() == "Settings saved."
    assert me.profile_picker.currentText() == "Me Later"  # the follow-up ran after it


def test_not_interested_during_a_held_lock_fades_at_once_and_hides_after(me, hold, qtbot):
    tab = picks(me, "11", "12")
    held = hold()
    started = time.monotonic()
    tab.select(0)
    tab.detail.dismiss_button.click()
    assert time.monotonic() - started < 1.0
    assert dismissed(me) == []
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert dismissed(me) == ["11"]
    assert [t.rec.item_key for t in tab.tiles] == ["12"]
    assert "Hidden Example Show 11" in me.for_you.status.text()


def test_a_failed_hide_says_so_and_brings_the_tile_back(me, hold, qtbot):
    me.ctx.writes.busy_timeout_ms = 100
    tab = picks(me, "11", "12")
    hold()
    tab.select(0)
    tab.detail.dismiss_button.click()
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert dismissed(me) == []
    assert me.toast.text().startswith("Couldn't hide Example Show 11.")
    assert "busy" in me.toast.text()
    assert [t.rec.item_key for t in tab.tiles] == ["11", "12"]
    assert tab.tile_for("11").graphicsEffect() is None  # not left faded out
    assert "Hidden" not in me.for_you.status.text()


def test_a_failed_undo_keeps_the_row_and_its_button(me, qtbot):
    conn = me.ctx.connect("me")
    recommend.dismiss(conn, "film", "11", "Invented Film")
    conn.close()
    card = me.settings.hidden_picks
    card.refresh()
    holder = db.connect(profiles.db_path("me"), setup=False)
    holder.execute("BEGIN IMMEDIATE")
    try:
        me.ctx.writes.busy_timeout_ms = 100
        card.rows[0].undo.click()
        assert not card.rows[0].undo.isEnabled()  # one click is enough while it saves
        qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    finally:
        holder.execute("COMMIT")
        holder.close()
    assert [r.title.text() for r in card.rows] == ["Invented Film"]
    assert card.rows[0].undo.isEnabled()
    assert me.toast.text().startswith("Couldn't undo hiding Invented Film.")
    assert not me._recompute_pending  # nothing to recompute: it's still hidden


def test_a_failed_settings_save_keeps_the_form_and_says_so(me, held, qtbot):
    me.ctx.writes.busy_timeout_ms = 100
    page = me.settings
    page.inputs["display_name"].setText("Me Again")
    assert page.save_settings()
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "display_name") == "Me"
    assert page.inputs["display_name"].text() == "Me Again"  # still typed, to save again
    assert "weren't saved" in page.settings_message.text()
    assert me.toast.text().startswith("Couldn't save your settings.")
    held.execute("COMMIT")
    assert page.save_settings()  # and the next click works
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "display_name") == "Me Again"


def test_a_save_reloads_only_the_fields_left_alone_since_the_click(me, held, qtbot):
    """The reload after a save used to put back every field, throwing away anything
    changed while the save waited on a sync (up to the 10 s busy timeout)."""
    page = me.settings
    nsfw = stored(me, "include_nsfw")
    page.inputs["display_name"].setText("  Me Later  ")
    assert page.save_settings()
    page.inputs["include_nsfw"].setChecked(not nsfw)  # changed while the save waits
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert page.inputs["display_name"].text() == "Me Later"  # reloaded, as stored
    assert page.inputs["include_nsfw"].isChecked() is (not nsfw)  # kept, to save next
    assert stored(me, "include_nsfw") is nsfw
    assert page.save_settings()
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "include_nsfw") is (not nsfw)
    assert page.inputs["include_nsfw"].isChecked() is (not nsfw)


def test_two_quick_writes_apply_in_click_order(me, hold, qtbot):
    tab = picks(me, "11", "12", "13")
    held = hold()
    page = me.settings
    page.inputs["display_name"].setText("First")
    assert page.save_settings()
    page.inputs["display_name"].setText("Second")
    assert page.save_settings()
    tab.select(1)
    tab.detail.dismiss_button.click()
    tab.select(0)
    tab.detail.dismiss_button.click()
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "display_name") == "Second"
    assert me.profile_picker.currentText() == "Second"
    assert dismissed(me) == ["12", "11"]
    assert [t.rec.item_key for t in tab.tiles] == ["13"]


def test_the_queue_runs_writes_and_follow_ups_in_order(me, held, qtbot):
    order, followed = [], []

    def write(n):
        def run(conn):
            conn.execute("UPDATE app_settings SET updated_at = updated_at")
            order.append(n)
            return n

        return run

    for n in range(5):
        assert me.ctx.writes.submit("me", write(n), lambda result, error: followed.append(result))
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert order == [0, 1, 2, 3, 4] and followed == [0, 1, 2, 3, 4]


def test_a_write_for_a_deleted_profile_is_refused_and_reported(me, qtbot):
    errors = []
    assert me.settings.delete_profile(confirmed=True)
    assert not me.ctx.writes.submit(
        "me", lambda conn: None, lambda result, error: errors.append(error), failure="Nope."
    )
    assert errors == ["The profile was deleted."]
    assert me.toast.text() == "Nope. The profile was deleted."
    assert me.ctx.writes.idle()
    assert not profiles.exists("me")  # nothing created an empty one


def test_a_save_landing_during_close_starts_no_recompute(me, held, qtbot, monkeypatch):
    """A follow-up delivered after the close was accepted used to start a recompute after
    ctx.shutdown(), and Qt aborted on exit."""
    started = []
    real = me.for_you.start_refresh
    monkeypatch.setattr(
        me.for_you, "start_refresh", lambda fetch=True: started.append(real(fetch=fetch))
    )
    page = me.settings
    page.set_mode("advanced")
    page.inputs["rec_min_raters"].setValue(1234)  # a REC_SETTINGS key: it would recompute
    assert page.save_settings()
    held.execute("COMMIT")
    me.close()  # waits for the write; its follow-up arrives once the close is accepted
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert stored(me, "rec_min_raters") == 1234
    assert started == [] and not me.for_you.is_refreshing()
    # And the page itself refuses to start one once closing.
    assert real(fetch=False) is None


def test_a_save_in_another_profile_finishes_its_own_follow_up(me, hold, qtbot):
    """A save on its way in one profile no longer counts as saved in the next one, which
    left "Saving..." on screen for good."""
    held = hold()
    page = me.settings
    page.inputs["display_name"].setText("Same Name")
    assert page.save_settings()  # profile me, waiting on the lock
    assert me.new_profile(("other", "Other"))
    page.inputs["display_name"].setText("Same Name")
    assert page.save_settings()
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert page.settings_message.text() == "Settings saved."
    conn = me.ctx.connect("other")
    try:
        assert settings.get(conn, "display_name") == "Same Name"
    finally:
        conn.close()
    assert stored(me, "display_name") == "Same Name"


def test_closing_waits_for_a_queued_write(me, held, qtbot):
    page = me.settings
    page.inputs["display_name"].setText("Saved On Close")
    assert page.save_settings()
    held.execute("COMMIT")
    me.close()
    # Closing no longer blocks: it hides the window and finishes once the write is done.
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    conn = sqlite3.connect(profiles.db_path("me"))
    try:
        row = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key = 'display_name'"
        ).fetchone()
    finally:
        conn.close()
    assert row[0] == "Saved On Close"


def test_a_field_whose_first_save_failed_is_written_by_the_second(me, qtbot, monkeypatch):
    """Save two counted on save one to store the name, then save one failed: the name was
    never written, and the reload put the old one back over what was typed."""
    from taste.desktop import settings_page

    real = settings_page.write_settings
    calls = []

    def flaky(conn, values):
        calls.append(dict(values))
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        real(conn, values)

    monkeypatch.setattr(settings_page, "write_settings", flaky)
    page = me.settings
    page.set_mode("advanced")
    page.inputs["display_name"].setText("Typed Name")
    assert page.save_settings()  # first save, on its way
    page.inputs["rec_min_raters"].setValue(1234)
    assert page.save_settings()  # second save, before the first has reported
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert "display_name" in calls[1]
    assert stored(me, "display_name") == "Typed Name"
    assert stored(me, "rec_min_raters") == 1234
    assert page.inputs["display_name"].text() == "Typed Name"


def test_a_hide_still_closes_up_when_a_redraw_ended_its_fade(me, hold, qtbot, monkeypatch):
    """A refresh that redraws the list during the fade deletes the faded tile and its
    callback with it; the hidden pick used to stay on screen after the write."""
    from dataclasses import replace

    from taste.desktop import motion

    monkeypatch.setattr(motion, "fade_out", lambda widget, done: None)  # never finishes
    tab = picks(me, "11", "12")
    held = hold()
    tab.select(0)
    tab.detail.dismiss_button.click()
    faded = tab.tile_for("11")
    tab.recs = [
        replace(r, title=r.title + " (changed)") if r.item_key == "11" else r for r in tab.recs
    ]
    tab.render(me.ctx, me.for_you.open_link, me.for_you.dismiss)  # rebuilds that tile
    assert tab.tile_for("11") is not faded
    held.execute("COMMIT")
    qtbot.waitUntil(me.ctx.writes.idle, timeout=15000)
    assert dismissed(me) == ["11"]
    assert [t.rec.item_key for t in tab.tiles] == ["12"]
