"""Run syncs for a profile. Shared by the CLI and the desktop app."""

from __future__ import annotations

import contextlib
import functools
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

from taste import activity, credentials, db, enrich, raw, recommend, settings, sync_report
from taste.config import ConfigError
from taste.db import optimize, transaction, utc_now
from taste.http_client import ApiError, HttpClient
from taste.recommend import selection
from taste.secrets_store import SecretStore, SecretStoreError
from taste.sources import hardcover, hardcover_auth, lastfm, mal, tmdb

SOURCES = ("mal", "lastfm", "tmdb", "hardcover")
SOURCE_LABELS = {
    "mal": "MyAnimeList",
    "lastfm": "Last.fm",
    "tmdb": "TMDB",
    "hardcover": "Hardcover",
}

ClientFactory = Callable[[list[str]], HttpClient]


def _default_client(secrets: list[str]) -> HttpClient:
    return HttpClient(secrets=secrets)


@contextmanager
def closing_clients(factory: ClientFactory) -> Iterator[ClientFactory]:
    """A factory that makes clients like `factory` and closes each one when the block
    ends. A sync, a connection test or a recommendations refresh used to leave every
    client's session (and its sockets) open until the garbage collector found it."""
    made: list[Any] = []

    def make(secrets: list[str]) -> HttpClient:
        client = factory(secrets)
        made.append(client)
        return client

    try:
        yield make
    finally:
        for client in made:
            close = getattr(client, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    close()


Result = TypeVar("Result")


def _patient(run: Callable[..., Result]) -> Callable[..., Result]:
    """Give the caller's connection a sync's busy timeout while a sync or refresh runs,
    and the old one back after. The app's workers open an ordinary connection (10 s),
    and a write that had to wait longer for another process's sync failed the run."""

    @functools.wraps(run)
    def patient(conn: sqlite3.Connection, *args: Any, **kwargs: Any) -> Result:
        before = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute(f"PRAGMA busy_timeout = {int(db.SYNC_BUSY_TIMEOUT_MS)}")
        try:
            return run(conn, *args, **kwargs)
        finally:
            with contextlib.suppress(sqlite3.Error):
                conn.execute(f"PRAGMA busy_timeout = {int(before)}")

    return patient


@_patient
def sync_sources(
    conn: sqlite3.Connection,
    profile_id: str,
    source: str,
    *,
    store: SecretStore | None = None,
    out: Callable[[str], None] = print,
    client_factory: ClientFactory = _default_client,
    quick: bool = False,
    **sync_kwargs: Any,
) -> dict[str, bool]:
    """Sync one source or 'all'. Returns {source: succeeded}.

    In 'all', a missing key or a failure in one source doesn't stop the others, and the
    sources run at the same time when the database is a file (see `_sync_parallel`). `quick`
    reads new and changed ratings, plays, and lists, but skips refreshing TMDB details
    already fetched and Last.fm track lengths.
    """
    store = store or SecretStore()
    targets = list(SOURCES) if source == "all" else [source]
    if source == "all" and not _connected(credentials.tmdb_connected, profile_id, store):
        targets.remove("tmdb")  # never set up: not a failure, just not part of "all" yet
    if source == "all" and not _connected(credentials.hardcover_connected, profile_id, store):
        targets.remove("hardcover")
    path = _database_file(conn)
    if source == "all" and path is not None and len(targets) > 1:
        results = _sync_parallel(
            path,
            profile_id,
            targets,
            store=store,
            out=out,
            client_factory=client_factory,
            quick=quick,
            sync_kwargs=sync_kwargs,
        )
    else:
        results = {}
        for name in targets:
            results[name] = _sync_one(
                conn,
                profile_id,
                name,
                store=store,
                out=out,
                client_factory=client_factory,
                quick=quick,
                sync_kwargs=sync_kwargs,
            )
    pruned = raw.prune(conn, settings.get(conn, "raw_retention_days"))
    if pruned:
        out(f"Cleaned up {pruned} old raw API pages.")
    raw.compress_old_pages(conn)
    if raw.compact(conn):
        out("Compacted the database file.")
    optimize(conn)  # a first sync takes tables from empty to full: plan for what's there now
    return results


class _Stopped(Exception):
    """Raised by a source thread's `out` once another source stopped the run. An
    Exception, not a BaseException, so the source sync marks its run row failed."""


class _WatchedOut:
    """Passes each line to `out` and remembers whether `out` raised. `out` raising means
    the run is being stopped (the desktop worker was cancelled, or another source
    stopped the sync), which must stop everything; any other error is a bug in one
    source, which only that source should pay for."""

    def __init__(self, out: Callable[[str], None]) -> None:
        self.out = out
        self.raised = False

    def __call__(self, message: str) -> None:
        try:
            self.out(message)
        except BaseException:
            self.raised = True
            raise


def _contained(label: str, step: str, out: Callable[[str], None], call: Callable) -> Any:
    """Run one source's step of a recommendations refresh with a watched `out`. An
    unexpected error (an answer in a shape nobody planned for, say) gives a problem line
    and None, and the other sources still get their turn; a stopped run still stops."""
    watched = _WatchedOut(out)
    try:
        return call(watched)
    except Exception as exc:
        if watched.raised:
            raise
        out(sync_report.failed(label, step, exc, _SKIPPED))
        return None


def _sync_parallel(
    path: Path,
    profile_id: str,
    targets: list[str],
    *,
    store: SecretStore,
    out: Callable[[str], None],
    client_factory: ClientFactory,
    quick: bool,
    sync_kwargs: dict[str, Any],
) -> dict[str, bool]:
    """Every source at once, each in its own thread with its own connection. The sources
    spend most of their time waiting on the network, and their writes queue on the
    lock (BEGIN IMMEDIATE and a long busy timeout), so Sync everything takes about as
    long as the slowest source instead of all of them added up.

    A bug in one source only stops that source (`_sync_one` reports it). When the run is
    stopped (`out` raising because the desktop worker was cancelled, or Ctrl+C), the
    others stop at their next message. Every thread is
    joined before the first error is raised again, so no connection is left open."""
    stop = threading.Event()
    errors: list[BaseException] = []
    done: dict[str, bool] = {}
    ended = {name: threading.Event() for name in targets}
    # A thread whose start() raised may or may not come up later (Ctrl+C can land after
    # the OS thread was asked for). Under `gate`, it either says it began, so I wait for
    # it, or finds I gave up on it, and leaves before touching the database.
    gate = threading.Lock()
    began: set[str] = set()
    abandoned: set[str] = set()

    def thread_out(message: str) -> None:
        if stop.is_set():
            raise _Stopped("stopped because another source stopped the sync")
        out(message)

    def work(name: str) -> None:
        try:
            with gate:
                if name in abandoned:
                    return
                began.add(name)
            # Opened here, not on the caller's thread: a connection stays in its thread.
            thread_conn = db.connect(path, setup=False, busy_timeout_ms=db.SYNC_BUSY_TIMEOUT_MS)
            try:
                done[name] = _sync_one(
                    thread_conn,
                    profile_id,
                    name,
                    store=store,
                    out=thread_out,
                    client_factory=client_factory,
                    quick=quick,
                    sync_kwargs=sync_kwargs,
                )
            finally:
                thread_conn.close()
        except _Stopped:
            done[name] = False
        except BaseException as exc:  # raised again on the caller's thread after the join
            errors.append(exc)
            stop.set()
            done[name] = False
        finally:
            ended[name].set()

    threads = {n: threading.Thread(target=work, args=(n,), name=f"sync-{n}") for n in targets}
    starting: set[str] = set()  # start() was called
    launched: set[str] = set()  # start() returned, or the thread said it began
    interrupted: BaseException | None = None
    # Ctrl+C reaches only this thread, at any line here, and start() itself can fail
    # ("can't start new thread"). After either this goes round again, starting nothing
    # more, until every source that started has stopped at its next message, so no thread
    # writes after this returns. It waits on each thread's own Event, not on
    # join(timeout): on Python 3.12 a join interrupted by Ctrl+C can mark a thread that
    # is still running as finished.
    while True:
        try:
            for name, thread in threads.items():
                if name in starting or ended[name].is_set():
                    continue
                if stop.is_set():
                    ended[name].set()  # never started: nothing to wait for
                    continue
                starting.add(name)
                thread.start()
                launched.add(name)
            for name in starting - launched:  # start() raised
                with gate:
                    if name in began:
                        launched.add(name)
                    else:
                        abandoned.add(name)
                        ended[name].set()
            for name, thread in threads.items():
                while not ended[name].wait(0.2):
                    pass
                if name in launched:
                    thread.join()  # only returning from work() is left
            break
        except BaseException as exc:
            interrupted = interrupted or exc
            stop.set()
    if interrupted is not None:
        raise interrupted
    if errors:
        raise errors[0]
    return {name: done.get(name, False) for name in targets}


def _database_file(conn: sqlite3.Connection) -> Path | None:
    """The file behind a connection's main database, or None when it has no file (an
    in-memory or temporary database, which other connections can't open)."""
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return Path(row[2]) if row[2] else None
    return None


def _sync_one(
    conn: sqlite3.Connection,
    profile_id: str,
    name: str,
    *,
    store: SecretStore,
    out: Callable[[str], None],
    client_factory: ClientFactory,
    quick: bool,
    sync_kwargs: dict[str, Any],
) -> bool:
    """Sync one source. A missing key, a failed sign-in refresh, a credential store
    that can't be read, or an unexpected error in this source gives a problem line and
    False instead of stopping the others. A stopped run (`out` raising) still stops."""
    out = _WatchedOut(out)
    with closing_clients(client_factory) as client_factory:
        try:
            if name == "hardcover":
                tokens = hardcover_tokens(profile_id, store, client_factory, sync_kwargs.get("now"))
                client = client_factory([tokens.access, tokens.refresh])
                return hardcover.sync(conn, client, tokens.access, out).status == "success"
            if name == "tmdb":
                cfg = credentials.tmdb(conn, profile_id, store)
                if not cfg.user_token or not cfg.account_id:
                    raise ConfigError("connect your TMDB account on the Settings page first.")
                client = client_factory([cfg.read_token, cfg.user_token])
                return tmdb.sync(conn, client, cfg, out=out, quick=quick).status == "success"
            if name == "mal":
                cfg = credentials.mal(conn, profile_id, store)
                client = client_factory([cfg.client_id])
                return mal.sync(conn, client, cfg, out=out).status == "success"
            cfg = credentials.lastfm(conn, profile_id, store)
            client = client_factory([cfg.api_key])
            ok = lastfm.sync(conn, client, cfg, out=out, **sync_kwargs).status == "success"
            if ok and not quick:
                # Lengths for "about how many hours": the recaps still open first,
                # then all time until enough plays have one.
                clock = sync_kwargs.get("now")
                now = datetime.fromtimestamp(clock(), timezone.utc) if clock else None
                enrich.fetch_track_lengths(
                    conn, client, cfg, activity.length_spans(conn, now), out, now=now
                )
            return ok
        # A missing key, Hardcover's sign-in refresh (the only ApiError that gets here), or
        # a credential store that failed: this source is skipped, the others still run.
        except (ConfigError, ApiError, SecretStoreError) as exc:
            label = SOURCE_LABELS[name]
            out(sync_report.failed(label, "sync", exc, f"{label} wasn't synced this time"))
        except Exception as exc:
            if out.raised:
                raise
            # A bug, or an answer in a shape nobody planned for: this source only. Its
            # committed pages stay and its run row is already marked failed.
            label = SOURCE_LABELS[name]
            out(sync_report.failed(label, "sync", exc, f"{label} wasn't synced this time"))
        return False


def _connected(check: Callable[[str, SecretStore], bool], profile_id: str, store) -> bool:
    """Whether an account is connected. A credential store that can't be read counts as
    connected, so the sync tries it and says what went wrong instead of leaving it out."""
    try:
        return check(profile_id, store)
    except SecretStoreError:
        return True


def check_connection(
    conn: sqlite3.Connection,
    profile_id: str,
    source: str,
    *,
    store: SecretStore | None = None,
    client_factory: ClientFactory = _default_client,
) -> tuple[bool, str]:
    """Make one cheap API call to check the key and username. Returns (ok, message)."""
    with closing_clients(client_factory) as client_factory:
        store = store or SecretStore()
        label = SOURCE_LABELS[source]
        try:
            if source == "hardcover":
                tokens = hardcover_tokens(profile_id, store, client_factory)
                client = client_factory([tokens.access, tokens.refresh])
                client.max_retries = 1
                name = hardcover.me(client, tokens.access)[1]
                return True, f"{label}: connected as {name}." if name else f"{label}: connected."
            if source == "tmdb":
                cfg = credentials.tmdb(conn, profile_id, store)
                client = client_factory([cfg.read_token])
                client.max_retries = 1
                tmdb.check_token(client, cfg.read_token)
                account = " Your account is connected." if cfg.user_token else ""
                return True, f"{label}: the read access token works.{account}"
            if source == "mal":
                cfg = credentials.mal(conn, profile_id, store)
                client = client_factory([cfg.client_id])
                client.max_retries = 1
                client.get_json(
                    f"{mal.API_BASE}/users/{quote(cfg.username, safe='')}/animelist",
                    params={"limit": 1},
                    headers={"X-MAL-CLIENT-ID": cfg.client_id},
                    checker=mal.check_response,
                )
            else:
                cfg = credentials.lastfm(conn, profile_id, store)
                client = client_factory([cfg.api_key])
                client.max_retries = 1
                client.get_json(
                    lastfm.API_URL,
                    params={
                        "method": "user.getinfo",
                        "user": cfg.username,
                        "api_key": cfg.api_key,
                        "format": "json",
                    },
                    checker=lastfm.check_error,
                )
        except (ConfigError, ApiError, SecretStoreError) as exc:
            return False, f"{label}: {exc}"
        return True, f"{label}: connected as {cfg.username}."


@_patient
def refresh_recommendations(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    store: SecretStore | None = None,
    out: Callable[[str], None] = print,
    client_factory: ClientFactory = _default_client,
    fetch: bool = True,
    now: datetime | None = None,
    on_update: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Fetch what's missing (unless fetch=False), then recompute every list.

    A source without a key or username is skipped; its list just uses what's cached.
    The anime list is saved as soon as the MAL part is done, so it can be shown
    while Last.fm is still fetching. `on_update` is called after each save.
    """
    with closing_clients(client_factory) as make:
        return _refresh_recommendations(
            conn,
            profile_id,
            store=store,
            out=out,
            client_factory=make,
            fetch=fetch,
            now=now,
            on_update=on_update,
        )


# What a source skipped in a recommendations refresh leaves out.
_SKIPPED = "new details for its suggestions. Its list uses what is saved"


def _refresh_recommendations(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    store: SecretStore | None,
    out: Callable[[str], None],
    client_factory: ClientFactory,
    fetch: bool,
    now: datetime | None,
    on_update: Callable[[], None] | None,
) -> dict[str, int]:

    pool_cache = {}

    def compute(*kinds: str) -> dict[str, int]:
        # Every list is built first, with no write lock held: fitting the models takes
        # seconds on a large library, and a sync in another process would wait (or, with
        # an ordinary open's short timeout, fail) on all of it. The calibrations found
        # meanwhile wait in memory and are saved with the lists in one short write.
        began = utc_now()
        with selection.deferred_calibrations() as calibrations:
            built = recommend.build_runs(conn, now, kinds, pool_cache=pool_cache)
        with transaction(conn):
            selection.write_calibrations(conn, calibrations)
            # A recompute in another process (the CLI beside the app) may have saved a
            # list after this build began, from newer data: saving this one would make
            # the older list the latest.
            fresh = []
            for entry in built:
                newer = conn.execute(
                    "SELECT 1 FROM rec_runs WHERE kind = ? AND created_at > ?", (entry[0], began)
                ).fetchone()
                if newer is None:
                    fresh.append(entry)
                else:
                    out(f"Recommendations: kept the newer {entry[0]} list saved meanwhile.")
            recommend.save_runs(conn, fresh)
        if on_update is not None:
            on_update()
        return recommend.list_counts(conn)

    store = store or SecretStore()
    lastfm_cfg = None
    pending = ["anime", "music", "film", "tv", "book"]
    if fetch:
        try:
            mal_cfg = credentials.mal(conn, profile_id, store)
        except ConfigError:
            out("Recommendations: skipping MyAnimeList (no key or username).")
        except SecretStoreError as exc:
            out(sync_report.failed("MyAnimeList", "details for suggestions", exc, _SKIPPED))
        else:
            mal_client = client_factory([mal_cfg.client_id])
            _contained(
                "MyAnimeList",
                "details for suggestions",
                out,
                lambda o: enrich.enrich_mal(conn, mal_client, mal_cfg, o, now=now),
            )
            compute(pending.pop(0))
            # Synopses for the shows on the list whose details came before synopses did.
            shown, _, _ = recommend.latest(conn, "anime")
            missing = [
                int(r.item_key) for r in shown if not r.facts.get("about") and r.item_key.isdigit()
            ]
            if _contained(
                "MyAnimeList",
                "summaries for suggestions",
                out,
                lambda o: enrich.fetch_synopses(conn, mal_client, mal_cfg, missing, o, now=now),
            ):
                pool_cache.pop("anime", None)  # rebuilt with the new synopses
                compute("anime")
        try:
            lastfm_cfg = credentials.lastfm(conn, profile_id, store)
        except ConfigError:
            out("Recommendations: skipping Last.fm (no key or username).")
        except SecretStoreError as exc:
            out(sync_report.failed("Last.fm", "details for suggestions", exc, _SKIPPED))
        else:
            seeds = settings.get(conn, "rec_seed_artists")
            _contained(
                "Last.fm",
                "details for suggestions",
                out,
                lambda o: enrich.enrich_lastfm(
                    conn,
                    client_factory([lastfm_cfg.api_key]),
                    lastfm_cfg,
                    o,
                    now=now,
                    seed_count=seeds,
                ),
            )
        # A store that can't be read, or an account token left without its read token,
        # skips that source: the other lists are still built from what's cached.
        try:
            if credentials.tmdb_connected(profile_id, store):
                tmdb_cfg = credentials.tmdb(conn, profile_id, store)
                _contained(
                    "TMDB",
                    "details for suggestions",
                    out,
                    lambda o: tmdb.enrich_recommendations(
                        conn, client_factory([tmdb_cfg.read_token]), tmdb_cfg, o, now=now
                    ),
                )
        except ConfigError as exc:
            out(f"Recommendations: skipping TMDB ({exc}).")
        except SecretStoreError as exc:
            out(sync_report.failed("TMDB", "details for suggestions", exc, _SKIPPED))
        try:
            if credentials.hardcover_connected(profile_id, store):
                clock = (lambda: now.timestamp()) if now else None
                tokens = hardcover_tokens(profile_id, store, client_factory, clock)
                _contained(
                    "Hardcover",
                    "details for suggestions",
                    out,
                    lambda o: hardcover.enrich_recommendations(
                        conn,
                        client_factory([tokens.access, tokens.refresh]),
                        tokens.access,
                        o,
                        now=now,
                    ),
                )
        except ConfigError as exc:
            out(f"Recommendations: skipping Hardcover ({exc}).")
        except (ApiError, SecretStoreError) as exc:
            # A sign-in refresh that failed, or a store that can't be read: a real problem.
            out(sync_report.failed("Hardcover", "details for suggestions", exc, _SKIPPED))
    counts = compute(*pending)
    if fetch and lastfm_cfg is not None:
        # Tags for the best suggested artists, so their fit to my tags counts (30 days).
        pool, _, _ = recommend.latest_pool(conn, "music_discover")
        names = [r.title for r in pool[: enrich.TAGGED_SUGGESTIONS]]
        if names and _contained(
            "Last.fm",
            "tags for suggestions",
            out,
            lambda o: enrich.fetch_artist_tags(
                conn, client_factory([lastfm_cfg.api_key]), lastfm_cfg, names, now, o
            ),
        ):
            counts = compute("music")
    if lastfm_cfg is not None:
        # Covers for suggested artists I've never played, then recompute so they show.
        discover, _, _ = recommend.latest(conn, "music_discover")
        missing = [r.title for r in discover if not r.image_url]
        if missing and _contained(
            "Last.fm",
            "artist pictures",
            out,
            lambda o: enrich.fetch_artist_covers(
                conn, client_factory([lastfm_cfg.api_key]), lastfm_cfg, missing, now, o
            ),
        ):
            counts = compute("music")
    if fetch:
        # A Deezer photo for each suggested artist (no key; exact name only): the picture
        # for artists Last.fm has none for, and a backup for covers that can't be
        # downloaded. Cached 30 days, so usually nothing is fetched here.
        discover, _, _ = recommend.latest(conn, "music_discover")
        rediscover, _, _ = recommend.latest(conn, "music_rediscover")
        names = [r.title for r in discover + rediscover]
        if names and _contained(
            "Deezer",
            "artist photos",
            out,
            lambda o: enrich.fetch_deezer_pictures(conn, client_factory([]), names, now, o),
        ):
            counts = compute("music")
    if fetch and lastfm_cfg is not None:
        # Who each suggested artist is, and how many people listen (cached 30 days).
        discover, _, _ = recommend.latest(conn, "music_discover")
        rediscover, _, _ = recommend.latest(conn, "music_rediscover")
        names = [r.title for r in discover + rediscover]
        if names and _contained(
            "Last.fm",
            "artist bios",
            out,
            lambda o: enrich.fetch_artist_info(
                conn, client_factory([lastfm_cfg.api_key]), lastfm_cfg, names, now, o
            ),
        ):
            counts = compute("music")
    counts = compute("everything")
    out(
        f"Recommendations ready: {counts['anime']} anime, {counts['music_discover']} new "
        f"artists, {counts['music_rediscover']} to rediscover, {counts['film']} films, "
        f"{counts['tv']} TV shows, {counts['book']} books."
    )
    return counts


_HARDCOVER_LOCKS: dict[str, threading.Lock] = {}
_HARDCOVER_LOCKS_GUARD = threading.Lock()
# How long a refresh waits for another process's refresh of the same profile. Longer
# than a refresh takes (one request, with the client's retries).
HARDCOVER_LOCK_WAIT_SECONDS = 120.0
_LOCK_POLL_SECONDS = 0.05


def hardcover_lock_path(profile_id: str, store: SecretStore) -> Path:
    """The lock file beside the profile (profile ids are slugs, so safe as file names)."""
    return Path(store.root) / f"{profile_id}.hardcover.lock"


@contextmanager
def _file_lock(path: Path, wait_seconds: float = HARDCOVER_LOCK_WAIT_SECONDS) -> Iterator[None]:
    """Hold an OS lock on a file: msvcrt on Windows, flock elsewhere. Another process,
    or another handle in this one, waits until it's released. The OS lets go of it
    when the process ends, so a crash never leaves it held."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")  # noqa: SIM115 (closed in the finally below)
    try:
        deadline = time.monotonic() + wait_seconds
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise ConfigError(
                    "another sign-in refresh is still running for this profile; "
                    "try again in a minute."
                )
            time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


def _try_lock(handle) -> bool:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        with contextlib.suppress(OSError):
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    with contextlib.suppress(OSError):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def hardcover_tokens(
    profile_id: str,
    store: SecretStore,
    client_factory: ClientFactory = _default_client,
    clock: Callable[[], float] | None = None,
) -> hardcover_auth.Tokens:
    """The stored Hardcover tokens, refreshed first when the access token is close to
    running out. The new pair is saved before it's used: the old refresh token is dead."""
    now = datetime.fromtimestamp(clock(), timezone.utc) if clock else datetime.now(timezone.utc)
    # One refresh at a time per profile, reading the tokens inside the lock: a second
    # caller then gets the pair the first one saved instead of using the dead token again.
    # The thread lock covers this process (the app syncs and refreshes on several
    # threads); the lock file covers another process, the CLI next to the app.
    with _HARDCOVER_LOCKS_GUARD:
        lock = _HARDCOVER_LOCKS.setdefault(profile_id, threading.Lock())
    with lock:
        tokens = credentials.hardcover(profile_id, store)
        if not tokens.due(now):
            return tokens
        with _file_lock(hardcover_lock_path(profile_id, store)):
            tokens = credentials.hardcover(profile_id, store)  # another process may have
            if tokens.due(now):
                with closing_clients(client_factory) as make:
                    client = make([tokens.access, tokens.refresh])
                    tokens = hardcover_auth.refresh(client, tokens.refresh, now)
                credentials.save_hardcover(profile_id, store, tokens)
    return tokens
