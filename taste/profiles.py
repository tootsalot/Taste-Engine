"""Profiles: one SQLite database per profile, all in data/profiles/.

A profile holds one person's (or one account's) usernames, settings, and data.
The list of profiles is just the .db files in the folder, so there's no separate
registry to get out of sync. API keys live outside the database (see secrets_store).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sqlite3
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from taste import db, settings
from taste.config import data_dir, standalone_dir

DEFAULT_PROFILE = "default"


def profiles_dir() -> Path:
    return data_dir() / "profiles"


def legacy_db() -> Path:
    """Where Phase 1 kept its single database."""
    return data_dir() / "taste.db"


# Profile IDs become file names and URL segments, so they're strict. Checked with
# fullmatch: `$` also matches before a final line break, so "me\n" used to pass, and a
# backup's manifest could name a profile file with a line break in it.
_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")

# The Phase 1 database was built for the original owner, whose Last.fm only
# receives desktop scrobbles. The migrated profile keeps that label and note.
LEGACY_SCOPE = "desktop_only"
LEGACY_NOTE = (
    "Desktop listening only. Last.fm only receives scrobbles from Tidal on my desktop, "
    "not my phone, so this is a sample of my listening, not all of it."
)


class ProfileError(ValueError):
    """Bad profile ID, or a profile that does or doesn't exist when it should."""


def is_junction(path: Path) -> bool:
    """Whether a path is a Windows folder link (a junction). Path.is_junction is new in
    Python 3.12, and the app runs from source on 3.10, so this asks the file system."""
    check = getattr(os.path, "isjunction", None)
    if check is not None:
        return bool(check(path))
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


@dataclass(frozen=True)
class Profile:
    profile_id: str
    display_name: str
    path: Path


def validate_id(profile_id: str) -> str:
    if not isinstance(profile_id, str) or not _ID_PATTERN.fullmatch(profile_id):
        raise ProfileError(
            "Profile IDs use lowercase letters, numbers, '-' and '_', start with a letter "
            "or number, and are at most 40 characters."
        )
    return profile_id


def db_path(profile_id: str, root: Path | None = None) -> Path:
    root = root or profiles_dir()
    return root / f"{validate_id(profile_id)}.db"


def picture_path(profile_id: str, root: Path | None = None) -> Path:
    """Where a profile's own picture goes (2.4), beside its database. It may not exist."""
    root = root or profiles_dir()
    return root / f"{validate_id(profile_id)}.picture.png"


def exists(profile_id: str, root: Path | None = None) -> bool:
    root = root or profiles_dir()
    return db_path(profile_id, root).is_file()


def list_profiles(root: Path | None = None) -> list[Profile]:
    root = root or profiles_dir()
    if not root.is_dir():
        return []
    profiles = []
    for path in sorted(root.glob("*.db")):
        if not _ID_PATTERN.fullmatch(path.stem):
            continue  # not something this app created
        profiles.append(Profile(path.stem, display_name(path.stem, root), path))
    return profiles


def display_name(profile_id: str, root: Path | None = None) -> str:
    root = root or profiles_dir()
    try:
        with readonly(db_path(profile_id, root)) as conn:
            row = conn.execute(
                "SELECT setting_value FROM app_settings WHERE setting_key = 'display_name'"
            ).fetchone()
    except sqlite3.Error:
        return profile_id
    return (row[0] if row else "") or profile_id


def open_profile(profile_id: str, root: Path | None = None, **kwargs) -> sqlite3.Connection:
    """Open an existing profile's database."""
    root = root or profiles_dir()
    kwargs.setdefault("create", False)  # gone between the check and here: still an error
    if not exists(profile_id, root):
        raise ProfileError(f"No profile named {profile_id!r}.")
    try:
        return db.connect(db_path(profile_id, root), **kwargs)
    except FileNotFoundError:
        raise ProfileError(f"No profile named {profile_id!r}.") from None


def create(profile_id: str, name: str = "", root: Path | None = None) -> Profile:
    root = root or profiles_dir()
    path = db_path(profile_id, root)
    if path.exists():
        raise ProfileError(f"A profile named {profile_id!r} already exists.")
    root.mkdir(parents=True, exist_ok=True)
    conn = db.connect(path)
    try:
        if name:
            settings.set_value(conn, "display_name", name)
    finally:
        conn.close()
    return Profile(profile_id, name or profile_id, path)


def delete(profile_id: str, root: Path | None = None, store: Any = None) -> None:
    """Delete a profile's database and its stored API keys. Can't be undone.

    `store` is the SecretStore holding the keys. The app passes its own.
    """
    from taste.secrets_store import SecretStore  # local import: secrets_store imports this module

    root = root or profiles_dir()
    path = db_path(profile_id, root)
    if not path.exists():
        raise ProfileError(f"No profile named {profile_id!r}.")
    # The database first: if it can't go (open elsewhere on Windows), this raises before
    # the keys are touched, and the profile stays whole instead of losing its keys.
    path.unlink()
    for suffix in ("-journal", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    picture_path(profile_id, root).unlink(missing_ok=True)
    (store or SecretStore(root)).delete_all(profile_id)
    # The lock file a Hardcover token refresh takes (runner.hardcover_lock_path). Last,
    # and allowed to stay: on Windows it can't go while the CLI holds it, and by then the
    # database is gone, so failing here would leave the keys behind with no profile.
    with contextlib.suppress(OSError):
        Path(root, f"{profile_id}.hardcover.lock").unlink(missing_ok=True)


# Everything the app keeps in its data folder: profiles (and their fallback key files),
# retained recaps, the image cache, CLI reports, window state, and the Phase 1 database.
OWNED_ENTRIES = (
    "profiles",
    "recaps",
    "cache",
    "reports",
    # Not "backups": the weekly backups, in the default folder or a chosen one, go only
    # when the uninstaller is asked to delete them (auto_backup.delete_backups), and then
    # only the files the app made. This note names a chosen folder for the uninstaller.
    "backup_folder.txt",
    "ui_state.json",
    "taste.db",
    "taste.db-journal",
    "taste.db-wal",
    "taste.db-shm",
)


def delete_all_data(store: Any = None) -> Path | None:
    """For the uninstaller: every profile's saved API keys, then the app's data.

    Deletes only what the app keeps there (OWNED_ENTRIES), then the folder if that left
    it empty, so a TASTE_DATA_DIR pointed at a shared folder can't take other files with
    it. Returns the folder. Runs only where that folder is the app's own (the packaged
    app, or TASTE_DATA_DIR); from source it would be the project, so it refuses and
    returns None.
    """
    from taste.secrets_store import SecretStore  # local import: secrets_store imports this module

    folder = standalone_dir()
    if folder is None:
        return None
    store = store or SecretStore(profiles_dir())
    for profile in list_profiles():
        store.delete_all(profile.profile_id)
    for name in OWNED_ENTRIES:
        path = folder / name
        if is_junction(path):  # a Windows folder link: remove the link, never its target
            with contextlib.suppress(OSError):
                path.rmdir()
        elif path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):  # in use; the uninstaller says what's left
                path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        folder.rmdir()  # only when nothing else is in it
    return folder


def migrate_legacy(root: Path | None = None, legacy: Path | None = None) -> bool:
    """Move the Phase 1 data/taste.db into data/profiles/default.db, once.

    Returns True if a migration happened. Nothing is re-synced and nothing is lost.
    """
    root = root or profiles_dir()
    legacy = legacy or legacy_db()
    target = root / f"{DEFAULT_PROFILE}.db"
    if not legacy.is_file() or target.exists():
        return False
    root.mkdir(parents=True, exist_ok=True)
    # Copy through SQLite, not the file system: committed rows can still be in taste.db-wal,
    # and moving the main file alone loses them. The original stays until the copy is whole.
    staging = root / f"{DEFAULT_PROFILE}.db.migrating"
    staging.unlink(missing_ok=True)
    source = sqlite3.connect(legacy)
    try:
        copy = sqlite3.connect(staging)
        try:
            source.backup(copy)
        finally:
            copy.close()
    finally:
        source.close()
    conn = db.connect(staging)
    try:
        settings.set_value(conn, "lastfm_capture_scope", LEGACY_SCOPE)
        settings.set_value(conn, "lastfm_scope_note", LEGACY_NOTE)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{staging}{suffix}").unlink(missing_ok=True)
    staging.replace(target)
    for path in (legacy, *(Path(f"{legacy}{s}") for s in ("-journal", "-wal", "-shm"))):
        with contextlib.suppress(OSError):  # in use; the copy is already in place
            path.unlink(missing_ok=True)
    return True


class readonly:  # noqa: N801 (used like a function: `with readonly(path)`)
    """Open a database read-only for quick lookups, without running schema setup."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> sqlite3.Connection:
        # as_uri() gives file:///C:/... on Windows and file:///home/... elsewhere.
        self.conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        return self.conn

    def __exit__(self, *exc) -> None:
        self.conn.close()
