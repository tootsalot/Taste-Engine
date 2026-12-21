"""Image cache: known hosts only, download once, size caps, LRU eviction, background loading."""

import os
import threading
import time

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QPixmapCache

from taste import images
from taste.config import data_dir
from taste.desktop.art import ArtLoader, ArtTile, decode
from tests.conftest import runs_without_requests
from tests.fake_images import GIF_BYTES, FakeImageSession, image_bytes

POSTER = "https://cdn.myanimelist.net/images/anime/1/101.jpg"
WEBP = "https://cdn.myanimelist.net/images/anime/2/202.webp"
COVER = "https://lastfm.freetls.fastly.net/i/u/300x300/cover.png"


@pytest.fixture(autouse=True)
def empty_memory_cache():
    QPixmapCache.clear()  # it's process-wide; each test starts with nothing decoded
    yield
    QPixmapCache.clear()


@pytest.fixture
def session():
    s = FakeImageSession()
    s.add(POSTER, image_bytes(fmt="JPEG"), "image/jpeg")
    s.add(COVER, image_bytes(30, 30), "image/png")
    return s


@pytest.fixture
def cache(tmp_path, session):
    return images.ImageCache(tmp_path / "images", session=session)


def set_last_used(path, seconds_ago):
    stamp = time.time() - seconds_ago
    os.utime(path, (stamp, stamp))


# ---------------------------------------------------------------------------
# The cache
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        POSTER,
        COVER,
        "https://cdn.myanimelist.net:443/images/x.jpg",
        # The host real Last.fm responses use for covers (seen in a live check).
        "https://lastfm-img.freetls.fastly.net/i/u/300x300/0123456789abcdef.jpg",
        "https://cdn-images.dzcdn.net/images/artist/0123abcd/500x500-000000-80-0-0.jpg",  # Deezer
    ],
)
def test_known_image_hosts_are_allowed(url):
    assert images.allowed(url)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://cdn.myanimelist.net/images/anime/1/101.jpg",  # not https
        "https://myanimelist.net/images/anime/1/101.jpg",
        "https://cdn.myanimelist.net.example.com/x.jpg",
        "https://example.com/cdn.myanimelist.net/x.jpg",
        "https://user@cdn.myanimelist.net/x.jpg",
        "https://cdn.myanimelist.net:8443/x.jpg",
        "file:///C:/Windows/win.ini",
        "https://lastfm.freetls.fastly.net:notaport/x.png",
        "https://lastfm-img.freetls.fastly.net.example.com/x.png",
        "https://lastfm-img2.freetls.fastly.net/x.png",
    ],
)
def test_everything_else_is_refused(url, cache, session):
    assert not images.allowed(url)
    assert cache.get(url) is None
    assert session.calls == []


def test_downloads_once_then_reuses(cache, session):
    path = cache.get(POSTER)
    assert path is not None and path.suffix == ".jpg"
    assert path.read_bytes() == session.files[POSTER][2]
    assert session.calls == [{"url": POSTER, "allow_redirects": False, "stream": True}]
    assert cache.get(POSTER) == path
    assert cache.cached(POSTER) == path
    assert len(session.calls) == 1  # no second download


def test_default_location_is_in_the_data_folder():
    assert images.default_root() == data_dir() / "cache" / "images"
    assert "taste-data" in str(images.default_root())  # the test data folder, not real data


@pytest.mark.parametrize(
    "status, content_type, body",
    [
        (404, "text/html", b"not found"),
        (302, "image/jpeg", b""),  # a redirect with nowhere to go
        (200, "text/html", b"<html>"),
        (200, "image/png", b""),
    ],
)
def test_bad_responses_are_not_cached(cache, session, status, content_type, body):
    session.files[POSTER] = (status, content_type, body)
    assert cache.get(POSTER) is None
    assert cache.get(POSTER) is None
    assert len(session.calls) == 1  # failures aren't retried in the same session
    assert cache.size() == 0
    cache.clear_failures()
    session.add(POSTER, image_bytes(), "image/jpeg")
    assert cache.get(POSTER) is not None


def test_a_timeout_or_server_error_is_tried_again_after_a_while(tmp_path, session):
    """A brief hiccup used to leave a picture a placeholder until the app restarted."""
    now = [1000.0]
    cache = images.ImageCache(tmp_path / "images", session=session, clock=lambda: now[0])
    session.files[POSTER] = (503, "text/html", b"busy")
    session.files[COVER] = (404, "text/html", b"not found")
    assert cache.get(POSTER) is None and cache.get(COVER) is None
    session.add(POSTER, image_bytes(), "image/jpeg")
    session.add(COVER, image_bytes(), "image/png")
    assert cache.get(POSTER) is None  # not straight away
    now[0] += images.RETRY_TRANSIENT_SECONDS
    assert cache.get(POSTER) is not None  # the server error was passing
    assert cache.get(COVER) is None  # a 404 stays failed for the session
    assert [c["url"] for c in session.calls].count(COVER) == 1


def test_the_loader_tries_a_failed_picture_again_after_a_while(qapp, tmp_path, session):
    now = [1000.0]
    loader = ArtLoader(images.ImageCache(tmp_path / "images", session=session))
    loader.clock = lambda: now[0]
    size = QSize(40, 60)
    key = "https://cdn.myanimelist.net/images/anime/1/9.jpg"
    loader.failed[f"{key}@40x60"] = now[0]
    assert loader.pixmap(key, size) is None and loader.is_idle()  # remembered: not asked
    now[0] += images.RETRY_TRANSIENT_SECONDS
    loader.pixmap(key, size)
    assert not loader.is_idle()  # asked again
    loader.shutdown()
    # One the cache knows is gone for good (a 404) isn't asked again this session.
    gone = "https://cdn.myanimelist.net/images/anime/1/8.jpg"
    loader.cache._failed[gone] = None
    loader.failed[f"{gone}@40x60"] = now[0]
    now[0] += images.RETRY_TRANSIENT_SECONDS
    loader.pending.clear()
    assert loader.pixmap(gone, size) is None and f"{gone}@40x60" not in loader.pending


def test_retry_asks_again_for_a_picture_that_failed(cache, session):
    session.files[POSTER] = (404, "text/html", b"not found")
    assert cache.get(POSTER) is None
    session.add(POSTER, image_bytes(), "image/jpeg")
    assert cache.get(POSTER) is None and len(session.calls) == 1  # still marked as failed
    assert cache.get(POSTER, retry=True) is not None and len(session.calls) == 2
    assert cache.get(COVER, retry=True) is not None  # a URL that never failed: as usual


GIF_COVER = "https://lastfm-img.freetls.fastly.net/i/u/300x300/0123456789abcdef.gif"
PNG_COVER = "https://lastfm-img.freetls.fastly.net/i/u/300x300/0123456789abcdef.png"


def test_a_redirect_on_the_same_host_is_followed_once(cache, session):
    # Last.fm answers some .png covers with a 301 to the same picture as .gif.
    session.redirect(PNG_COVER, GIF_COVER)
    session.add(GIF_COVER, GIF_BYTES, "image/gif")
    path = cache.get(PNG_COVER)
    assert path is not None and path == cache.path_for(PNG_COVER)  # found by the URL asked for
    assert session.urls() == [PNG_COVER, GIF_COVER]
    assert all(not c["allow_redirects"] for c in session.calls)  # never left to requests
    image = decode(str(path), QSize(30, 30))  # GIF bytes in a .png-named file still decode
    assert not image.isNull()


def test_relative_redirects_resolve_on_the_same_host(cache, session):
    session.redirect(PNG_COVER, "/i/u/300x300/0123456789abcdef.gif")
    session.add(GIF_COVER, GIF_BYTES, "image/gif")
    assert cache.get(PNG_COVER) is not None


@pytest.mark.parametrize(
    "location",
    [
        "https://example.com/x.gif",  # another host
        "https://cdn.myanimelist.net/images/x.jpg",  # allowed, but not the same host
        "http://lastfm-img.freetls.fastly.net/i/u/300x300/0123456789abcdef.gif",  # not https
    ],
)
def test_redirects_off_the_host_are_refused(cache, session, location):
    session.redirect(PNG_COVER, location)
    session.add(location, image_bytes(), "image/png")
    assert cache.get(PNG_COVER) is None
    assert session.urls() == [PNG_COVER]


def test_only_one_redirect_is_followed(cache, session):
    session.redirect(PNG_COVER, GIF_COVER)
    session.redirect(GIF_COVER, PNG_COVER)  # a loop
    assert cache.get(PNG_COVER) is None
    assert session.urls() == [PNG_COVER, GIF_COVER]


def test_oversized_images_are_refused(cache, session, monkeypatch):
    monkeypatch.setattr(images, "MAX_FILE_BYTES", 100)
    session.add(POSTER, b"x" * 101, "image/jpeg")
    assert cache.get(POSTER) is None
    assert cache.size() == 0


def test_least_recently_used_go_first_when_over_the_cap(tmp_path):
    session = FakeImageSession()
    urls = [f"https://cdn.myanimelist.net/images/anime/1/{i}.jpg" for i in range(4)]
    for url in urls:
        session.add(url, b"x" * 100, "image/jpeg")
    cache = images.ImageCache(tmp_path / "images", max_bytes=300, session=session)
    paths = [cache.get(u) for u in urls[:3]]
    set_last_used(paths[0], 300)
    set_last_used(paths[1], 200)
    set_last_used(paths[2], 100)
    cache.cached(urls[0])  # looking at the oldest makes it the newest

    cache.get(urls[3])  # 400 bytes > 300: one file has to go
    assert not paths[1].exists()  # least recently used
    assert paths[0].exists() and paths[2].exists() and cache.path_for(urls[3]).exists()
    assert cache.size() == 300


def test_storing_under_the_cap_skips_the_folder_scan(tmp_path, monkeypatch):
    session = FakeImageSession()
    urls = [f"https://cdn.myanimelist.net/images/anime/1/{i}.jpg" for i in range(4)]
    for url in urls:
        session.add(url, b"x" * 100, "image/jpeg")
    cache = images.ImageCache(tmp_path / "images", max_bytes=300, session=session)
    scans = []
    evict = cache._evict
    monkeypatch.setattr(cache, "_evict", lambda keep: (scans.append(keep), evict(keep)))
    for url in urls[:3]:
        cache.get(url)
    assert len(scans) == 1  # the first store counts the folder; the next two don't
    cache.get(urls[3])  # 400 bytes > 300: now it has to look
    assert len(scans) == 2 and cache.size() == 300


def test_file_names_are_hashes_with_the_image_extension():
    assert images.file_name(WEBP).endswith(".webp")
    assert images.file_name("https://cdn.myanimelist.net/x").endswith(".img")
    assert images.file_name(POSTER) != images.file_name(COVER)
    assert "/" not in images.file_name(POSTER) and ".." not in images.file_name(POSTER)


# ---------------------------------------------------------------------------
# Loading on screen
# ---------------------------------------------------------------------------


def test_tile_loads_its_picture_in_the_background(qtbot, cache):
    loader = ArtLoader(cache)
    tile = ArtTile(loader, QSize(60, 90))
    qtbot.addWidget(tile)
    tile.set_art(POSTER, "Example Drama A")
    assert not tile.has_picture()  # placeholder first
    qtbot.waitUntil(tile.has_picture, timeout=5000)
    assert tile.grab().size() == QSize(60, 90)
    loader.shutdown()


def test_webp_posters_decode(qtbot, tmp_path):
    session = FakeImageSession()
    session.add(WEBP, image_bytes(225, 320, fmt="WEBP"), "image/webp")
    loader = ArtLoader(images.ImageCache(tmp_path / "images", session=session))
    tile = ArtTile(loader, QSize(75, 106))
    qtbot.addWidget(tile)
    tile.set_art(WEBP, "Example WebP Show")
    qtbot.waitUntil(tile.has_picture, timeout=5000)
    loader.shutdown()


def test_images_are_decoded_at_display_size(tmp_path):
    path = tmp_path / "big.png"
    path.write_bytes(image_bytes(600, 900))
    image = decode(str(path), QSize(100, 150))
    assert (image.width(), image.height()) == (100, 150)
    small = decode(str(path), QSize(1200, 1800))  # never scaled up
    assert (small.width(), small.height()) == (600, 900)


def test_unknown_hosts_keep_the_placeholder(qtbot, cache, session):
    loader = ArtLoader(cache)
    tile = ArtTile(loader, QSize(60, 60))
    qtbot.addWidget(tile)
    tile.set_art("https://example.com/x.png", "Example")
    assert loader.is_idle() and not tile.has_picture()
    assert tile.letter == "E"
    assert session.calls == []


def test_missing_picture_keeps_the_placeholder_and_is_not_retried(qtbot, cache, session):
    loader = ArtLoader(cache)
    tile = ArtTile(loader, QSize(60, 60))
    qtbot.addWidget(tile)
    url = "https://lastfm.freetls.fastly.net/i/u/300x300/missing.png"
    tile.set_art(url, "Missing")
    qtbot.waitUntil(loader.is_idle, timeout=5000)
    assert not tile.has_picture()
    tile.set_art(url, "Missing")
    assert loader.is_idle()
    assert session.urls() == [url]


def test_a_tile_falls_back_when_its_picture_cant_be_had(qtbot, cache, session):
    # Some Last.fm covers are animated GIFs over the size cap; the artist photo stands in.
    loader = ArtLoader(cache)
    tile = ArtTile(loader, QSize(60, 60))
    qtbot.addWidget(tile)
    missing = "https://lastfm-img.freetls.fastly.net/i/u/300x300/missing.png"
    photo = "https://cdn-images.dzcdn.net/images/artist/abc/250x250-000000-80-0-0.jpg"
    session.add(photo, image_bytes(fmt="JPEG"), "image/jpeg")
    tile.set_art(missing, "Example Artist", fallback=photo)
    qtbot.waitUntil(tile.has_picture, timeout=5000)
    assert session.urls() == [missing, photo]
    loader.shutdown()


def test_slow_downloads_never_block_the_ui_thread(qtbot, cache, session):
    session.gate = threading.Event()  # every download hangs until released
    loader = ArtLoader(cache)
    tiles = []
    started = time.perf_counter()
    for url in (POSTER, COVER):
        tile = ArtTile(loader, QSize(60, 60))
        qtbot.addWidget(tile)
        tile.set_art(url, "Example")
        tiles.append(tile)
    assert time.perf_counter() - started < 0.5  # returned right away, nothing waited
    assert not any(t.has_picture() for t in tiles)
    session.gate.set()
    qtbot.waitUntil(lambda: all(t.has_picture() for t in tiles), timeout=5000)
    loader.shutdown()


def test_two_tiles_share_one_download(qtbot, cache, session):
    loader = ArtLoader(cache)
    a, b = ArtTile(loader, QSize(60, 90)), ArtTile(loader, QSize(60, 90))
    for tile in (a, b):
        qtbot.addWidget(tile)
        tile.set_art(POSTER, "Example")
    qtbot.waitUntil(lambda: a.has_picture() and b.has_picture(), timeout=5000)
    assert session.urls() == [POSTER]
    loader.shutdown()


def test_the_same_picture_stored_twice_keeps_the_first(cache, session, monkeypatch):
    """Two threads can fetch one picture at once (a poster at two sizes). On Windows the
    second rename failed while the first copy was open; now the first copy wins."""
    first = cache.get(POSTER)
    handle = first.open("rb")  # held open, like a decode in progress
    try:
        assert cache._store(POSTER, b"a second download") == first
    finally:
        handle.close()
    assert first.read_bytes() == session.files[POSTER][2]
    assert not list(first.parent.glob("*.part"))

    def refuse(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr("taste.images.os.replace", refuse)
    assert cache._store(COVER, b"x") is None  # no picture, no traceback
    assert not list(first.parent.glob("*.part"))


def test_a_scaled_display_gets_a_picture_with_enough_pixels(qtbot, tmp_path, monkeypatch):
    """A tile asked for its picture at its own size in every case. On a display scaled
    to 150% those pixels were stretched over 1.5 times as many, and posters looked soft."""
    session = FakeImageSession()
    session.add(POSTER, image_bytes(600, 900, fmt="JPEG"), "image/jpeg")
    loader = ArtLoader(images.ImageCache(tmp_path / "images", session=session))
    monkeypatch.setattr(ArtTile, "devicePixelRatioF", lambda self: 1.5)
    tile = ArtTile(loader, QSize(100, 150))
    qtbot.addWidget(tile)
    tile.set_art(POSTER, "Example Drama A")
    qtbot.waitUntil(tile.has_picture, timeout=5000)
    assert (tile._pixmap.width(), tile._pixmap.height()) == (150, 225)
    assert tile.size() == QSize(100, 150)  # the tile itself is no bigger
    # Moved to a display at 200%: the next paint asks again, for that many pixels.
    monkeypatch.setattr(ArtTile, "devicePixelRatioF", lambda self: 2.0)
    tile.grab()  # a paint, the same on every platform
    qtbot.waitUntil(lambda: tile._pixmap.width() == 200, timeout=5000)
    loader.shutdown()


def test_image_cache_with_a_fake_session_does_not_import_requests():
    runs_without_requests(
        "from taste import images\n"
        "cache = images.ImageCache(session=object())\n"
        "assert cache.session is not None\n"
    )


def test_a_requests_timeout_is_a_passing_failure(tmp_path):
    import requests

    class Slow:
        def get(self, url, **kwargs):
            raise requests.Timeout("slow")

    cache = images.ImageCache(tmp_path / "images", session=Slow())
    assert cache.get(POSTER) is None
    assert not cache.failed_for_good(POSTER)  # a timeout is tried again later


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27): only the picture formats the app draws
# ---------------------------------------------------------------------------

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'


@pytest.mark.parametrize(
    "content_type, body",
    [
        ("image/svg+xml", SVG),
        ("image/svg+xml; charset=utf-8", SVG),
        ("image/x-icon", b"\x00\x00\x01\x00example"),
        ("image/png", SVG),  # says PNG, but it's markup
        ("image/jpeg", b"  \n<?xml version='1.0'?><svg/>"),
        ("image/png", b"\xef\xbb\xbf<svg/>"),
    ],
)
def test_only_raster_pictures_are_kept(tmp_path, content_type, body):
    session = FakeImageSession()
    session.add(POSTER, body, content_type)
    cache = images.ImageCache(tmp_path / "images", session=session)
    assert cache.get(POSTER) is None
    assert cache.failed_for_good(POSTER)
    assert not list((tmp_path / "images").glob("*")) if (tmp_path / "images").exists() else True


def test_a_content_type_with_parameters_still_counts(tmp_path):
    session = FakeImageSession()
    session.add(POSTER, image_bytes(fmt="JPEG"), "image/jpeg; charset=binary")
    cache = images.ImageCache(tmp_path / "images", session=session)
    assert cache.get(POSTER) is not None


@pytest.mark.parametrize("content_type, fmt", [("image/pjpeg", "JPEG"), ("image/x-png", "PNG")])
def test_older_names_for_jpeg_and_png_still_count(tmp_path, content_type, fmt):
    session = FakeImageSession()
    session.add(POSTER, image_bytes(fmt=fmt), content_type)
    cache = images.ImageCache(tmp_path / "images", session=session)
    assert cache.get(POSTER) is not None


def test_one_picture_at_two_sizes_downloads_once(qtbot, cache, session):
    """Each size is its own job: both used to download the same file at the same time."""
    session.gate = threading.Event()  # both jobs start before either download ends
    loader = ArtLoader(cache)
    small, large = ArtTile(loader, QSize(40, 60)), ArtTile(loader, QSize(80, 120))
    for tile in (small, large):
        qtbot.addWidget(tile)
        tile.set_art(POSTER, "Example")
    qtbot.waitUntil(lambda: len(session.urls()) == 1, timeout=5000)
    qtbot.wait(100)  # the second job has had time to ask too
    session.gate.set()
    qtbot.waitUntil(lambda: small.has_picture() and large.has_picture(), timeout=5000)
    assert session.urls() == [POSTER]
    loader.shutdown()


def test_failures_are_remembered_safely_from_many_threads(cache, session):
    """The failed list was changed from download threads and the UI thread at once."""
    missing = [f"https://cdn.myanimelist.net/images/anime/9/{n}.jpg" for n in range(40)]
    errors = []

    def fetch():
        try:
            for url in missing:
                cache.get(url)
        except Exception as exc:  # any error here is the bug
            errors.append(exc)

    def forget():
        try:
            for _ in range(200):
                cache.clear_failures()
                cache.failed_for_good(missing[0])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=fetch) for _ in range(4)]
    threads.append(threading.Thread(target=forget))
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == []


def test_a_closed_cache_downloads_nothing_and_keeps_what_is_on_disk(cache, session):
    assert cache.get(POSTER) is not None
    cache.close()
    assert cache.get(COVER) is None  # the app is quitting: nothing new
    assert session.urls() == [POSTER]
    assert cache.get(POSTER) is not None  # already on disk: still found


def test_closing_cuts_off_a_download_under_way(cache, session):
    """Shutdown waited at most 3 s for a download that could block for its whole timeout."""
    session.gate = threading.Event()
    got = []
    worker = threading.Thread(target=lambda: got.append(cache.get(POSTER)))
    worker.start()
    deadline = time.monotonic() + 5
    while not session.urls() and time.monotonic() < deadline:
        time.sleep(0.01)
    cache.close()
    session.gate.set()
    worker.join(5)
    assert got == [None]
    assert not cache.path_for(POSTER).exists()  # nothing written while quitting


def test_closing_closes_only_a_session_the_cache_made(tmp_path, session):
    closed = []
    session.close = lambda: closed.append(True)
    images.ImageCache(tmp_path / "a", session=session).close()
    assert closed == []  # the caller's session stays theirs
