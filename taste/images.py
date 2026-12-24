"""Image cache for posters and covers.

Images download the first time they're shown and are kept in
<data folder>/cache/images. Image URLs on these CDNs never change, so a cached
file never needs refreshing.

Rules:
- Only https URLs on the known image hosts (ALLOWED_HOSTS) are fetched. One redirect
  is followed, and only to https on the same host, so a redirect can't lead somewhere
  else.
- Each file is capped at MAX_FILE_BYTES and must say it's a JPEG, PNG, WebP, or GIF.
  Other image types (SVG above all, which is markup) are refused, and so is a body
  that is markup whatever it says it is.
- The whole cache is capped (300 MB by default). When it's over, the least
  recently used files go first. Reading a cached file counts as using it.

No Qt here: the desktop app calls this from worker threads (taste/desktop/art.py).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from taste.config import data_dir
from taste.http_client import load_requests, request_errors

# Real Last.fm responses put covers on lastfm-img.freetls.fastly.net; the other
# Last.fm host is kept in case it serves them too. Deezer is the artist photo fallback.
# Book covers come from Hardcover (originals on assets., resized copies on
# production-img.) and film and TV posters from TMDB.
ALLOWED_HOSTS = frozenset(
    {
        "cdn.myanimelist.net",
        "lastfm-img.freetls.fastly.net",
        "lastfm.freetls.fastly.net",
        "cdn-images.dzcdn.net",
        "assets.hardcover.app",
        "production-img.hardcover.app",
        "image.tmdb.org",
    }
)
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
# The picture formats the app draws. "image/jpg" isn't standard, but some servers send it.
# Older servers still send image/pjpeg and image/x-png for the same formats.
CONTENT_TYPES = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/pjpeg",
        "image/png",
        "image/x-png",
        "image/webp",
        "image/gif",
    }
)
REDIRECTS = {301, 302, 303, 307, 308}
# 300 MB since 2.1: a full library is about 1,400 posters and covers plus albums, artists,
# and suggestions, and Hardcover covers can be full-size: 100 MB risked walls re-downloading.
MAX_CACHE_BYTES = 300 * 1024 * 1024
MAX_FILE_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = (5, 10)  # connect, read: short, so quitting the app never waits long
# A timeout or a server error is usually passing: tried again after this long. A 404, a
# file that isn't an image, or one over the cap stays failed for the session.
RETRY_TRANSIENT_SECONDS = 600
TRANSIENT_STATUSES = {429, 500, 502, 503, 504}
PARTIAL = ".part"
# How long a second request for a picture already downloading waits for the first one.
# Longer than a slow download takes (two hops of the timeouts above, with room to spare).
SHARED_WAIT_SECONDS = 60.0


def default_root() -> Path:
    return data_dir() / "cache" / "images"


def allowed(url: str | None) -> bool:
    """True for an https URL on one of the known image hosts, and nothing else."""
    if not url or not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_HOSTS
        and parts.username is None
        and port in (None, 443)
    )


def file_name(url: str) -> str:
    """A stable file name for a URL: a hash plus the image's extension."""
    ext = Path(urlsplit(url).path).suffix.lower()
    if ext not in EXTENSIONS:
        ext = ".img"
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ext


def looks_like_markup(data: bytes) -> bool:
    """True for a body that starts like XML or HTML (an SVG sent as a PNG, say). No JPEG,
    PNG, WebP, or GIF starts with '<'."""
    return data.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] == b"<"


class TransientError(ValueError):
    """A server error or rate limit: worth asking again later."""


class ImageCache:
    """Disk cache shared by every profile. Safe to call from several threads."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        max_bytes: int = MAX_CACHE_BYTES,
        session: Any = None,
        clock: Any = time.monotonic,
    ) -> None:
        self.root = root or default_root()
        self.max_bytes = max_bytes
        # A session made here is closed here (close); one passed in belongs to the caller.
        self._owns_session = session is None
        self.session = session if session is not None else load_requests().Session()
        self.clock = clock
        self._lock = threading.Lock()  # the files on disk and their running total
        # The bookkeeping below is read and changed from several download threads and the
        # UI thread at once, so it has a lock of its own (quick, never held over a download).
        self._state = threading.Lock()
        # URLs that failed: when to try again (None: not this session).
        self._failed: dict[str, float | None] = {}
        # URLs being downloaded right now. One poster shown at two sizes is two jobs, and
        # both used to download it; the second now waits for the first one's file.
        self._inflight: dict[str, threading.Event] = {}
        self._responses: set[Any] = set()  # downloads under way, so close can cut them off
        self._closed = False
        # Bytes on disk: counted once, then kept up to date, so storing an image doesn't
        # list the whole folder unless the cache may be over its cap.
        self._total: int | None = None

    def path_for(self, url: str) -> Path:
        return self.root / file_name(url)

    def cached(self, url: str) -> Path | None:
        """The cached file for a URL, marked as just used, or None."""
        if not allowed(url):
            return None
        path = self.path_for(url)
        try:
            os.utime(path)  # least recently used is judged by modification time
        except OSError:
            return None
        return path

    def get(self, url: str, retry: bool = False) -> Path | None:
        """The cached file, downloading it first if needed. None if it can't be had.

        A URL that failed is skipped for the rest of the session, unless `retry` (Rev's
        Rebuild: a cover that failed once used to stay a placeholder until a restart)."""
        if not allowed(url):
            return None
        with self._state:
            if self._still_failed(url) and not retry:
                return None
            self._failed.pop(url, None)
        path = self.cached(url)
        if path is not None or self._closed:  # closed: what's on disk, nothing new
            return path
        with self._state:
            running = self._inflight.get(url)
            if running is None:
                mine = self._inflight[url] = threading.Event()
        if running is not None:
            # Another thread is downloading this picture: its file serves this one too.
            running.wait(SHARED_WAIT_SECONDS)
            return self.cached(url)
        try:
            return self._fetch(url)
        except Exception:
            if self._closed:
                return None  # cut off by close (the app quitting): not a bug
            raise
        finally:
            with self._state:
                self._inflight.pop(url, None)
            mine.set()

    def _fetch(self, url: str) -> Path | None:
        try:
            data = self._download(url)
        except (*request_errors(), ValueError, OSError) as exc:
            if self._closed:
                return None
            # The message isn't kept: nothing here is worth more than "no picture".
            passing = isinstance(exc, (*request_errors(), TransientError))
            with self._state:
                self._failed[url] = self.clock() + RETRY_TRANSIENT_SECONDS if passing else None
            return None
        return self._store(url, data)

    def failed_for_good(self, url: str) -> bool:
        """A 404, a file that isn't an image, or one over the cap: not worth asking again
        this session (a timeout or a server error is)."""
        with self._state:
            return url in self._failed and self._failed[url] is None

    def _still_failed(self, url: str) -> bool:
        """Called with `_state` held."""
        if url not in self._failed:
            return False
        retry_at = self._failed[url]
        return retry_at is None or self.clock() < retry_at

    def _download(self, url: str, hops: int = 1) -> bytes:
        response = self.session.get(
            url, timeout=TIMEOUT_SECONDS, stream=True, allow_redirects=False
        )
        with self._state:
            self._responses.add(response)
        if self._closed:  # closed while this one connected: close cut off the others
            response.close()
        try:
            if response.status_code in REDIRECTS and hops > 0:
                # Last.fm answers some .png covers with a 301 to the same picture as
                # .gif. Follow one hop, and only on the same allowed host.
                location = response.headers.get("Location") or ""
                target = urljoin(url, location) if location else url
                same_host = urlsplit(target).hostname == urlsplit(url).hostname
                if target != url and allowed(target) and same_host:
                    return self._download(target, hops - 1)
            if response.status_code in TRANSIENT_STATUSES:
                raise TransientError(f"HTTP {response.status_code}")
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            kind = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind not in CONTENT_TYPES:
                raise ValueError("not a picture format the app draws")
            chunks, size = [], 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise ValueError("image too large")
                chunks.append(chunk)
            if size == 0:
                raise ValueError("empty image")
            data = b"".join(chunks)
            if looks_like_markup(data):
                raise ValueError("markup, not a picture")
            return data
        finally:
            with self._state:
                self._responses.discard(response)
            response.close()

    def _store(self, url: str, data: bytes) -> Path | None:
        path = self.path_for(url)
        if self._closed:
            return None  # the app is quitting: nothing more goes to the disk
        with self._lock:
            # The same picture can be fetched twice at once (one poster at two sizes).
            # The first copy wins: on Windows the second can't replace it while it's
            # open for decoding, and there's no need to.
            if path.exists():
                return path
            self.root.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + f".{threading.get_ident()}{PARTIAL}")
            try:
                partial.write_bytes(data)
                os.replace(partial, path)  # readers never see a half-written file
            except OSError:
                partial.unlink(missing_ok=True)
                return path if path.exists() else None
            if self._total is not None:
                self._total += len(data)
            if self._total is None or self._total > self.max_bytes:
                self._evict(keep=path)
        return path

    def size(self) -> int:
        total = 0
        for f in self._files():
            with contextlib.suppress(OSError):  # evicted by a download while counted
                total += f.stat().st_size
        return total

    def clear(self) -> None:
        """Delete every cached picture. They download again when next shown."""
        with self._lock:
            for f in self._files():
                with contextlib.suppress(OSError):  # in use elsewhere: it goes next time
                    f.unlink()
            self._total = None

    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return [f for f in self.root.iterdir() if f.is_file() and not f.name.endswith(PARTIAL)]

    def _evict(self, keep: Path) -> None:
        """Delete least recently used files until the cache fits. Never the one just added."""
        entries = []
        for f in self._files():
            try:
                stat = f.stat()
            except OSError:
                continue
            entries.append((stat.st_mtime, f, stat.st_size))
        total = sum(size for _, _, size in entries)
        for _, f, size in sorted(entries, key=lambda e: e[0]):
            if total <= self.max_bytes:
                break
            if f == keep:
                continue
            try:
                f.unlink()
                total -= size
            except OSError:
                pass  # in use elsewhere; try again next time
        self._total = total

    def clear_failures(self) -> None:
        with self._state:
            self._failed.clear()

    def close(self) -> None:
        """For the app closing: no new downloads, the ones under way are cut off (a stalled
        one could hold the exit up for its whole timeout), and a session made here is
        closed. A closed cache still finds pictures already on disk."""
        with self._state:
            self._closed = True
            running = list(self._responses)
        for response in running:
            with contextlib.suppress(Exception):  # another thread may be closing it too
                response.close()
        if self._owns_session:
            with contextlib.suppress(Exception):
                self.session.close()
