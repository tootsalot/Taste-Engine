"""The weekly backup: when one is due, where it goes, and how many are kept."""

import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from taste import auto_backup, backup, profiles, settings
from taste.config import data_dir
from taste.secrets_store import SecretStore

NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def me():
    profiles.create("me", "Me")
    return "me"


def test_a_profile_with_no_backup_is_due(me):
    assert auto_backup.last_backup(me) is None
    assert auto_backup.is_due(me, NOW)


def test_a_backup_goes_into_the_data_folders_backups_folder_per_profile(me):
    path = auto_backup.run(me, NOW)
    assert path.parent == data_dir() / "backups" / "me"
    assert backup.read_manifest(path)["profile_id"] == "me"
    assert auto_backup.last_backup(me) == NOW


def test_due_after_seven_days_not_before(me):
    auto_backup.run(me, NOW)
    assert not auto_backup.is_due(me, NOW + timedelta(days=6, hours=23, minutes=59))
    assert auto_backup.is_due(me, NOW + timedelta(days=7))
    assert auto_backup.is_due(me, NOW + timedelta(days=30))


def test_a_last_backup_far_in_the_future_does_not_hold_backups_off(me):
    # The clock was wrong once: a stamp from next year must not mean "never due".
    auto_backup.run(me, NOW + timedelta(days=400))
    assert auto_backup.is_due(me, NOW)


def test_a_future_stamped_backup_is_replaced_once_and_the_new_one_is_kept(me):
    # The clock was wrong once and left a backup stamped next year. Two checks in a row
    # (each making a backup when one is due) must make exactly one new backup, and
    # rotation must never delete the one just written.
    future = NOW + timedelta(days=400)
    auto_backup.run(me, future)
    made = 0
    for _ in range(2):
        if auto_backup.is_due(me, NOW):
            auto_backup.run(me, NOW)
            made += 1
    assert made == 1
    stamps = {when for when, _ in auto_backup.backups(me)}
    assert NOW in stamps


def test_rotation_ranks_future_stamps_as_oldest(me):
    for days in (400, 401, 402, 403):
        auto_backup.run(me, NOW + timedelta(days=days))
    # Four wrong-clock backups fill the folder; the first real one must survive.
    path = auto_backup.run(me, NOW)
    assert path.exists()
    assert len(auto_backup.backups(me)) == auto_backup.KEEP
    assert NOW in {when for when, _ in auto_backup.backups(me)}


def test_the_last_backup_shown_ignores_a_future_stamp(me):
    auto_backup.run(me, NOW - timedelta(days=3))
    auto_backup.run(me, NOW + timedelta(days=400))
    assert auto_backup.last_backup(me, NOW) == NOW - timedelta(days=3)


def test_only_the_last_four_are_kept(me):
    for week in range(6):
        auto_backup.run(me, NOW + timedelta(days=7 * week))
    found = auto_backup.backups(me)
    assert len(found) == auto_backup.KEEP == 4
    assert [when for when, _ in found] == [NOW + timedelta(days=7 * week) for week in (5, 4, 3, 2)]
    assert len(list(auto_backup.folder(me).iterdir())) == 4


def test_other_files_in_the_folder_are_left_alone(me):
    folder = auto_backup.folder(me)
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("mine")
    (folder / "backup-not-a-date.tasteprofile").write_bytes(b"x")
    for week in range(6):
        auto_backup.run(me, NOW + timedelta(days=7 * week))
    assert (folder / "notes.txt").read_text() == "mine"
    assert (folder / "backup-not-a-date.tasteprofile").exists()
    assert len(auto_backup.backups(me)) == 4


def test_a_backup_cut_short_long_ago_does_not_stay_forever(me):
    """The app killed mid-backup leaves a file as big as the backup. A day later it goes;
    a recent one (a backup still being written) and anything else stays."""
    import os
    import time

    folder = auto_backup.folder(me)
    folder.mkdir(parents=True)
    old, fresh = folder / ".taste-backup-old", folder / ".taste-backup-fresh"
    other = folder / ".hidden-notes"
    for path in (old, fresh, other):
        path.write_bytes(b"x")
    long_ago = time.time() - 2 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    auto_backup.run(me, NOW)
    assert not old.exists()
    assert fresh.exists() and other.exists()


def test_each_profile_keeps_its_own_four(me):
    profiles.create("you", "You")
    for week in range(5):
        auto_backup.run(me, NOW + timedelta(days=7 * week))
    auto_backup.run("you", NOW)
    assert len(auto_backup.backups(me)) == 4
    assert len(auto_backup.backups("you")) == 1


def test_a_failed_backup_leaves_the_earlier_ones_and_no_stray_file(me):
    first = auto_backup.run(me, NOW)
    profiles.db_path(me).unlink()
    with pytest.raises(profiles.ProfileError):
        auto_backup.run(me, NOW + timedelta(days=7))
    assert [path for _, path in auto_backup.backups(me)] == [first]
    assert [p.name for p in auto_backup.folder(me).iterdir()] == [first.name]


def test_keys_never_go_into_a_backup(me):
    store = SecretStore()
    store.set(me, "MAL_CLIENT_ID", "invented-secret-key")
    keys = profiles.profiles_dir() / f"{me}.keys.json"
    keys.write_text('{"MAL_CLIENT_ID": "invented-secret-key"}')
    path = auto_backup.run(me, NOW)
    with zipfile.ZipFile(path) as archive:
        assert not any("keys" in name for name in archive.namelist())
        assert b"invented-secret-key" not in b"".join(archive.read(n) for n in archive.namelist())


def test_the_backup_can_be_restored(me):
    path = auto_backup.run(me, NOW)
    restored = backup.restore(path, "restored")
    assert restored.profile_id == "restored"


# -- where backups go (the person's choice, one folder for every profile) ------------


@pytest.fixture
def mine(tmp_path):
    """A folder outside the data folder, as a person would pick."""
    folder = tmp_path / "my backups"
    folder.mkdir()
    return folder


def test_without_a_choice_backups_use_the_default_folder_and_no_answer_is_recorded():
    assert auto_backup.root_folder() == data_dir() / "backups"
    assert not auto_backup.is_custom() and not auto_backup.choice_made()


def test_a_backup_goes_to_the_chosen_folder_in_a_subfolder_per_profile(me, mine):
    assert auto_backup.set_folder(mine) == mine
    path = auto_backup.run(me, NOW)
    assert path.parent == mine / "me"
    assert auto_backup.last_backup(me) == NOW
    assert not (data_dir() / "backups").exists()  # nothing went to the old place


def test_the_chosen_folder_is_one_for_every_profile(me, mine):
    profiles.create("you", "You")
    auto_backup.set_folder(mine)
    auto_backup.run(me, NOW)
    auto_backup.run("you", NOW)
    assert sorted(p.name for p in mine.iterdir()) == ["me", "you"]


def test_the_choice_is_recorded_for_the_app_and_for_the_uninstaller(mine):
    auto_backup.set_folder(mine)
    assert auto_backup.choice_made() and auto_backup.chosen_root() == mine
    note = data_dir() / auto_backup.POINTER_FILE
    # One line, UTF-8 with a byte order mark (what Inno Setup reads).
    assert note.read_bytes().startswith(b"\xef\xbb\xbf")
    assert note.read_text(encoding="utf-8-sig").strip() == str(mine)


def test_keeping_the_default_is_an_answer_too_and_clears_the_note(mine):
    auto_backup.set_folder(mine)
    auto_backup.set_folder(None)
    assert auto_backup.choice_made() and not auto_backup.is_custom()
    assert auto_backup.root_folder() == data_dir() / "backups"
    assert not (data_dir() / auto_backup.POINTER_FILE).exists()


def test_choosing_the_default_folder_by_its_path_keeps_the_default():
    auto_backup.set_folder(data_dir() / "backups")
    assert auto_backup.choice_made() and not auto_backup.is_custom()


def test_a_relative_folder_is_refused():
    with pytest.raises(auto_backup.FolderError, match="full path"):
        auto_backup.set_folder("backups")
    assert not auto_backup.choice_made()


def test_a_folder_inside_the_data_folder_is_refused(tmp_path):
    for inside in (data_dir(), data_dir() / "profiles", data_dir() / "cache" / "x"):
        with pytest.raises(auto_backup.FolderError, match="outside the app's data folder"):
            auto_backup.set_folder(inside)
    assert not auto_backup.choice_made()


def test_a_folder_that_cant_be_written_is_refused_and_leaves_the_choice(tmp_path, mine):
    auto_backup.set_folder(mine)
    a_file = tmp_path / "not-a-folder"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(auto_backup.FolderError, match="can't be written"):
        auto_backup.set_folder(a_file)
    assert auto_backup.chosen_root() == mine  # unchanged


def test_a_new_folder_is_made_when_its_parent_exists(tmp_path):
    new = tmp_path / "later" / "backups"
    assert auto_backup.set_folder(new) == new and new.is_dir()
    assert list(new.iterdir()) == []  # the write test leaves nothing behind


def test_a_chosen_folder_that_went_missing_is_an_error_not_a_fallback(me, mine):
    auto_backup.set_folder(mine)
    mine.rmdir()
    with pytest.raises(auto_backup.FolderError, match=r"my backups.*isn't there"):
        auto_backup.require_root(auto_backup.root_folder(), auto_backup.is_custom())
    auto_backup.require_root(data_dir() / "never-made", False)  # the default is made when needed
    assert auto_backup.last_backup(me) is None  # and the default folder was never touched
    assert not (data_dir() / "backups").exists()


def test_a_folder_with_backups_in_it_is_recognised(me, mine, tmp_path):
    assert not auto_backup.has_backups(mine) and not auto_backup.has_backups(tmp_path / "none")
    auto_backup.run(me, NOW, root=mine)
    assert auto_backup.has_backups(mine)
    (mine / "other").mkdir()
    (mine / "other" / "notes.txt").write_text("x", encoding="utf-8")
    assert auto_backup.has_backups(mine)


def test_the_app_flag_records_the_folder_without_a_window(mine):
    from taste import desktop

    assert desktop.main(["taste-engine", "--set-backup-folder", str(mine)]) == 0
    assert auto_backup.chosen_root() == mine and auto_backup.choice_made()


def test_the_app_flag_records_the_default_as_an_answer(mine):
    from taste import desktop

    assert desktop.main(["taste-engine", "--set-backup-folder", str(data_dir() / "backups")]) == 0
    assert auto_backup.choice_made() and not auto_backup.is_custom()


def test_the_app_flag_takes_the_data_folder_the_installer_means(mine, tmp_path):
    from taste import desktop

    other = tmp_path / "other data"
    assert desktop.main(["taste-engine", "--set-backup-folder", str(mine), str(other)]) == 0
    assert (other / "ui_state.json").is_file()
    assert (other / auto_backup.POINTER_FILE).is_file()


def test_the_app_flag_fails_for_a_folder_it_cant_use(tmp_path):
    from taste import desktop

    assert desktop.main(["taste-engine", "--set-backup-folder", "relative"]) == 1
    assert desktop.main(["taste-engine", "--set-backup-folder"]) == 1
    assert not auto_backup.choice_made()


def test_the_installer_looks_for_what_the_app_writes(mine):
    """The setup script finds the answer with a plain text search, so the file the app
    writes must hold exactly what it searches for."""
    iss = Path(__file__).resolve().parent.parent / "packaging" / "taste-engine.iss"
    script = iss.read_text(encoding="utf-8")
    marker = '"backup_folder_chosen": true'
    assert marker in script
    auto_backup.set_folder(mine)
    assert marker in (data_dir() / "ui_state.json").read_text(encoding="utf-8")
    assert auto_backup.POINTER_FILE in script and "--set-backup-folder" in script


# -- how often, and how many are kept -------------------------------------------------


@pytest.mark.parametrize(("every", "days"), [("daily", 1), ("weekly", 7), ("monthly", 30)])
def test_the_due_check_follows_how_often_the_profile_backs_up(me, every, days):
    from taste import db

    conn = db.connect(profiles.db_path(me))
    try:
        settings.set_value(conn, "backup_every", every)
        span, _keep = auto_backup.schedule(conn)
    finally:
        conn.close()
    assert span == timedelta(days=days)
    auto_backup.run(me, NOW)
    just_before = NOW + span - timedelta(minutes=1)
    assert not auto_backup.is_due(me, just_before, span)
    assert auto_backup.is_due(me, NOW + span, span)


def test_a_profile_that_never_chose_keeps_weekly_and_four(me):
    from taste import db

    conn = db.connect(profiles.db_path(me))
    try:
        assert auto_backup.schedule(conn) == (auto_backup.BACKUP_EVERY, auto_backup.KEEP)
    finally:
        conn.close()
    assert timedelta(days=7) == auto_backup.BACKUP_EVERY and auto_backup.KEEP == 4


@pytest.mark.parametrize("keep", [2, 4, 8, 12])
def test_only_the_newest_chosen_number_are_kept(me, keep):
    for day in range(14):
        auto_backup.run(me, NOW + timedelta(days=day), keep=keep)
    found = auto_backup.backups(me)
    assert len(found) == keep
    assert found[0][0] == NOW + timedelta(days=13)  # the newest stay


def test_lowering_the_number_prunes_at_the_next_backup(me):
    for day in range(8):
        auto_backup.run(me, NOW + timedelta(days=day), keep=8)
    assert len(auto_backup.backups(me)) == 8
    auto_backup.run(me, NOW + timedelta(days=8), keep=2)
    assert len(auto_backup.backups(me)) == 2


# -- the uninstaller's "Also delete my backups" ---------------------------------------


def test_deleting_backups_removes_only_the_files_the_app_made(me, mine):
    auto_backup.run(me, NOW, root=mine)
    auto_backup.run(me, NOW + timedelta(days=7), root=mine)
    (mine / "me" / ".taste-backup-abc123").write_bytes(b"half written")
    (mine / "me" / "my-notes.txt").write_text("not ours", encoding="utf-8")
    (mine / "holiday photos").mkdir()
    (mine / "holiday photos" / "1.jpg").write_bytes(b"x")
    (mine / "readme.txt").write_text("not ours either", encoding="utf-8")

    assert auto_backup.delete_backups(mine) == 3  # two backups and the half-written one
    assert sorted(p.name for p in mine.iterdir()) == ["holiday photos", "me", "readme.txt"]
    assert [p.name for p in (mine / "me").iterdir()] == ["my-notes.txt"]  # its folder stays
    assert (mine / "holiday photos" / "1.jpg").is_file()


def test_deleting_backups_tidies_empty_subfolders_and_the_empty_folder(me, mine):
    profiles.create("you", "You")
    auto_backup.run(me, NOW, root=mine)
    auto_backup.run("you", NOW, root=mine)
    assert auto_backup.delete_backups(mine) == 2
    assert not mine.exists()  # nothing else was in it


def test_removing_the_chosen_folder_forgets_the_choice_so_the_app_asks_again(me, mine):
    """Profiles kept, backups deleted: the settings must not keep naming a folder that is
    gone, or every backup after a reinstall fails."""
    auto_backup.set_folder(mine)
    auto_backup.run(me, NOW)
    assert auto_backup.delete_backups(mine) == 1
    assert not mine.exists()
    assert not auto_backup.is_custom() and not auto_backup.choice_made()
    assert auto_backup.root_folder() == data_dir() / "backups"
    assert not (data_dir() / auto_backup.POINTER_FILE).exists()
    assert auto_backup.run(me, NOW).parent == data_dir() / "backups" / "me"


def test_the_choice_stays_when_the_chosen_folder_is_kept_or_another_is_cleaned(me, mine, tmp_path):
    auto_backup.set_folder(mine)
    (mine / "elsewhere.txt").write_text("x", encoding="utf-8")
    auto_backup.run(me, NOW)
    auto_backup.delete_backups(mine)  # not empty afterwards: the folder, and the choice, stay
    assert auto_backup.chosen_root() == mine and auto_backup.choice_made()
    other = tmp_path / "other"
    other.mkdir()
    auto_backup.delete_backups(other)  # a different folder: the choice isn't touched
    assert auto_backup.chosen_root() == mine and auto_backup.choice_made()


def test_deleting_backups_keeps_a_folder_with_other_things_in_it(me, mine):
    auto_backup.run(me, NOW, root=mine)
    (mine / "elsewhere.txt").write_text("x", encoding="utf-8")
    auto_backup.delete_backups(mine)
    assert [p.name for p in mine.iterdir()] == ["elsewhere.txt"]


def test_deleting_the_default_backups_folder(me):
    auto_backup.run(me, NOW)
    default = auto_backup.default_root()
    auto_backup.delete_backups(default)
    assert not default.exists()


def test_deleting_backups_from_a_missing_folder_is_fine_and_a_relative_one_is_refused(tmp_path):
    assert auto_backup.delete_backups(tmp_path / "never-made") == 0
    with pytest.raises(auto_backup.FolderError):
        auto_backup.delete_backups("backups")


def test_deleting_backups_never_follows_a_link_out_of_the_folder(me, mine, tmp_path):
    outside = tmp_path / "outside"
    (outside).mkdir()
    keep_me = outside / "backup-20261128-120000.tasteprofile"
    keep_me.write_bytes(b"not in the backup folder")
    try:
        (mine / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make links")
    auto_backup.delete_backups(mine)
    assert keep_me.is_file()


def test_deleting_backups_never_follows_a_junction_out_of_the_folder(me, mine, tmp_path):
    """A Windows junction is not a symbolic link to Path.is_symlink, and needs no rights
    to make: a backup-named file behind one must stay."""
    import subprocess
    import sys

    if sys.platform != "win32":
        pytest.skip("junctions are a Windows thing")
    outside = tmp_path / "outside"
    outside.mkdir()
    keep_me = outside / "backup-20261128-120000.tasteprofile"
    keep_me.write_bytes(b"not in the backup folder")
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(mine / "linked"), str(outside)], capture_output=True
    )
    if made.returncode != 0:
        pytest.skip("couldn't make a junction")
    auto_backup.delete_backups(mine)
    assert keep_me.is_file()
    assert outside.is_dir()


def test_deleting_backups_leaves_empty_folders_it_did_not_empty(me, mine):
    """Only a profile's folder that held our files goes; a folder that was already empty
    belongs to whoever made it (a folder the person chose and keeps things in)."""
    (mine / "Pictures").mkdir()
    auto_backup.run(me, NOW, root=mine)
    auto_backup.delete_backups(mine)
    assert [p.name for p in mine.iterdir()] == ["Pictures"]


def test_the_app_flag_deletes_backups_without_a_window(me, mine):
    from taste import desktop

    auto_backup.run(me, NOW, root=mine)
    assert desktop.main(["taste-engine", "--delete-backups", str(mine)]) == 0
    assert not mine.exists()
    assert desktop.main(["taste-engine", "--delete-backups", "relative"]) == 1
    assert desktop.main(["taste-engine", "--delete-backups"]) == 1
