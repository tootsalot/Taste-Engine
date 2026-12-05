"""Build a made-up database once per test run and copy it into later tests.

A full fake sync with enrichment and recommendations takes about ten seconds and gives
the same database every time (the fake services are seeded and the clock is pinned), so
the first test that asks builds it and every later one gets a copy through SQLite's
backup API. The copy is keyed on the database's contents before the build (times left
out), so a test that changes something first still gets a build of its own.

Set TASTE_TEST_FRESH_BUILDS=1 to build every time, to check a copy changes nothing.
"""

import hashlib
import os
import re
import sqlite3
from collections.abc import Callable

# Kept here so a test that patches sqlite3.connect can't catch the snapshot's own.
_connect = sqlite3.connect
_snapshots: dict[tuple[str, str], sqlite3.Connection] = {}
# A fresh database stamps its default settings with the time it was made.
_STAMP = re.compile(r"'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d'")


def _fingerprint(conn: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for line in conn.iterdump():
        digest.update(_STAMP.sub("''", line).encode("utf-8"))
    return digest.hexdigest()


def build_once(conn: sqlite3.Connection, name: str, build: Callable[[], None]) -> None:
    """Run `build` against `conn`, or copy in what it made the first time."""
    if os.environ.get("TASTE_TEST_FRESH_BUILDS"):
        build()
        return
    if conn.in_transaction:
        conn.commit()
    key = (name, _fingerprint(conn))
    snapshot = _snapshots.get(key)
    if snapshot is not None:
        snapshot.backup(conn)
        return
    build()
    if conn.in_transaction:
        conn.commit()
    snapshot = _connect(":memory:", check_same_thread=False)
    conn.backup(snapshot)
    _snapshots[key] = snapshot


class _Sync:
    """What one real Sync everything did: its database afterwards and what it sent."""

    def __init__(self) -> None:
        self.sent: list[str | None] = []  # progress messages, None for recs_updated
        self.results: dict[str, bool] = {}
        self.snapshot: sqlite3.Connection | None = None


_syncs: dict[tuple[str, str], _Sync] = {}


def reuse_syncs(monkeypatch, name: str) -> None:
    """Make the Dashboard's Sync everything replay an earlier identical one.

    The first sync from a given database runs for real; its database at the end and the
    signals it sent are kept. A later sync starting from the same database copies that
    database in and sends the same signals, so the window does everything it does after
    a real sync (refreshes, recaps, the search index) without the ten seconds of work.
    """
    if os.environ.get("TASTE_TEST_FRESH_BUILDS"):
        return
    from PySide6.QtCore import Qt

    from taste import db
    from taste.desktop import dashboard, workers

    class ReusingSyncWorker(workers.SyncWorker):
        _sync: _Sync | None = None

        def run(self) -> None:
            if self.source != "all" or self.quick or not self.path.is_file():
                super().run()
                return
            conn = db.connect(self.path, create=False)
            try:
                key = (name, _fingerprint(conn))
            finally:
                conn.close()
            earlier = _syncs.get(key)
            if earlier is not None:
                self._replay(earlier)
            else:
                self._record(key)

        def _replay(self, earlier: _Sync) -> None:
            conn = db.connect(self.path, create=False)
            try:
                earlier.snapshot.backup(conn)
            finally:
                conn.close()
            for message in earlier.sent:
                if message is None:
                    self.recs_updated.emit()
                else:
                    self.message.emit(message)
            self.done.emit(dict(earlier.results))

        def _record(self, key: tuple[str, str]) -> None:
            self._sync = _Sync()
            # Direct connections run here, on this thread, as each signal is sent.
            self.message.connect(self._note_message, Qt.DirectConnection)
            self.recs_updated.connect(self._note_recs, Qt.DirectConnection)
            self.done.connect(self._note_done, Qt.DirectConnection)
            super().run()
            sync = self._sync
            if sync.snapshot is not None and sync.results and all(sync.results.values()):
                _syncs[key] = sync

        def _note_message(self, message: str) -> None:
            self._sync.sent.append(message)

        def _note_recs(self) -> None:
            self._sync.sent.append(None)

        def _note_done(self, results: dict) -> None:
            self._sync.results = dict(results)

        def _refresh_recommendations(self, conn) -> None:
            super()._refresh_recommendations(conn)
            if self._sync is None:
                return  # a quick sync, run as it is
            # The last write of the sync: keep the database as it is now, before the
            # window's own follow-ups (recaps, past-recap offers) write to it.
            if conn.in_transaction:
                conn.commit()
            snapshot = _connect(":memory:", check_same_thread=False)
            conn.backup(snapshot)
            self._sync.snapshot = snapshot

    monkeypatch.setattr(dashboard, "SyncWorker", ReusingSyncWorker)
