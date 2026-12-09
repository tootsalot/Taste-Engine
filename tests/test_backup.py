"""Profile backups use invented data and reject untrusted archives."""

import json
import os
import sqlite3
import stat
import zipfile

import pytest

from taste import backup, db, profiles, settings
from taste.config import data_dir
from taste.secrets_store import SecretStore


def test_round_trip_has_rows_recaps_picture_and_no_keys(tmp_path):
    profiles.create("example_user", "Example profile")
    conn = profiles.open_profile("example_user")
    settings.set_value(conn, "timezone", "Asia/Tokyo")
    conn.close()
    folder = data_dir() / "recaps" / "example_user" / "2025"
    folder.mkdir(parents=True)
    (folder / "recap.json").write_text('{"example": true}')
    (folder / "cover.png").write_bytes(b"example picture")
    profiles.picture_path("example_user").write_bytes(b"example avatar")
    SecretStore().set("example_user", "MAL_CLIENT_ID", "invented-key")
    target = tmp_path / "example.tasteprofile"
    backup.create("example_user", target)
    with zipfile.ZipFile(target) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "profile.db",
            "picture.png",
            "recaps/2025/recap.json",
            "recaps/2025/cover.png",
        }
        assert b"invented-key" not in b"".join(archive.read(n) for n in archive.namelist())
    with pytest.raises(profiles.ProfileError, match="new|exists"):
        backup.restore(target)
    restored = backup.restore(target, "restored")
    assert restored.profile_id == "restored"
    with profiles.open_profile("restored") as conn:
        assert settings.get(conn, "timezone") == "Asia/Tokyo"
    assert profiles.picture_path("restored").read_bytes() == b"example avatar"
    assert (data_dir() / "recaps/restored/2025/cover.png").read_bytes() == b"example picture"
    assert SecretStore().get("restored", "MAL_CLIENT_ID") is None


def archive_file(tmp_path, entries, version=1):
    path = tmp_path / "unsafe.tasteprofile"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format": version,
                    "profile_id": "restored",
                    "display_name": "Example",
                    "app_version": "2.5.0",
                    "created_at": "2026-01-01 00:00:00",
                }
            ),
        )
        for name, content in entries:
            archive.writestr(name, content)
    return path


@pytest.mark.parametrize(
    "name", ["../outside", "/absolute", "recaps/../bad", "recaps\\bad", "keys.json"]
)
def test_rejects_unsafe_members(tmp_path, name):
    with pytest.raises(backup.BackupError):
        backup.restore(archive_file(tmp_path, [(name, b"bad")]))
    assert not profiles.exists("restored")


def test_rejects_newer_formats_and_oversize_and_links(tmp_path, monkeypatch):
    with pytest.raises(backup.BackupError, match="format"):
        backup.restore(archive_file(tmp_path, [("profile.db", b"example")], version=999))
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 100)
    with pytest.raises(backup.BackupError, match="large|size"):
        backup.restore(archive_file(tmp_path, [("profile.db", b"x" * 101)]))
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 1 << 30)
    link = zipfile.ZipInfo("recaps/link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(backup.BackupError, match="link|regular"):
        backup.restore(archive_file(tmp_path, [(link, b"/outside")]))


def test_rejects_a_backup_from_a_newer_app(tmp_path):
    path = archive_file(tmp_path, [("profile.db", b"example")])
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    manifest["app_version"] = "99.0.0"
    newer = tmp_path / "newer.tasteprofile"
    with zipfile.ZipFile(newer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("profile.db", b"example")
    with pytest.raises(backup.BackupError, match="newer"):
        backup.restore(newer)
    with pytest.raises(backup.BackupError, match="newer"):
        backup.read_manifest(newer)
    assert not profiles.exists("restored")


def test_a_manifest_id_with_a_line_break_is_refused(tmp_path):
    """An archive names the profile it restores as. A regex `$` also matched before a final
    line break, so "restored\\n" passed the id check and became part of a file name."""
    profiles.create("example_user")
    good = tmp_path / "good.tasteprofile"
    backup.create("example_user", good)
    target = tmp_path / "renamed.tasteprofile"
    with zipfile.ZipFile(good) as source, zipfile.ZipFile(target, "w") as archive:
        for member in source.infolist():
            data = source.read(member)
            if member.filename == "manifest.json":
                data = json.dumps({**json.loads(data), "profile_id": "restored\n"})
            archive.writestr(member, data)
    with pytest.raises(profiles.ProfileError):
        backup.restore(target)
    assert [p.profile_id for p in profiles.list_profiles()] == ["example_user"]


def test_a_backup_whose_setup_fails_leaves_nothing_behind(tmp_path):
    """A database that passes the checks but can't be set up (a table where a view of the
    same name should be indexed) used to leave its staging copy in the profiles folder on
    Windows: the open connection kept the file from being deleted."""
    made = tmp_path / "odd.db"
    conn = sqlite3.connect(made)
    conn.execute("CREATE TABLE app_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT)")
    conn.execute("CREATE VIEW core_behavior_events AS SELECT 1 AS event_id")
    conn.commit()
    conn.close()
    with pytest.raises(backup.BackupError):
        backup.restore(archive_file(tmp_path, [("profile.db", made.read_bytes())]))
    assert list(profiles.profiles_dir().iterdir()) == []


def test_damaged_database_leaves_no_profile(tmp_path):
    with pytest.raises(backup.BackupError):
        backup.restore(archive_file(tmp_path, [("profile.db", b"not sqlite")]))
    assert not profiles.exists("restored")


def test_retained_recaps_are_not_overwritten(tmp_path):
    profiles.create("example_user")
    target = tmp_path / "example.tasteprofile"
    backup.create("example_user", target)
    retained = data_dir() / "recaps/restored"
    retained.mkdir(parents=True)
    (retained / "kept.json").write_text("kept")
    with pytest.raises(profiles.ProfileError):
        backup.restore(target, "restored")
    assert (retained / "kept.json").read_text() == "kept"


def test_live_wal_and_old_schema(tmp_path):
    profiles.create("example_user")
    conn = profiles.open_profile("example_user")
    settings.set_value(conn, "display_name", "Example live")
    conn.execute("ALTER TABLE stg_mal_anime DROP COLUMN broadcast_time")
    target = tmp_path / "live.tasteprofile"
    backup.create("example_user", target)
    conn.close()
    result = backup.restore(target, "live_copy")
    with db.connect(result.path) as restored:
        assert settings.get(restored, "display_name") == "Example live"
        assert "broadcast_time" in {
            r[1] for r in restored.execute("PRAGMA table_info(stg_mal_anime)")
        }


def test_a_restored_backup_always_gets_the_full_setup(tmp_path, monkeypatch):
    profiles.create("example_user")
    target = tmp_path / "example.tasteprofile"
    backup.create("example_user", target)
    calls = []
    real = db.apply_schema
    monkeypatch.setattr(db, "apply_schema", lambda conn: (calls.append(1), real(conn)))
    result = backup.restore(target, "restored")
    assert calls == [1]
    with db.connect(result.path, setup=False) as restored:
        assert db.is_set_up(restored)


def test_cli_backup_restore(tmp_path, capsys):
    from taste.__main__ import main

    profiles.create("example_user")
    target = tmp_path / "cli.tasteprofile"
    assert main(["--profile", "example_user", "backup", str(target)]) == 0
    assert main(["restore", str(target), "--as", "cli_copy"]) == 0
    assert profiles.exists("cli_copy")
    assert main(["restore", str(target), "--as", "cli_copy"]) == 2
    assert "exists" in capsys.readouterr().err


def test_desktop_backup_and_restore_with_paths(qtbot, tmp_path):
    from taste.desktop.context import AppContext
    from taste.desktop.main_window import MainWindow

    win = MainWindow(AppContext())
    qtbot.addWidget(win)
    win.new_profile(("example_user", "Example"))
    target = tmp_path / "desktop.tasteprofile"
    assert win.settings.backup_profile(target)
    qtbot.waitUntil(lambda: not win.settings.is_transferring(), timeout=10000)
    qtbot.waitUntil(target.is_file)
    assert win.settings.restore_profile(target, "restored")
    qtbot.waitUntil(lambda: win.current_profile() == "restored", timeout=10000)
    assert win.ctx.threads
    win.close()


def test_restore_offers_the_backups_own_id(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from taste.desktop import sheets
    from taste.desktop.context import AppContext
    from taste.desktop.main_window import MainWindow

    profiles.create("example_user", "Example")
    target = tmp_path / "moving.tasteprofile"
    backup.create("example_user", target)
    asked = []

    def answer(_parent, _title, prompt, text="", yes="OK"):
        asked.append((prompt, text))
        return ""  # left as it was: keep the backup's own id

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(target), ""))
    monkeypatch.setattr(sheets, "ask_text", answer)  # an in-app sheet (was a QInputDialog)
    # Here the id is taken, so the prompt says so.
    win = MainWindow(AppContext())
    qtbot.addWidget(win)
    assert win.settings.restore_profile()
    qtbot.waitUntil(lambda: not win.settings.is_transferring(), timeout=10000)
    assert asked[-1] == ("That id is already used here. Type a new one.", "example_user")
    win.close()
    # A new computer: the backup's id is offered and kept.
    monkeypatch.setenv("TASTE_DATA_DIR", str(tmp_path / "new-computer"))
    win = MainWindow(AppContext())
    qtbot.addWidget(win)
    assert win.settings.restore_profile()
    qtbot.waitUntil(lambda: win.current_profile() == "example_user", timeout=10000)
    assert asked[-1] == ("Profile id", "example_user")
    win.close()


def test_restore_inside_an_exception_handler_keeps_the_new_profile(tmp_path):
    profiles.create("example_user")
    target = tmp_path / "handled.tasteprofile"
    backup.create("example_user", target)
    try:
        raise ValueError("an unrelated handled exception")
    except ValueError:
        restored = backup.restore(target, "handled")
    assert restored.path.is_file()


def test_a_deeply_nested_manifest_is_a_damaged_backup(tmp_path):
    path = tmp_path / "nested.tasteprofile"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", "[" * 10_000 + "]" * 10_000)
        archive.writestr("profile.db", b"example")
    with pytest.raises(backup.BackupError, match="damaged"):
        backup.read_manifest(path)


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27)
# ---------------------------------------------------------------------------


def backup_with_extra_sql(tmp_path, statement):
    profiles.create("example_user")
    conn = profiles.open_profile("example_user")
    conn.execute(statement)
    conn.close()
    target = tmp_path / "extra.tasteprofile"
    backup.create("example_user", target)
    return target


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE VIRTUAL TABLE example_search USING fts5(body)",
        "CREATE/**/VIRTUAL TABLE example_search USING fts5(body)",
        "CREATE --\nVIRTUAL TABLE example_search USING fts5(body)",
    ],
)
def test_a_virtual_table_is_refused_however_it_is_written(tmp_path, statement):
    target = backup_with_extra_sql(tmp_path, statement)
    with pytest.raises(backup.BackupError, match="unsupported schema"):
        backup.restore(target, "restored")
    assert not profiles.exists("restored")


def test_a_schema_edited_by_hand_is_refused(tmp_path):
    """writable_schema lets a file hold schema text SQLite would never write itself, such
    as a virtual table spelled so that a text search misses it."""
    profiles.create("example_user")
    conn = profiles.open_profile("example_user")
    conn.execute("CREATE VIRTUAL TABLE example_search USING fts5(body)")
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute(
        "UPDATE sqlite_master SET sql = 'CREATE/**/VIRTUAL TABLE example_search USING "
        "fts5(body)' WHERE name = 'example_search'"
    )
    conn.execute("PRAGMA writable_schema = OFF")
    conn.close()
    target = tmp_path / "edited.tasteprofile"
    backup.create("example_user", target)
    with pytest.raises(backup.BackupError, match="unsupported schema"):
        backup.restore(target, "restored")
    assert not profiles.exists("restored")


def test_an_odd_app_version_never_breaks_the_version_check(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "__version__", "4.1.0.dev-local")
    path = archive_file(tmp_path, [("profile.db", b"example")])
    assert backup.read_manifest(path)["profile_id"] == "restored"
    monkeypatch.setattr(backup, "__version__", "4.1.0")
    for odd in ("9" * 5000, "1..2", None, ["4", "0"], 4.0):
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        manifest["app_version"] = odd
        other = tmp_path / "odd.tasteprofile"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("profile.db", b"example")
        assert backup.read_manifest(other)["profile_id"] == "restored"


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_junction_in_the_recaps_folder_is_left_out(tmp_path):
    import _winapi

    profiles.create("example_user")
    recaps = data_dir() / "recaps" / "example_user"
    (recaps / "2025").mkdir(parents=True)
    (recaps / "2025" / "card.png").write_bytes(b"example card")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_bytes(b"not part of the profile")
    _winapi.CreateJunction(str(outside), str(recaps / "elsewhere"))
    target = tmp_path / "junction.tasteprofile"
    backup.create("example_user", target)
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
    assert "recaps/2025/card.png" in names
    assert not any("elsewhere" in n or "private" in n for n in names)


def test_restore_copies_when_hard_links_are_not_possible(tmp_path, monkeypatch):
    """Hard links fail on FAT drives and some network folders."""
    profiles.create("example_user", "Example profile")
    target = tmp_path / "copy.tasteprofile"
    backup.create("example_user", target)

    def no_links(*args, **kwargs):
        raise OSError(1, "hard links aren't supported here")

    monkeypatch.setattr(os, "link", no_links)
    restored = backup.restore(target, "restored")
    with profiles.open_profile("restored") as conn:
        assert settings.get(conn, "display_name") == "Example profile"
    with pytest.raises(profiles.ProfileError):
        backup.restore(target, "restored")  # still never overwrites
    assert restored.path.is_file()
