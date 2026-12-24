"""A report view's span change (All time, a year) read on a worker thread.

Music has done this since 2026-11-26; Anime, Books, and Films and TV read the span's numbers
on the UI thread, which held the window for the length of the queries and then built the
whole page in the same breath: an empty frame, then a half-built page. Now the page keeps
showing the span it has while the numbers are read, and fades the new ones in once they are
here. A click on the span that is already showing does nothing (the switch sends no signal).

A view mixes this in, sets `loader` (a function of a connection and the span), and has
`profile_id`, `ctx`, `stats` (the numbers on screen), `show_stats(stats)` and `span_bar`.
"""

from __future__ import annotations

import sqlite3
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from taste import db, profiles
from taste.desktop import motion
from taste.desktop.workers import CallWorker


@dataclass
class SpanRead:
    """One span's numbers, and what they were read for."""

    generation: int
    profile_id: str
    stats: Any | None  # None: the profile was deleted, or reading failed


def read_span(
    path: Path, generation: int, profile_id: str, load: Callable[[sqlite3.Connection], Any]
) -> SpanRead:
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        return SpanRead(generation, profile_id, None)
    try:
        conn = db.connect(path, setup=False)
        try:
            return SpanRead(generation, profile_id, load(conn))
        finally:
            conn.close()
    except Exception:  # locked, damaged, or a bug: the page keeps what it shows
        traceback.print_exc()
        return SpanRead(generation, profile_id, None)


class SpanLoading:
    """Mixin: `set_span` reads on a worker thread, `_span_read` shows the result."""

    generation = 0
    span_worker: CallWorker | None = None

    def loader(self, conn: sqlite3.Connection, span: str) -> Any:
        raise NotImplementedError

    def set_span(self, span: str) -> CallWorker | None:
        if not self.profile_id:
            return None
        self.generation += 1  # an older read still on its way is dropped
        self.span = span
        if not self.ctx.may_start_job(self.profile_id):
            # Closing, or the profile is gone: nothing is read, and the switch goes back to
            # the numbers on screen.
            self._show_span_on_screen()
            return None
        path = profiles.db_path(self.profile_id)  # resolved here, on the UI thread
        worker = CallWorker(
            partial(
                read_span, path, self.generation, self.profile_id, partial(self.loader, span=span)
            )
        )
        worker.done.connect(self._span_read)  # a bound method: Qt drops it with the window
        worker.profile_id = self.profile_id  # deleting the profile waits for it
        self.span_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _show_span_on_screen(self) -> None:
        """Put the switch (and self.span) back on the numbers showing, so it never names a
        year over another span's numbers."""
        if self.stats is not None:
            self.span = self.stats.span
            self.span_bar.show_span(self.stats.span)

    def _span_read(self, result: SpanRead | None, error: str) -> None:
        if error or result is None:
            self._show_span_on_screen()
            return
        if result.generation != self.generation or result.profile_id != self.profile_id:
            return  # a later click, a refresh, or another profile: that draws instead
        if result.stats is None:  # the profile is gone, or reading failed
            self._show_span_on_screen()
            if not profiles.exists(result.profile_id) and self.ctx.on_profile_gone is not None:
                self.ctx.on_profile_gone(result.profile_id)
            return
        if self.isVisible():
            motion.crossfade(self, partial(self.show_stats, result.stats))
        else:
            self.show_stats(result.stats)
