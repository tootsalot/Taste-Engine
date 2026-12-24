"""Weekly automatic backups: one archive per profile in `<backup folder>/<profile id>/`
(the backup folder is `<data dir>/backups` unless the person chose another).

The archive itself is made by `taste.backup.create` (history, recaps and the profile
picture, never keys). This module only decides when one is due, names it, and keeps the
newest few. Qt-free, so it is tested on its own.
"""

from __future__ import annotations

import contextlib
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from taste import backup, profiles, settings
from taste.config import data_dir

# What every profile did before these were settings: weekly, and the newest four kept. The
# profile's `backup_every` and `backup_keep` settings say otherwise (see `schedule`).
BACKUP_EVERY = timedelta(days=7)
KEEP = 4
PREFIX = "backup-"
SUFFIX = ".tasteprofile"  # the same extension a hand-made backup uses, so Restore opens it
STAMP = "%Y%m%d-%H%M%S"
# A stamp this far ahead of the clock means the clock was wrong when it was made, so it
# can't count as a recent backup (or backups would stop until that day came).
CLOCK_SLACK = timedelta(days=1)

# Where the weekly backups go is one choice for every profile, kept in ui_state.json (an
# empty or missing folder means the default, `<data dir>/backups`). The choice is recorded
# separately from the folder, so keeping the default is an answer too and nobody is asked
# again. A custom folder is also written to a one-line text file in the data folder, which
# the uninstaller reads (Inno Setup can't read JSON) to say where the backups it leaves
# alone are. The file goes with the rest of the app's data (profiles.OWNED_ENTRIES).
FOLDER_KEY = "backup_folder"
CHOSEN_KEY = "backup_folder_chosen"
POINTER_FILE = "backup_folder.txt"
DEFAULT_NAME = "backups"
PROBE_NAME = ".taste-engine-write-test"
PARTIAL_PREFIX = ".taste-backup-"  # taste.backup.create's file while it is being written
PARTIAL_MAX_AGE_SECONDS = 24 * 3600


class FolderError(Exception):
    """A backup folder that can't be used; the message is a plain sentence for the person."""


def _ui_state():
    # Imported when used: taste.desktop pulls in Qt, which the CLI and tests of this module
    # have no need of. The file itself is plain JSON.
    from taste.desktop import ui_state

    return ui_state


def default_root() -> Path:
    return data_dir() / DEFAULT_NAME


def chosen_root() -> Path | None:
    """The folder the person picked, or None while the default is in use."""
    value = _ui_state().load().get(FOLDER_KEY, "")
    return Path(value) if isinstance(value, str) and value.strip() else None


def is_custom() -> bool:
    return chosen_root() is not None


def choice_made() -> bool:
    """Whether the person has answered "where should backups go" (the default counts)."""
    return _ui_state().load().get(CHOSEN_KEY) is True


def root_folder() -> Path:
    """Where every profile's backups live. A worker is handed this, read on the UI thread,
    so a data folder that changes under it (a test ending) can't send it elsewhere."""
    return chosen_root() or default_root()


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def _inside(child: Path, parent: Path) -> bool:
    child_text = os.path.normcase(str(child.resolve()))
    parent_text = os.path.normcase(str(parent.resolve()))
    return child_text == parent_text or child_text.startswith(parent_text.rstrip("\\/") + os.sep)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or profiles.is_junction(path)


def _reason(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def check_folder(path: str | Path) -> Path:
    """The folder as a backup folder, or a FolderError saying why not. It must be an
    absolute path outside the app's own data folder (which is deleted with the app's data,
    and holds the profiles and the picture cache), and a folder that exists or can be made
    and can be written to. The default folder is allowed."""
    text = str(path).strip()
    folder = Path(text)
    if not text or not folder.is_absolute():
        raise FolderError("Choose a folder by its full path, like C:\\Backups.")
    default = default_root()
    if not _same(folder, default) and _inside(folder, data_dir()):
        raise FolderError(
            "Choose a folder outside the app's data folder, which holds the profiles and "
            "goes when the app's data is deleted."
        )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / PROBE_NAME
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise FolderError(f"{folder} can't be written to ({_reason(exc)}).") from exc
    return folder


def require_root(root: Path, custom: bool) -> None:
    """Before a backup: a folder the person chose has to be there already (an unplugged
    drive, a deleted folder). Backups never fall back to another folder, so this says so
    and names it. The default folder is made when missing."""
    if custom and not root.is_dir():
        # Lowercase and unfinished: the toast puts it inside "Couldn't back up me (...)".
        raise FolderError(
            f"the backup folder {root} isn't there, so reconnect it or choose another "
            "in Settings > Backups"
        )


def _write_pointer(folder: Path | None) -> None:
    pointer = data_dir() / POINTER_FILE
    try:
        if folder is None:
            pointer.unlink(missing_ok=True)
        else:
            pointer.parent.mkdir(parents=True, exist_ok=True)
            # With a BOM, so Inno Setup reads a path with accents as UTF-8.
            pointer.write_text(str(folder) + "\n", encoding="utf-8-sig")
    except OSError:
        pass  # the uninstaller then has no folder to mention; the choice itself is saved


def set_folder(path: str | Path | None) -> Path:
    """Record where backups go (None, or the default folder itself, keeps the default) and
    that the person has chosen. Returns the folder now in use. Existing backups stay where
    they were; nothing is moved."""
    keep = path is None or not str(path).strip()
    return record_folder(default_root() if keep else check_folder(path))


def record_folder(folder: Path) -> Path:
    """The second half of set_folder, for a folder already checked (check_folder, which makes
    the folder and writes a probe file and so may be slow on a network drive, then runs off
    the UI thread; this only saves two small files)."""
    custom = not _same(folder, default_root())
    _ui_state().save(**{FOLDER_KEY: str(folder) if custom else "", CHOSEN_KEY: True})
    _write_pointer(folder if custom else None)
    return folder if custom else default_root()


def keep_default() -> None:
    """The person was asked and kept the default folder (or closed the question)."""
    set_folder(None)


def delete_backups(folder: str | Path) -> int:
    """For the uninstaller's "Also delete my backups": remove only what this app made in a
    backup folder (the default one or a chosen one) and tidy up after it. That is, in each
    profile's subfolder, the backup files named as `run` names them (and a half-written one
    `backup.create` left), then each subfolder if it is empty, then the folder itself only
    if it is empty. Anything else in the folder stays, so a folder the person chose and
    keeps other things in loses nothing but our files. Links are never followed. Returns how
    many files were deleted."""
    root = Path(folder)
    if not root.is_absolute():
        raise FolderError("The backup folder has to be a full path.")
    if _is_link(root):
        return 0  # checked first: listing a link lists what it points at, which isn't ours
    removed = 0
    try:
        # A Windows junction (a folder link) is not a symbolic link to Python, so both are
        # checked: nothing behind a link is ours to delete.
        subfolders = [p for p in root.iterdir() if p.is_dir() and not _is_link(p)]
    except OSError:
        return 0  # not there: nothing to delete
    for sub in subfolders:
        try:
            deleted = 0
            for path in sub.iterdir():
                ours = _stamp_of(path) is not None or path.name.startswith(PARTIAL_PREFIX)
                if ours and path.is_file() and not _is_link(path):
                    path.unlink()
                    removed += 1
                    deleted += 1
            if deleted:
                sub.rmdir()  # only when nothing else is in it, and only a folder we emptied
        except OSError:
            continue  # in use or not empty: left as it is
    chosen = chosen_root()
    was_chosen = chosen is not None and _same(root, chosen)
    try:
        root.rmdir()  # something else in it (a folder the person keeps things in) stays
    except OSError:
        return removed
    if was_chosen:
        # The folder the settings name is gone. Left alone, every backup after a
        # reinstall would fail with "the backup folder isn't there": forget the choice,
        # so the app asks again (and the uninstaller's note goes too).
        _ui_state().save(**{FOLDER_KEY: "", CHOSEN_KEY: False})
        _write_pointer(None)
    return removed


def has_backups(root: Path) -> bool:
    """Whether a folder holds any of this app's backups, one level down in a folder per
    profile (what a folder that was left behind looks like)."""
    try:
        for child in root.iterdir():
            if child.is_dir() and any(_stamp_of(p) for p in child.iterdir() if p.is_file()):
                return True
    except OSError:
        return False
    return False


def folder(profile_id: str, root: Path | None = None) -> Path:
    return (root or root_folder()) / profiles.validate_id(profile_id)


def _stamp_of(path: Path) -> datetime | None:
    name = path.name
    if not (name.startswith(PREFIX) and name.endswith(SUFFIX)):
        return None
    try:
        return datetime.strptime(name[len(PREFIX) : -len(SUFFIX)], STAMP).replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None  # not one of mine: left alone


def backups(profile_id: str, root: Path | None = None) -> list[tuple[datetime, Path]]:
    """This profile's automatic backups, newest first."""
    where = folder(profile_id, root)
    if not where.is_dir():
        return []
    found = [(stamp, p) for p in where.iterdir() if p.is_file() and (stamp := _stamp_of(p))]
    return sorted(found, key=lambda item: item[0], reverse=True)


def folder_size(profile_id: str, root: Path | None = None) -> int:
    """Bytes the profile's automatic backups take (only my own files, a few of them)."""
    total = 0
    for _, path in backups(profile_id, root):
        try:
            total += path.stat().st_size
        except OSError:  # removed by a rotation while counted
            continue
    return total


def schedule(conn) -> tuple[timedelta, int]:
    """How often a backup is due and how many are kept, from the profile's settings."""
    days = settings.BACKUP_EVERY_DAYS[settings.get(conn, "backup_every")]
    return timedelta(days=days), int(settings.get(conn, "backup_keep"))


def _is_future(stamp: datetime, now: datetime) -> bool:
    return stamp > now + CLOCK_SLACK


def last_backup(profile_id: str, now: datetime | None = None) -> datetime | None:
    """The newest backup stamp. With `now`, stamps from the future (a clock that was wrong)
    are skipped, so they never pass for the latest backup."""
    for stamp, _ in backups(profile_id):
        if now is None or not _is_future(stamp, now):
            return stamp
    return None


def is_due(profile_id: str, now: datetime, every: timedelta = BACKUP_EVERY) -> bool:
    """No real backup yet, or the newest is `every` old or more (a week unless the profile
    says otherwise). A future-stamped one doesn't count, or backups would stop until that
    day came."""
    last = last_backup(profile_id, now)
    return last is None or now - last >= every


def run(
    profile_id: str,
    now: datetime,
    *,
    root: Path | None = None,
    database: Path | None = None,
    recap_root: Path | None = None,
    picture: Path | None = None,
    keep: int = KEEP,
) -> Path:
    """Make a backup stamped `now`, then keep only the newest `keep`. Nothing is deleted
    unless the new one was written, so a failure never costs an earlier backup."""
    target = (
        folder(profile_id, root) / f"{PREFIX}{now.astimezone(timezone.utc).strftime(STAMP)}{SUFFIX}"
    )
    backup.create(profile_id, target, database=database, recap_root=recap_root, picture=picture)
    # Newest first, but a stamp from the future (a clock that was wrong) ranks as the
    # oldest, so rotation can never delete the backup just written to keep it.
    found = backups(profile_id, root)
    real = [item for item in found if not _is_future(item[0], now)]
    wrong = sorted((item for item in found if _is_future(item[0], now)), key=lambda i: i[0])
    for _, old in (real + wrong)[max(keep, 1) :]:  # never the one just written
        with contextlib.suppress(OSError):  # held open (a sync tool, say): it goes next time
            old.unlink(missing_ok=True)
    _remove_abandoned_partials(target.parent)
    return target


def _remove_abandoned_partials(where: Path) -> None:
    """A backup cut short (the app killed, the power off) leaves its half-written file
    behind, as big as the backup. One older than a day can't belong to a backup still
    being written, so it goes."""
    cutoff = time.time() - PARTIAL_MAX_AGE_SECONDS
    try:
        for path in where.iterdir():
            partial = path.name.startswith(PARTIAL_PREFIX) and path.is_file()
            if partial and not _is_link(path) and path.stat().st_mtime < cutoff:
                path.unlink()
    except OSError:
        pass  # in use, or gone already: next time
