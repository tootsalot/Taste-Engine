"""Portable profile archives, without credentials. Restore treats every member as untrusted."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from taste import __version__, db, profiles
from taste.config import data_dir

FORMAT = 1
MAX_UNPACKED_BYTES = 1 << 30
MAX_MEMBERS = 10_000
MAX_MANIFEST_BYTES = 64 << 10
# How SQLite itself starts the text of each kind of schema row. Anything else (a virtual
# table, or text put there by hand with writable_schema) isn't a schema this app made.
SCHEMA_PREFIXES = {
    "table": ("CREATE TABLE ",),
    "index": ("CREATE INDEX ", "CREATE UNIQUE INDEX "),
    "view": ("CREATE VIEW ",),
}


class BackupError(ValueError):
    """An unsupported, damaged, or unsafe profile archive."""


def create(
    profile_id: str,
    target: str | Path,
    *,
    database: Path | None = None,
    recap_root: Path | None = None,
    picture: Path | None = None,
) -> Path:
    """Copy a live database consistently, then package only its recaps and picture."""
    path = database or profiles.db_path(profile_id)
    if not path.is_file():
        raise profiles.ProfileError("The profile no longer exists.")
    target = Path(target)
    recaps = recap_root or data_dir() / "recaps" / profile_id
    picture = picture or profiles.picture_path(profile_id)
    # Never replace profile content through a mistaken file-picker path.
    protected = profiles.profiles_dir().resolve(), recaps.resolve()
    if any(target.resolve().is_relative_to(p) for p in protected):
        raise BackupError("Choose a backup outside the profile and recap folders.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="taste-backup-") as temporary:
        snapshot = Path(temporary) / "profile.db"
        source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        dest = sqlite3.connect(snapshot)
        try:
            source.backup(dest)
            row = dest.execute(
                "SELECT setting_value FROM app_settings WHERE setting_key = ?", ("display_name",)
            ).fetchone()
        finally:
            dest.close()
            source.close()
        manifest = {
            "format": FORMAT,
            "app_version": __version__,
            "profile_id": profile_id,
            "display_name": (row[0] if row else "") or profile_id,
            "created_at": db.utc_now(),
        }
        handle, temporary_name = tempfile.mkstemp(prefix=".taste-backup-", dir=target.parent)
        os.close(handle)
        pending = Path(temporary_name)
        try:
            with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
                archive.write(snapshot, "profile.db")
                if picture.is_file() and not _is_link(picture):
                    archive.write(picture, "picture.png")
                if recaps.is_dir() and not _is_link(recaps):
                    for item in _recap_files(recaps):
                        archive.write(item, "recaps/" + item.relative_to(recaps).as_posix())
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    return target


def _is_link(path: Path) -> bool:
    return path.is_symlink() or profiles.is_junction(path)


def _recap_files(folder: Path) -> list[Path]:
    """Every file under the recap folder, sorted. A symbolic link stops the backup, as
    before; a junction (a Windows folder link, which rglob would walk into) is left out
    with everything behind it, so nothing from outside the folder is packed."""
    found: list[Path] = []
    for item in sorted(folder.iterdir()):
        if item.is_symlink():
            raise BackupError("Recap links cannot be backed up.")
        if profiles.is_junction(item):
            continue
        if item.is_dir():
            found += _recap_files(item)
        elif item.is_file():
            found.append(item)
    return sorted(found)


def _members(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    members = {}
    total = 0
    for member in archive.infolist():
        name = member.filename
        parts = PurePosixPath(name).parts
        mode = member.external_attr >> 16
        if (
            not name
            or "\\" in name
            or ":" in name
            or name.startswith("/")
            or any(p in ("", ".", "..") for p in name.rstrip("/").split("/"))
            or any(ord(c) < 32 for c in name)
            or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))
        ):
            raise BackupError(
                "Archive members must be regular files with safe relative names, never links."
            )
        expected = name in ("manifest.json", "profile.db", "picture.png") or (
            parts and parts[0] == "recaps" and (len(parts) > 1 or member.is_dir())
        )
        if not expected or name in members:
            raise BackupError("The archive has an unexpected or duplicate member.")
        if member.flag_bits & 1:
            raise BackupError("Encrypted archives are not supported.")
        # The two kinds backups are written with. The others unpack a whole block at once,
        # past the size limits below.
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise BackupError("The archive uses an unsupported kind of compression.")
        total += member.file_size
        members[name] = member
        if total > MAX_UNPACKED_BYTES or len(members) > MAX_MEMBERS:
            raise BackupError("The archive's unpacked size is too large.")
    if not {"manifest.json", "profile.db"} <= members.keys():
        raise BackupError("The archive needs a manifest and a database.")
    if members["manifest.json"].file_size > MAX_MANIFEST_BYTES:
        raise BackupError("The manifest is too large.")
    return members


def _version(text: object) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in str(text).split("."))
    except (ValueError, TypeError):  # also digits past int()'s limit
        return None


def _manifest(archive: zipfile.ZipFile) -> dict:
    try:
        manifest = json.loads(archive.read("manifest.json"))
    except (ValueError, RecursionError):  # deeply nested JSON exhausts the parser's stack
        raise BackupError("This file isn't a profile backup, or it's damaged.") from None
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("format")) is not int
        or manifest["format"] != FORMAT
    ):
        raise BackupError("This backup format is not supported.")
    made_by, running = _version(manifest.get("app_version")), _version(__version__)
    # Only two versions that both read as numbers can be compared (a dev build's can't).
    if made_by and running and made_by > running:
        raise BackupError(
            "This backup is from a newer version of Taste Engine. Update the app, then restore it."
        )
    return manifest


def read_manifest(path: str | Path) -> dict:
    """An archive's checked manifest, to offer its profile id before restoring."""
    try:
        with zipfile.ZipFile(path) as archive:
            _members(archive)
            return _manifest(archive)
    except BackupError:
        raise
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        raise BackupError("This file isn't a profile backup, or it's damaged.") from None


def id_in_use(profile_id: str, root: Path | None = None, recap_root: Path | None = None) -> bool:
    """A profile, its picture, or a retained recap folder already has this id."""
    root = root or profiles.profiles_dir()
    recap_root = recap_root or data_dir() / "recaps"
    paths = (
        profiles.db_path(profile_id, root),
        profiles.picture_path(profile_id, root),
        recap_root / profile_id,
    )
    return any(p.exists() or p.is_symlink() for p in paths)


def _check_database(path: Path) -> None:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        with contextlib.suppress(AttributeError, sqlite3.Error):  # no setconfig before 3.12
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        conn.execute("PRAGMA trusted_schema = OFF")
        if not _schema_is_plain(conn) or (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'"
            ).fetchone()
            is None
        ):
            raise BackupError("The backup database has an unsupported schema.")
        # Last: it reads the whole file, and runs what the schema says while it does.
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise BackupError("The backup database is damaged.")
    finally:
        conn.close()


def _schema_is_plain(conn: sqlite3.Connection) -> bool:
    """Only tables, indexes, and views, each written the way SQLite writes them. No
    triggers, no virtual tables (or their shadow tables), and no text edited by hand,
    however it's spelled: SQLite's own table list says what each table really is."""
    with contextlib.suppress(sqlite3.Error):  # pragma_table_list arrived in SQLite 3.37
        kinds = conn.execute("SELECT type FROM pragma_table_list WHERE schema = 'main'").fetchall()
        if any(kind not in ("table", "view") for (kind,) in kinds):
            return False
    for kind, sql in conn.execute("SELECT type, sql FROM sqlite_master"):
        if kind not in SCHEMA_PREFIXES:
            return False
        if sql is None:
            if kind != "index":  # only an automatic index has no text
                return False
            continue
        if not isinstance(sql, str) or not sql.startswith(SCHEMA_PREFIXES[kind]):
            return False
    return True


def restore(
    path: str | Path,
    profile_id: str | None = None,
    *,
    root: Path | None = None,
    recap_root: Path | None = None,
) -> profiles.Profile:
    """Validate and stage an archive, upgrade its database, then install a new profile."""
    root = root or profiles.profiles_dir()
    recap_root = recap_root or data_dir() / "recaps"
    root.mkdir(parents=True, exist_ok=True)
    installed = []
    completed = False
    try:
        with zipfile.ZipFile(path) as archive:
            members = _members(archive)
            manifest = _manifest(archive)
            pid = profiles.validate_id(
                profile_id if profile_id is not None else manifest.get("profile_id")
            )
            database = profiles.db_path(pid, root)
            picture = profiles.picture_path(pid, root)
            recaps = recap_root / pid
            if id_in_use(pid, root, recap_root):
                raise profiles.ProfileError(
                    "That profile id already exists or has retained files. Choose a new id."
                )
            with tempfile.TemporaryDirectory(prefix=".taste-restore-", dir=root) as temporary:
                stage = Path(temporary)
                actual = 0
                for name, member in members.items():
                    if member.is_dir():
                        continue
                    dest = stage / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, dest.open("xb") as out:
                        while chunk := source.read(1 << 20):
                            actual += len(chunk)
                            if actual > MAX_UNPACKED_BYTES:
                                raise BackupError("The archive's unpacked size is too large.")
                            out.write(chunk)
                _check_database(stage / "profile.db")
                # Forget the archive's setup stamp, so the restored copy always gets the
                # full setup: its stamp could match this build while its views don't.
                with contextlib.closing(db.connect(stage / "profile.db", setup=False)) as conn:
                    conn.execute("PRAGMA user_version = 0")
                with contextlib.closing(db.connect(stage / "profile.db")) as conn:
                    # Everything into the main file: only that file is installed.
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                # Each destination is created exclusively. Retained recaps always survive.
                if (stage / "recaps").exists():
                    recap_root.mkdir(parents=True, exist_ok=True)
                    recaps.mkdir()
                    installed.append(recaps)
                    shutil.copytree(stage / "recaps", recaps, dirs_exist_ok=True)
                if (stage / "picture.png").exists():
                    with picture.open("xb") as out:
                        installed.append(picture)
                        out.write((stage / "picture.png").read_bytes())
                # A hard link installs the completed database atomically without overwriting.
                try:
                    os.link(stage / "profile.db", database)
                    installed.append(database)
                except FileExistsError:
                    raise
                except OSError:
                    # No hard links here (a FAT drive, some network folders): copy into a
                    # file created exclusively, so nothing is overwritten either way.
                    with database.open("xb") as out, (stage / "profile.db").open("rb") as source:
                        installed.append(database)
                        shutil.copyfileobj(source, out, 1 << 20)
            result = profiles.Profile(pid, profiles.display_name(pid, root), database)
            completed = True
            return result
    except profiles.ProfileError:
        raise
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        sqlite3.Error,
        zipfile.BadZipFile,
        RuntimeError,
    ) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError(
            "The backup could not be restored. It may be damaged or use an unsupported format."
        ) from None
    finally:
        # Only roll back paths created by this attempt, never another profile's files.
        if not completed:
            for item in reversed(installed):
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink(missing_ok=True)
