"""State shared by every page: the key store, images, test hooks, and database access."""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from taste import db, images, profiles
from taste.secrets_store import SecretStore


@dataclass
class AppContext:
    store: SecretStore = field(default_factory=SecretStore)
    client_factory: Any = None  # tests pass fake HTTP clients
    sync_kwargs: dict[str, Any] = field(default_factory=dict)
    recs_kwargs: dict[str, Any] = field(default_factory=dict)  # tests pin "now"
    image_session: Any = None  # tests pass a fake download session
    clock: Any = None  # tests pin "now" for the Dashboard
    _prepared: set[str] = field(default_factory=set)
    _art: Any = None
    _writes: Any = None
    threads: list[Any] = field(default_factory=list)  # short jobs to wait for at shutdown
    closing: bool = False  # set by shutdown: a late timer starts nothing after it
    # What a page refresh does when the profile's file is gone (see profile_guard). The
    # main window sets it; without it the ProfileError goes on up.
    on_profile_gone: Callable[[str | None], None] | None = None
    # More like this from a details sheet: (medium, key, title). The main window sets it to
    # show the results in For You; without it the sheets don't offer it.
    on_more_like: Callable[[str, str, str], None] | None = None

    def now(self) -> datetime:
        return self.clock() if self.clock is not None else datetime.now(timezone.utc)

    @property
    def art(self):
        """The shared poster and cover loader, created on first use (it needs a QApplication)."""
        if self._art is None:
            from taste.desktop import ui_state
            from taste.desktop.art import ArtLoader  # local import: keeps this module Qt-free

            # One picture cache for every profile, sized by the window preference.
            megabytes = ui_state.load().get("image_cache_mb")
            if megabytes not in ui_state.CACHE_SIZES_MB:  # a hand-edited or damaged file
                megabytes = images.MAX_CACHE_BYTES >> 20
            self._art = ArtLoader(
                images.ImageCache(session=self.image_session, max_bytes=int(megabytes) << 20)
            )
        return self._art

    @property
    def writes(self):
        """The serial queue for writes from clicks, created on first use (it needs Qt)."""
        if self._writes is None:
            from taste.desktop.writes import WriteQueue  # local import: keeps this module Qt-free

            self._writes = WriteQueue(self)
        return self._writes

    def connect(self, profile_id: str) -> sqlite3.Connection:
        """Open a profile's database on the calling thread. Close it when done.

        Raises ProfileError when the file is gone (deleted by the CLI, say): connecting
        would quietly create an empty database in its place."""
        path = profiles.db_path(profile_id)
        try:
            # Never creates the file, so a profile deleted a moment ago stays deleted.
            conn = db.connect(path, setup=str(path) not in self._prepared, create=False)
        except FileNotFoundError:
            raise profiles.ProfileError(f"The profile {profile_id!r} was deleted.") from None
        self._prepared.add(str(path))
        return conn

    def track(self, thread: Any) -> Any:
        """Remember a background job (drawing recap cards) so shutdown can wait for it."""
        self.threads = [t for t in self.threads if t.isRunning()]
        self.threads.append(thread)
        return thread

    def may_start_job(self, profile_id: str) -> bool:
        """Whether a background job may start for this profile now: not while closing, and
        not once its file is gone (connecting would create an empty database)."""
        return not self.closing and profiles.exists(profile_id)

    def shutdown(self) -> None:
        """Stop image downloads and let short jobs finish when the window closes."""
        self.closing = True
        for thread in self.threads:
            if thread.isRunning():
                thread.wait(15000)
        self.threads = []
        if self._art is not None:
            self._art.shutdown()

    def forget(self, profile_id: str) -> None:
        self._prepared.discard(str(profiles.db_path(profile_id)))


def profile_guard(method: Callable) -> Callable:
    """For a page method that reads the profile (a refresh, a span change): when the
    file is gone (deleted by the CLI, say), ctx.connect raises ProfileError, and a Qt
    slot raising it reached nobody. This hands it to ctx.on_profile_gone instead. The
    page needs `ctx` and `profile_id`."""

    @functools.wraps(method)
    def guarded(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except profiles.ProfileError:
            if self.ctx.on_profile_gone is None:
                raise
            self.ctx.on_profile_gone(self.profile_id)
            return None

    return guarded
