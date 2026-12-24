"""API key storage per profile.

Lookup order:
1. The OS credential store via `keyring` (Windows Credential Manager, macOS Keychain).
2. Where no credential store exists (some bare Linux setups), a per-profile file
   `data/profiles/<profile_id>.keys.json`. It's unencrypted, so the app warns about it.
3. Environment variables / .env, so cloud sessions and the Phase 1 setup keep working.

Values are never logged, never written to a profile's SQLite file, and never sent
back to the browser.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from taste.profiles import profiles_dir, validate_id

SERVICE = "taste-engine"
# Keys typed in on the Settings page.
KEY_NAMES = ("MAL_CLIENT_ID", "LASTFM_API_KEY", "TMDB_READ_TOKEN")
KEY_LABELS = {
    "MAL_CLIENT_ID": "MyAnimeList client ID",
    "LASTFM_API_KEY": "Last.fm API key",
    "TMDB_READ_TOKEN": "TMDB API read access token",
}
# Stored the same way, but never typed in: what connecting a TMDB or Hardcover account
# returns. Hardcover's refresh token changes every time it's used, so a refresh saves
# the new pair before anything else.
ACCOUNT_NAMES = (
    "TMDB_USER_TOKEN",
    "TMDB_ACCOUNT_ID",
    "HARDCOVER_ACCESS_TOKEN",
    "HARDCOVER_REFRESH_TOKEN",
    "HARDCOVER_TOKEN_EXPIRES",
)
STORED_NAMES = KEY_NAMES + ACCOUNT_NAMES

# Key file changes read the whole file, change one name, and write it back. Two at once
# (a token refresh on a sync thread, a save on the UI thread) would each write back
# the other's old value, so each change holds its profile's lock from the read to the
# write. The CLI next to the app is another process, so the lock is also taken on a lock
# file beside the key file (`_locked`). One lock per lock file: a single lock for every
# profile made a wait on one profile's file (up to LOCK_WAIT_SECONDS) stall all the others.
_LOCKS_GUARD = threading.Lock()  # only while looking up or adding an entry below
_LOCKS: dict[Path, _HeldLock] = {}
LOCK_WAIT_SECONDS = 30.0  # how long a change waits for another process to finish its own


class _HeldLock:
    """One lock file: the threads in this process take turns on `lock`, and whichever
    holds it keeps the OS lock on the file (`handle`) while `depth` is above zero."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.handle: Any = None
        self.depth = 0


class SecretStoreError(RuntimeError):
    """The credential store failed. The message never includes a key value."""


def _default_backend() -> Any | None:
    """The OS keyring, or None if there isn't a usable one."""
    try:
        import keyring
        from keyring.backends import fail, null
    except ImportError:
        return None
    backend = keyring.get_keyring()
    if isinstance(backend, (fail.Keyring, null.Keyring)):
        return None
    return backend


class SecretStore:
    def __init__(self, root: Path | None = None, backend: Any | None = ...) -> None:
        """`backend` is anything with keyring's get/set/delete_password methods.

        Leave it out to detect the OS keyring. Pass None to force the file fallback.
        """
        self.root = root or profiles_dir()
        self.backend = _default_backend() if backend is ... else backend

    @property
    def secure(self) -> bool:
        """True if keys go to an OS credential store, False if they'd go to a plain file."""
        return self.backend is not None

    # -- public API ---------------------------------------------------------

    def get(self, profile_id: str, name: str) -> str | None:
        value, _ = self.get_with_source(profile_id, name)
        return value

    def get_with_source(self, profile_id: str, name: str) -> tuple[str | None, str | None]:
        """Return (value, where it came from): 'keyring', 'file', 'env', or (None, None)."""
        self._check(profile_id, name)
        stored = self._get_stored(profile_id, name)
        if stored and self.secure and self._file(profile_id).is_file():
            # Saved before the credential store worked, and in it now: the plain copy
            # goes, once (the file is gone when its last name is).
            with contextlib.suppress(SecretStoreError, OSError):
                self._drop_from_file(profile_id, name)
        if stored:
            return stored, ("keyring" if self.secure else "file")
        env = os.environ.get(name, "").strip()
        if env:
            return env, "env"
        return None, None

    def has_stored(self, profile_id: str, name: str) -> bool:
        self._check(profile_id, name)
        return bool(self._get_stored(profile_id, name))

    def set(self, profile_id: str, name: str, value: str) -> None:
        self._check(profile_id, name)
        value = value.strip()
        if not value:
            raise SecretStoreError("The key is empty.")
        if self.secure:
            try:
                self.backend.set_password(SERVICE, _entry(profile_id, name), value)
            except Exception as exc:
                raise SecretStoreError(
                    f"Couldn't save to the credential store ({type(exc).__name__})."
                ) from None
            # A copy left in the plain key file from before the credential store worked
            # would sit on disk unread: once the store has it, the file's copy goes.
            # A damaged file must not undo a save that worked.
            with contextlib.suppress(SecretStoreError, OSError):
                self._drop_from_file(profile_id, name)
        else:
            with self._locked(profile_id):
                data = self._read_file(profile_id)
                data[name] = value
                self._write_file(profile_id, data)

    def delete(self, profile_id: str, name: str) -> None:
        self._check(profile_id, name)
        if self.secure:
            from keyring.errors import PasswordDeleteError

            try:
                self.backend.delete_password(SERVICE, _entry(profile_id, name))
            except PasswordDeleteError:
                pass  # nothing was stored, which is fine
            except Exception as exc:  # a locked store: saying "removed" would leave the key
                raise SecretStoreError(
                    f"Couldn't remove it from the credential store ({type(exc).__name__})."
                ) from None
        self._drop_from_file(profile_id, name)

    def delete_all(self, profile_id: str) -> None:
        validate_id(profile_id)
        for name in STORED_NAMES:
            # A damaged key file goes below anyway; it must not stop deleting a profile.
            with contextlib.suppress(SecretStoreError):
                self.delete(profile_id, name)
        with self._locked(profile_id):
            self._file(profile_id).unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # held by another process: it goes next time
            self._lock_file(profile_id).unlink(missing_ok=True)

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _check(profile_id: str, name: str) -> None:
        validate_id(profile_id)
        if name not in STORED_NAMES:
            raise SecretStoreError(f"Unknown key name: {name}")

    def _get_stored(self, profile_id: str, name: str) -> str | None:
        if self.secure:
            try:
                return self.backend.get_password(SERVICE, _entry(profile_id, name))
            except Exception as exc:
                raise SecretStoreError(
                    f"Couldn't read the credential store ({type(exc).__name__})."
                ) from None
        if not self._file(profile_id).is_file():
            return None
        with self._locked(profile_id):  # os.replace fails on Windows while a read has it open
            return self._read_file(profile_id).get(name)

    def _drop_from_file(self, profile_id: str, name: str) -> None:
        """Remove `name` from the plain key file, if the file has it."""
        if not self._file(profile_id).is_file():
            return
        with self._locked(profile_id):
            data = self._read_file(profile_id)
            if name in data:
                del data[name]
                self._write_file(profile_id, data)

    def _file(self, profile_id: str) -> Path:
        return self.root / f"{profile_id}.keys.json"

    def _lock_file(self, profile_id: str) -> Path:
        return self.root / f"{profile_id}.keys.lock"

    @contextlib.contextmanager
    def _locked(self, profile_id: str) -> Iterator[None]:
        """Hold the key file for one read, or one read-change-write, against other threads
        and other processes. Taken again by the same thread, it just counts."""
        path = self._lock_file(profile_id)
        with _LOCKS_GUARD:
            held = _LOCKS.setdefault(path, _HeldLock())
        with held.lock:
            if held.depth == 0:
                self.root.mkdir(parents=True, exist_ok=True)
                handle = open(path, "a+b")  # noqa: SIM115 (closed in the finally below)
                try:
                    _lock_handle(handle)
                except BaseException:
                    handle.close()
                    raise
                held.handle = handle
            held.depth += 1
            try:
                yield
            finally:
                held.depth -= 1
                if held.depth == 0:
                    handle, held.handle = held.handle, None
                    try:
                        _unlock_handle(handle)
                    finally:
                        handle.close()

    def _read_file(self, profile_id: str) -> dict[str, str]:
        path = self._file(profile_id)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise SecretStoreError(f"The key file for {profile_id!r} is unreadable.")
        return data

    def _write_file(self, profile_id: str, data: dict[str, str]) -> None:
        path = self._file(profile_id)
        if not data:
            path.unlink(missing_ok=True)
            return
        self.root.mkdir(parents=True, exist_ok=True)
        # A name of its own (owner-only, from mkstemp), so two writers never share one,
        # and removed if anything fails before it replaces the key file.
        fd, name = tempfile.mkstemp(prefix=f".{profile_id}.keys.", suffix=".tmp", dir=self.root)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _entry(profile_id: str, name: str) -> str:
    return f"{profile_id}:{name}"


def _lock_handle(handle: Any) -> None:
    """Take an exclusive lock on an open lock file, waiting up to LOCK_WAIT_SECONDS."""
    give_up = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() > give_up:
                raise SecretStoreError(
                    "The key file is busy in another window. Try again."
                ) from None
            time.sleep(0.05)


def _unlock_handle(handle: Any) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
