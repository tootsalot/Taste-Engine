import os
import sqlite3
import stat

import pytest

from taste import credentials, profiles
from taste.config import ConfigError
from taste.secrets_store import SecretStore, SecretStoreError
from tests.conftest import FakeKeyring

KEY = "fake-lastfm-key-for-tests"


def test_keyring_backend_stores_outside_the_database():
    profiles.create("me")
    ring = FakeKeyring()
    store = SecretStore(backend=ring)
    assert store.secure
    store.set("me", "LASTFM_API_KEY", f"  {KEY}  ")
    assert ring.saved == {("taste-engine", "me:LASTFM_API_KEY"): KEY}
    assert store.get_with_source("me", "LASTFM_API_KEY") == (KEY, "keyring")
    assert not (profiles.profiles_dir() / "me.keys.json").exists()
    db_bytes = profiles.db_path("me").read_bytes()
    assert KEY.encode() not in db_bytes
    ring.delete_password, works = lambda *_: 1 / 0, ring.delete_password  # a locked store
    with pytest.raises(SecretStoreError):  # never "removed" while the key is still there
        store.delete("me", "LASTFM_API_KEY")
    ring.delete_password = works
    store.delete("me", "LASTFM_API_KEY")
    assert ring.saved == {}
    store.delete("me", "LASTFM_API_KEY")  # nothing stored: nothing to say


def test_file_fallback_when_no_keyring():
    store = SecretStore(backend=None)
    assert not store.secure
    store.set("me", "MAL_CLIENT_ID", "fake-mal-id")
    path = profiles.profiles_dir() / "me.keys.json"
    assert path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.get_with_source("me", "MAL_CLIENT_ID") == ("fake-mal-id", "file")
    store.delete("me", "MAL_CLIENT_ID")
    assert not path.exists()  # last key gone, file gone


@pytest.mark.parametrize("text", ["[]", '"a key"', '{"MAL_CLIENT_ID": 7}', "{broken"])
def test_a_damaged_key_file_reads_as_unreadable_and_never_blocks_deleting(text):
    store = SecretStore(backend=None)
    path = profiles.profiles_dir() / "me.keys.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SecretStoreError, match="unreadable"):
        store.get_with_source("me", "MAL_CLIENT_ID")
    store.delete_all("me")
    assert not path.exists()


def test_environment_fallback(monkeypatch):
    store = SecretStore(backend=FakeKeyring())
    assert store.get_with_source("me", "MAL_CLIENT_ID") == (None, None)
    monkeypatch.setenv("MAL_CLIENT_ID", "from-env")
    assert store.get_with_source("me", "MAL_CLIENT_ID") == ("from-env", "env")
    store.set("me", "MAL_CLIENT_ID", "stored")
    assert store.get("me", "MAL_CLIENT_ID") == "stored"  # stored key wins over env


def test_rejects_bad_input():
    store = SecretStore(backend=FakeKeyring())
    with pytest.raises(SecretStoreError, match="empty"):
        store.set("me", "MAL_CLIENT_ID", "   ")
    with pytest.raises(SecretStoreError, match="Unknown key"):
        store.set("me", "PASSWORD", "x")
    with pytest.raises(profiles.ProfileError):
        store.set("../evil", "MAL_CLIENT_ID", "x")


def test_backend_errors_never_include_the_key():
    class Broken(FakeKeyring):
        def set_password(self, service, entry, value):
            raise RuntimeError(f"failed to save {value}")

    store = SecretStore(backend=Broken())
    with pytest.raises(SecretStoreError) as info:
        store.set("me", "LASTFM_API_KEY", KEY)
    assert KEY not in str(info.value)


def test_credentials_use_settings_and_store(tmp_path):
    from taste import db, settings

    conn = db.connect(tmp_path / "p.db")
    store = SecretStore(backend=FakeKeyring())
    with pytest.raises(ConfigError, match="Last.fm API key, username"):
        credentials.lastfm(conn, "me", store)
    store.set("me", "LASTFM_API_KEY", KEY)
    settings.set_value(conn, "lastfm_username", "example_user")
    cfg = credentials.lastfm(conn, "me", store)
    assert (cfg.api_key, cfg.username) == (KEY, "example_user")
    # Keys never end up in the settings table.
    rows = conn.execute("SELECT setting_value FROM app_settings").fetchall()
    assert all(KEY not in r[0] for r in rows)
    assert isinstance(conn, sqlite3.Connection)


def test_key_file_reads_and_writes_from_many_threads_never_raise():
    """Without a keyring, a read must not hold the file open while another thread's
    os.replace swaps it (a PermissionError on Windows)."""
    import threading

    store = SecretStore(backend=None)
    store.set("me", "MAL_CLIENT_ID", "start")
    errors: list[BaseException] = []
    for _round in range(10):

        def writer(n):
            try:
                for i in range(20):
                    store.set("me", "MAL_CLIENT_ID", f"w{n}-{i}")
            except BaseException as exc:
                errors.append(exc)

        def reader():
            try:
                for _ in range(40):
                    assert store.get_with_source("me", "MAL_CLIENT_ID")[0]
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(2)]
        threads += [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        store.set("me", "MAL_CLIENT_ID", "last")
        assert store.get_with_source("me", "MAL_CLIENT_ID") == ("last", "file")


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27): the key file across processes
# ---------------------------------------------------------------------------


def test_a_failed_write_leaves_no_temporary_file(monkeypatch):
    store = SecretStore(backend=None)
    store.set("me", "MAL_CLIENT_ID", "fake-mal-id")

    root = profiles.profiles_dir()

    def refuse(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", refuse)
        with pytest.raises(OSError):
            store.set("me", "LASTFM_API_KEY", KEY)
    leftovers = [p.name for p in root.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert store.get("me", "MAL_CLIENT_ID") == "fake-mal-id"


def test_the_temporary_file_name_is_never_shared():
    """Two writers (the app and the CLI) both wrote me.keys.tmp: one could replace the key
    file with the other's half-written copy, or fail because the name was in use."""
    root = profiles.profiles_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / "me.keys.tmp").mkdir()  # in the way of the old fixed name
    store = SecretStore(backend=None)
    store.set("me", "MAL_CLIENT_ID", "fake-mal-id")
    assert store.get("me", "MAL_CLIENT_ID") == "fake-mal-id"


def test_another_process_waits_for_the_key_file_lock():
    import subprocess
    import sys
    from pathlib import Path

    root = profiles.profiles_dir()
    store = SecretStore(root=root, backend=None)
    store.set("me", "MAL_CLIENT_ID", "fake-mal-id")
    repo = str(Path(__file__).resolve().parent.parent)
    script = (
        f"import sys\nsys.path.insert(0, {repo!r})\nfrom pathlib import Path\n"
        "from taste.secrets_store import SecretStore\n"
        "print('ready', flush=True)\n"
        f"SecretStore(root=Path({str(root)!r}), backend=None)"
        ".set('me', 'LASTFM_API_KEY', 'fake-from-the-other-process')\n"
    )
    with store._locked("me"):
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", script], stdout=subprocess.PIPE, text=True
        )
        # Imports done (a slow start no longer passes for waiting on the lock), then a
        # second to reach the write, which must still be waiting.
        assert child.stdout.readline().strip() == "ready"
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=1)
        store.set("me", "TMDB_READ_TOKEN", "fake-tmdb-token")  # the holder can still write
    assert child.wait(timeout=60) == 0
    child.stdout.close()
    assert store.get("me", "MAL_CLIENT_ID") == "fake-mal-id"
    assert store.get("me", "TMDB_READ_TOKEN") == "fake-tmdb-token"
    assert store.get("me", "LASTFM_API_KEY") == "fake-from-the-other-process"


def test_deleting_a_profile_removes_its_lock_file():
    store = SecretStore(backend=None)
    store.set("me", "MAL_CLIENT_ID", "fake-mal-id")
    store.delete_all("me")
    assert not [p for p in profiles.profiles_dir().iterdir() if p.name.startswith("me.")]


def test_waiting_on_one_profiles_key_file_never_holds_up_another():
    """One lock for every profile made a 30 s wait on one key file stall the others."""
    import threading
    import time

    store = SecretStore(backend=None)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with store._locked("me"):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    try:
        started = time.monotonic()
        store.set("other", "MAL_CLIENT_ID", "fake-other-id")
        assert time.monotonic() - started < 2
        assert store.get("other", "MAL_CLIENT_ID") == "fake-other-id"
    finally:
        release.set()
        holder.join(5)


def test_a_plain_copy_goes_once_the_credential_store_has_the_key():
    profiles.create("me")
    key_file = profiles.profiles_dir() / "me.keys.json"
    SecretStore(backend=None).set("me", "LASTFM_API_KEY", KEY)
    SecretStore(backend=None).set("me", "MAL_CLIENT_ID", "fake-mal-id")
    ring = FakeKeyring()
    store = SecretStore(backend=ring)
    store.set("me", "LASTFM_API_KEY", KEY)  # saved again, now in the store
    assert KEY not in key_file.read_text(encoding="utf-8")
    # A key put in the store some other way: reading it clears the plain copy too.
    ring.saved[("taste-engine", "me:MAL_CLIENT_ID")] = "fake-mal-id"
    assert store.get_with_source("me", "MAL_CLIENT_ID") == ("fake-mal-id", "keyring")
    assert not key_file.exists()  # its last name went, so the file did


def test_a_damaged_plain_file_never_undoes_a_save_to_the_store():
    profiles.create("me")
    (profiles.profiles_dir() / "me.keys.json").write_text("not json", encoding="utf-8")
    ring = FakeKeyring()
    SecretStore(backend=ring).set("me", "LASTFM_API_KEY", KEY)
    assert ring.saved == {("taste-engine", "me:LASTFM_API_KEY"): KEY}
