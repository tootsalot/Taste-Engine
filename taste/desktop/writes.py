"""Clicks that write (Not interested, Undo on Hidden picks, Save settings, a username)
go through one serial queue off the UI thread.

A sync or a recompute can hold the database's write lock for a while, and a write on
the UI thread waited for it (up to db.connect's 10 second busy timeout) with the window
frozen. Here one worker thread runs the writes, oldest first, each on its own
connection, and the page's follow-up (reload, recompute, message) runs on the UI thread
once the write has committed. A write that fails says so through `failed` (the main
window shows it as a toast) and hands the error to its follow-up, so the page can put
things back.
"""

from __future__ import annotations

import sqlite3
import threading
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal
from shiboken6 import isValid

from taste import db, profiles

DELETED = "The profile was deleted."
BUSY = "The database stayed busy (a sync or refresh was writing). Try again in a moment."


@dataclass
class WriteJob:
    profile_id: str
    path: Path  # resolved on the UI thread when the click happened
    write: Callable[[sqlite3.Connection], Any]
    done: Callable[[Any, str], None] | None  # (result, error text or "")
    owner: QObject | None  # the follow-up is skipped once this is deleted
    failure: str  # the first sentence of the message when it fails ("Couldn't hide X.")


class WriteWorker(QThread):
    """Runs queued writes in order until the queue is empty, then ends. Shutting down
    and deleting a profile wait for it (it has no cancel: a click's write always runs)."""

    serial_writes = True  # SettingsPage.delete_profile waits for this thread too
    job_done = Signal(object, object, str)  # job, result, error text

    def __init__(self, queue: WriteQueue) -> None:
        super().__init__()
        self.queue = queue

    def run(self) -> None:
        while True:
            job = self.queue._next(self)
            if job is None:
                return
            result, error = None, ""
            try:
                result = self._apply(job)
            except profiles.ProfileError:
                error = DELETED
            except sqlite3.OperationalError as exc:
                busy = "locked" in str(exc) or "busy" in str(exc)
                error = BUSY if busy else f"It stopped on a database error ({type(exc).__name__})."
            except Exception as exc:
                error = f"It stopped on an unexpected error ({type(exc).__name__})."
                traceback.print_exc()
            self.job_done.emit(job, result, error)

    def _apply(self, job: WriteJob) -> Any:
        if not job.path.is_file():  # deleted meanwhile: connecting would make an empty one
            raise profiles.ProfileError(DELETED)
        conn = db.connect(job.path, setup=False, busy_timeout_ms=self.queue.busy_timeout_ms)
        try:
            return job.write(conn)
        finally:
            conn.close()


class WriteQueue(QObject):
    """One per AppContext (`ctx.writes`). Writes apply in the order they were asked for."""

    failed = Signal(str)  # a plain message for the window's toast

    def __init__(self, ctx: Any) -> None:
        super().__init__()
        self.ctx = ctx
        self.busy_timeout_ms = 10_000  # tests shorten it
        self.pending = 0  # asked for and not yet followed up, for tests and closing
        self._jobs: deque[WriteJob] = deque()
        self._lock = threading.Lock()
        self._worker: WriteWorker | None = None

    def submit(
        self,
        profile_id: str,
        write: Callable[[sqlite3.Connection], Any],
        done: Callable[[Any, str], None] | None = None,
        owner: QObject | None = None,
        failure: str = "Couldn't save that.",
    ) -> bool:
        """Queue a write for a profile. `done(result, error)` runs on the UI thread after
        it committed (error "") or failed. Returns False when it was refused at once
        (closing, or the profile is gone); `done` then already ran with the error."""
        if not self.ctx.may_start_job(profile_id):
            error = "The app is closing." if self.ctx.closing else DELETED
            self.failed.emit(f"{failure} {error}")
            if done is not None:
                done(None, error)
            return False
        job = WriteJob(profile_id, profiles.db_path(profile_id), write, done, owner, failure)
        self.pending += 1
        with self._lock:
            self._jobs.append(job)
            if self._worker is not None:
                return True  # the running worker takes it next
            worker = WriteWorker(self)
            self._worker = worker
        worker.job_done.connect(self._job_done)  # a bound method, on the UI thread
        worker.start()
        self.ctx.track(worker)
        return True

    def idle(self) -> bool:
        """Nothing queued, running, or waiting for its follow-up."""
        return self.pending == 0

    def _next(self, worker: WriteWorker) -> WriteJob | None:
        """The worker's next job; with none left, the worker is done (under the lock, so
        a write queued at that moment starts a new worker instead of being missed)."""
        with self._lock:
            if self._jobs:
                return self._jobs.popleft()
            if self._worker is worker:
                self._worker = None
            return None

    def _job_done(self, job: WriteJob, result: Any, error: str) -> None:
        try:
            if error:
                self.failed.emit(f"{job.failure} {error}")
            # A write that finished while the window was closing has nothing left to update,
            # and its follow-up must not start new work (a recompute) after shutdown.
            if (
                job.done is not None
                and not self.ctx.closing
                and (job.owner is None or isValid(job.owner))
            ):
                job.done(result, error)
        finally:
            self.pending -= 1
