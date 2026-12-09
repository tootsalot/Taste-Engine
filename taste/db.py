"""SQLite connection, schema setup, and time helpers."""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parent / "sql"

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
# Index rows read per index when counting rows for the query planner (see optimize):
# the top of the range SQLite advises, so a long history costs no more than a short one.
ANALYSIS_LIMIT = 1000
# How long a sync's connection waits for the write lock. Several sources sync at once,
# each on its own connection, and a long write from one (the Last.fm backfill) has to be
# waited out by the others instead of failing them.
SYNC_BUSY_TIMEOUT_MS = 300_000
# Most each connection's page cache may hold, in KiB (see connect).
CACHE_KIB = 32_768


def connect(
    path: str | Path,
    *,
    setup: bool = True,
    busy_timeout_ms: int = 10_000,
    create: bool | None = None,
) -> sqlite3.Connection:
    """Open a profile database, creating the file, tables, settings, and views if needed.

    `setup=False` skips the schema work, for connections opened after it's known
    to be done (the desktop app opens many short-lived ones). With `setup=True` it is
    skipped too, after a read, once this version set the database up (is_set_up).
    The connection runs in
    autocommit mode. Use `transaction()` to group writes. `busy_timeout_ms` is how long
    a write waits for another connection's write lock (syncs use SYNC_BUSY_TIMEOUT_MS).

    `create=False` (the default with `setup=False`) opens only a file that is there and
    raises FileNotFoundError otherwise. Checking first and then connecting left a gap: a
    profile deleted in between (by the CLI, or by a test) came back as an empty file.
    """
    path = Path(path)
    if create is None:
        create = setup
    if str(path) == ":memory:":
        conn = sqlite3.connect(path, isolation_level=None)
    elif create:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
    else:
        try:
            conn = sqlite3.connect(
                f"{path.resolve().as_uri()}?mode=rw", uri=True, isolation_level=None
            )
        except sqlite3.OperationalError as exc:
            if path.is_file():
                raise
            raise FileNotFoundError(f"The database {path.name} is gone.") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # Wait instead of failing when another connection holds the write lock, and use
        # WAL so the app can read while a sync thread writes.
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        # SQLite's default page cache is 2 MB. The reports read every play through an index
        # in item or artist order, which jumps around the file, and with 2 MB most of those
        # jumps read their page from the operating system again: a year's new artists took
        # 1.2 s over 140,000 plays, and 0.24 s with room for 32 MB (2026-12-09). The cache
        # only grows as pages are read.
        conn.execute(f"PRAGMA cache_size = -{CACHE_KIB}")
        if setup and not is_set_up(conn):
            apply_schema(conn)
    except BaseException:
        # Closed here, not left to the garbage collector: the traceback keeps this frame,
        # and with it the open file, alive. On Windows an open file can't be deleted, so a
        # restore whose setup failed left its whole staging copy behind in the profiles
        # folder, and a profile whose setup hit a lock couldn't be deleted meanwhile.
        conn.close()
        raise
    return conn


def is_set_up(conn: sqlite3.Connection) -> bool:
    """Whether this database was set up by this version of the code, so opening it needs
    no writes. It reads only: the stored stamp (PRAGMA user_version), then that no
    later column is missing and no retired source is left (an older copy restored over
    it, say). The full setup used to run on every open, writing defaults, scope notes,
    the views, local times, and ANALYZE, and with an ordinary open's short busy timeout
    it failed while another process synced.

    The stamp folds in PRAGMA schema_version, which SQLite bumps on any table or view
    change. A build older than the stamp never writes user_version but rebuilds its own
    views on every open, so without it a newer build opened after it kept the old views."""
    if conn.execute("PRAGMA user_version").fetchone()[0] != _setup_stamp(conn):
        return False
    return not _missing_columns(conn) and not _has_retired_sources(conn)


# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS won't add
# them to an existing database, so they're added here. ALTER TABLE ... ADD ports to
# SQL Server; reading PRAGMA table_info is SQLite-only and stays in Python.
ADDED_COLUMNS = [
    ("raw_api_pages", "payload_encoding", "TEXT NOT NULL DEFAULT ''"),
    ("stg_mal_anime", "broadcast_day", "TEXT"),
    ("stg_mal_anime", "broadcast_time", "TEXT"),
    ("stg_tmdb_tv", "overview", "TEXT"),
    ("stg_tmdb_tv", "original_language", "TEXT"),
    ("stg_tmdb_tv", "origin_country_json", "TEXT"),
    ("stg_mal_anime", "main_picture_url", "TEXT"),
    ("stg_mal_anime", "nsfw_rating", "TEXT"),
    ("stg_lastfm_scrobbles", "image_url", "TEXT"),
    ("rec_items", "facts_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("stg_mal_anime", "num_list_users", "INTEGER"),
    ("stg_mal_anime", "popularity_rank", "INTEGER"),
    ("stg_mal_anime", "score_rank", "INTEGER"),
    ("stg_mal_anime", "synopsis", "TEXT"),
    ("stg_mal_anime_details", "fields_version", "INTEGER NOT NULL DEFAULT 0"),
    ("stg_tmdb_movies", "overview", "TEXT"),
    ("stg_tmdb_movies", "popularity", "REAL"),
    ("stg_tmdb_movies", "keywords_json", "TEXT"),
    ("stg_tmdb_tv", "keywords_json", "TEXT"),
    ("stg_hardcover_books", "similar_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("stg_hardcover_books", "description", "TEXT"),
    ("stg_hardcover_books", "users_count", "INTEGER"),
    ("stg_hardcover_books", "users_read_count", "INTEGER"),
    ("stg_hardcover_books", "details_at", "TEXT"),
    ("recap_runs", "pictures_missing", "INTEGER NOT NULL DEFAULT 0"),
    ("stg_mal_anime_details", "unavailable_at", "TEXT"),
    ("stg_hardcover_books", "unavailable_at", "TEXT"),
    ("sync_lastfm_windows", "username", "TEXT NOT NULL DEFAULT ''"),
    ("rec_dismissed", "title", "TEXT NOT NULL DEFAULT ''"),
    ("stg_lastfm_track_info", "wiki", "TEXT"),
    ("stg_lastfm_track_info", "wiki_checked_at", "TEXT"),
]


def _missing_columns(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    columns: dict[str, set[str]] = {}
    for table, _, _ in ADDED_COLUMNS:
        if table not in columns:
            columns[table] = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    return [entry for entry in ADDED_COLUMNS if entry[1] not in columns[entry[0]]]


def _add_missing_columns(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    added = set()
    for table, column, decl in ADDED_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            except sqlite3.OperationalError as exc:
                # Another process upgrading at the same moment added it first. The column
                # is there, and that process runs the upgrade steps that go with it.
                if "duplicate column" not in str(exc).lower():
                    raise
                continue
            added.add((table, column))
    return added


# Books came from a Goodreads export, with Open Library covers, until Hardcover
# replaced both (2026-10-15). Hardcover holds the same history, so keeping the old rows
# would count every book twice. They're removed once; the export file isn't touched.
RETIRED_SOURCES = ("goodreads", "openlibrary")
RETIRED_TABLES = ("stg_goodreads_books", "stg_openlibrary_books")
_ITEM_TABLES = (
    "core_behavior_events", "core_community_ratings", "core_curation", "core_item_creators",
    "core_item_external_ids", "core_item_images", "core_item_tags", "core_ratings",
)  # fmt: skip


def _has_retired_sources(conn: sqlite3.Connection) -> bool:
    marks = ", ".join("?" for _ in RETIRED_SOURCES)
    return (
        conn.execute(
            f"SELECT 1 FROM core_sources WHERE source IN ({marks})", RETIRED_SOURCES
        ).fetchone()
        is not None
    )


def _retire_old_sources(conn: sqlite3.Connection) -> None:
    if not _has_retired_sources(conn):
        return
    marks = ", ".join("?" for _ in RETIRED_SOURCES)
    old = RETIRED_SOURCES
    items = f"(SELECT item_id FROM core_items WHERE source IN ({marks}))"
    creators = f"(SELECT creator_id FROM core_creators WHERE source IN ({marks}))"
    with transaction(conn):
        for table in RETIRED_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.execute(
            "DELETE FROM core_event_local_times WHERE event_id IN ("
            f"SELECT event_id FROM core_behavior_events WHERE source IN ({marks}) "
            f"OR item_id IN {items})",
            old + old,
        )
        for table in _ITEM_TABLES:
            conn.execute(
                f"DELETE FROM {table} WHERE source IN ({marks}) OR item_id IN {items}", old + old
            )
        conn.execute(
            f"DELETE FROM core_item_links WHERE source IN ({marks}) "
            f"OR child_item_id IN {items} OR parent_item_id IN {items}",
            old * 3,
        )
        conn.execute(
            f"DELETE FROM core_item_similarity WHERE source IN ({marks}) "
            f"OR item_id IN {items} OR similar_item_id IN {items}",
            old * 3,
        )
        conn.execute(f"DELETE FROM core_item_creators WHERE creator_id IN {creators}", old)
        conn.execute(
            f"DELETE FROM core_creator_external_ids WHERE source IN ({marks}) "
            f"OR creator_id IN {creators}",
            old + old,
        )
        conn.execute(f"DELETE FROM core_items WHERE source IN ({marks})", old)
        conn.execute(f"DELETE FROM core_creators WHERE source IN ({marks})", old)
        conn.execute(f"DELETE FROM raw_api_pages WHERE source IN ({marks})", old)
        conn.execute(f"DELETE FROM sync_runs WHERE source IN ({marks})", old)
        conn.execute(f"DELETE FROM core_sources WHERE source IN ({marks})", old)


def _offer_card(conn: sqlite3.Connection, key: str) -> None:
    """Turn a Dashboard card on once for a profile that already had its own choice of cards,
    keeping every other choice. A marker records it, so later opens respect someone
    turning the card off (a new profile gets the card from the setting's default)."""
    from taste import settings  # local import: settings imports this module

    marker = f"dashboard_card_{key}"
    if conn.execute("SELECT 1 FROM app_state WHERE state_key = ?", (marker,)).fetchone():
        return
    cards = settings.get(conn, "dashboard_cards").split(",")
    if key not in cards:
        settings.set_value(conn, "dashboard_cards", [*cards, key])
    conn.execute(
        "INSERT INTO app_state (state_key, state_value, updated_at) VALUES (?, ?, ?)",
        (marker, "offered", utc_now()),
    )


def setup_fingerprint() -> int:
    """A number that changes whenever anything the setup writes could change: the schema,
    the views, the columns added later, the settings registry, the Last.fm scope notes,
    the retired sources, and the app's version. Hashed with the schema version into
    PRAGMA user_version (see _setup_stamp), it tells a later open the setup is done."""
    from taste import __version__, settings  # local import: settings imports this module

    parts = [
        (SQL_DIR / "schema.sql").read_text(encoding="utf-8"),
        (SQL_DIR / "views.sql").read_text(encoding="utf-8"),
        repr(ADDED_COLUMNS),
        repr(RETIRED_SOURCES),
        repr([(s.key, s.kind, repr(s.default)) for s in settings.SETTINGS]),
        repr(sorted(settings.STANDARD_SCOPE_NOTES.items())),
        __version__,
    ]
    digest = hashlib.sha256("\x00".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF or 1  # 0 means never set up


def _setup_stamp(conn: sqlite3.Connection) -> int:
    """The value user_version holds once this code set the database up: the fingerprint
    and the schema's current version, hashed into a positive signed 32-bit number."""
    schema_version = conn.execute("PRAGMA schema_version").fetchone()[0]
    text = f"{setup_fingerprint()}:{schema_version}"
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF or 1  # 0 means never set up


def apply_schema(conn: sqlite3.Connection) -> None:
    """Set up the tables, columns, settings, and views, and record the stamp that lets
    later opens skip all of it (see is_set_up)."""
    # Local imports: both modules import this one.
    from taste import local_time, settings

    conn.executescript((SQL_DIR / "schema.sql").read_text(encoding="utf-8"))
    added = _add_missing_columns(conn)
    _retire_old_sources(conn)
    settings.ensure_defaults(conn)
    if ("stg_mal_anime", "broadcast_day") in added:
        # Enable the new card once on upgrade, preserving every other card choice.
        # Later opens must respect someone turning Airing now off.
        cards = settings.get(conn, "dashboard_cards").split(",")
        if "airing" not in cards:
            settings.set_value(conn, "dashboard_cards", [*cards, "airing"])
    _offer_card(conn, "trend")
    if ("stg_tmdb_tv", "original_language") in added:
        # TV picks leave out anime by origin; shows synced before 2.3 get theirs
        # from the stored responses, once (no network).
        from taste.sources import tmdb

        tmdb.backfill_origins(conn)
    settings.apply_source_notes(conn)
    # One transaction, so another connection reading a report while this one starts
    # sees the old views or the new ones, never a moment with the view missing. It takes
    # the write lock first (see `transaction`): a deferred BEGIN read the schema, then
    # failed at once with "database is locked" if another connection wrote meanwhile.
    views = (SQL_DIR / "views.sql").read_text(encoding="utf-8")
    conn.executescript("BEGIN IMMEDIATE;\n" + views + "\nCOMMIT;")
    local_time.refresh(conn)
    optimize(conn)
    # Last, so a setup that stopped partway runs again on the next open, and after the
    # ANALYZE, whose first run creates sqlite_stat1 and so changes the schema version.
    conn.execute(f"PRAGMA user_version = {int(_setup_stamp(conn))}")


def optimize(conn: sqlite3.Connection) -> None:
    """Bring the row counts SQLite plans its queries from (sqlite_stat1) up to date.

    Without them it guessed wrong for every question about a span of dates: "plays in
    October" read every play ever synced and then kept October's, instead of starting
    from October's dates. On a library of 20,000 plays the Dashboard's month card took
    25 ms and a month's recap 116 ms; with the counts, 2 ms and 49 ms (2026-11-10).
    Runs each time the schema is set up (a profile's first open, and the first open after
    an upgrade) and again once a sync has finished. It reads a sample of each index, so it
    stays quick on a long history: about 10 ms on a 96 MB library.

    A plain ANALYZE, not PRAGMA optimize, whose choice of tables depends on the SQLite
    version (its "every table" option needs 3.46, and Ubuntu 24.04 has 3.45). What a
    query then starts from is still SQLite's call: the numbers above were measured on
    Windows with SQLite 3.49, and 3.45 read every play first in a test of 400 plays.
    """
    with contextlib.suppress(sqlite3.Error):  # locked or read-only: the old counts stay
        conn.execute(f"PRAGMA analysis_limit = {ANALYSIS_LIMIT}")
        conn.execute("ANALYZE")
        # Not the events: a sample of the first entries of an index whose leading column
        # is the source reads as "one source holds about 1,000 rows", whatever it holds.
        # From about 100,000 plays SQLite then drove a period query from every event
        # instead of the date index (a year of plays: 2.4 s, against 0.25 s with true
        # counts, measured 2026-11-28). The events' own indexes are counted in full: 45 ms
        # on 150,000 plays, and the cost grows with the history like the history does.
        conn.execute("PRAGMA analysis_limit = 0")
        conn.execute("ANALYZE core_behavior_events")
        conn.execute(f"PRAGMA analysis_limit = {ANALYSIS_LIMIT}")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block of writes as one transaction. Rolls back on any exception, a failed
    COMMIT included.

    It takes the write lock at once (BEGIN IMMEDIATE). A deferred BEGIN that read first
    and wrote later could find another connection had written in between, and SQLite
    then fails it straight away with "database is locked" instead of waiting its turn.
    Taking the lock first makes parallel syncs queue on the busy timeout.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # SQLite may have rolled back by itself (a full disk, an I/O error); a second
        # ROLLBACK would fail and hide the real error.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    try:
        conn.execute("COMMIT")
    except BaseException:
        # A COMMIT that fails (a deferred constraint, a full disk) can leave the
        # transaction open, and every later write on this connection would join it.
        if conn.in_transaction:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(TIMESTAMP_FORMAT)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def from_unix(seconds: float) -> datetime:
    """Unix seconds as an aware UTC datetime, worked out by adding to the epoch.
    datetime.fromtimestamp asks the OS, and Windows refuses anything after the year 3000
    (OSError) though the stored text format holds dates to 9999."""
    return _EPOCH + timedelta(seconds=seconds)


def unix_to_utc(seconds: int) -> str:
    return from_unix(seconds).strftime(TIMESTAMP_FORMAT)


def iso_to_utc(value: str) -> str:
    """Convert an ISO 8601 timestamp with an offset (as MAL sends) to our UTC text format."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT)


def utc_to_unix(value: str) -> int:
    """Convert our UTC text format back to Unix seconds."""
    parsed = datetime.strptime(value, TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())
