"""Posters and covers on screen, loaded off the UI thread.

ArtLoader downloads (through taste.images.ImageCache) and decodes each image at
the size it's shown, on a small thread pool. The UI thread only turns the
finished QImage into a QPixmap. Decoded pixmaps are kept in QPixmapCache,
capped at 64 MB (more on a scaled display, where each picture has more pixels).

ArtTile is the widget: a rounded box that shows a placeholder (the title's
first letter) until its picture arrives, and keeps it if the picture can't be had.
"""

from __future__ import annotations

import contextlib
import time
import traceback
import weakref

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPixmapCache,
)
from PySide6.QtWidgets import QSizePolicy, QWidget
from shiboken6 import isValid

from taste import images
from taste.desktop import motion, theme
from taste.desktop.widgets import plain_tip

MEMORY_CACHE_KB = 64 * 1024  # room for every For You list's pictures at once
THREADS = 4
RESIZE_SETTLE_MS = 150
CACHED_MS = 120  # a picture slower than this was downloaded, not read from the disk cache


def cache_key(url: str, size: QSize) -> str:
    return f"{url}@{size.width()}x{size.height()}"


def decode(path: str, size: QSize) -> QImage:
    """Decode an image already scaled to cover `size` (cropping happens when painting)."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    # By content, not file name: a .png address can deliver a GIF after a redirect.
    reader.setDecideFormatFromContent(True)
    full = reader.size()
    if full.isValid() and full.width() > 0 and full.height() > 0:
        scale = max(size.width() / full.width(), size.height() / full.height())
        if scale < 1:
            reader.setScaledSize(
                QSize(max(1, round(full.width() * scale)), max(1, round(full.height() * scale)))
            )
    return reader.read()


class _Job(QRunnable):
    def __init__(self, loader: ArtLoader, url: str, size: QSize, key: str) -> None:
        super().__init__()
        self.loader, self.url, self.size, self.key = loader, url, size, key

    def run(self) -> None:
        image = QImage()
        try:
            path = self.loader.cache.get(self.url)
            if path is not None:
                image = decode(str(path), self.size)
        except Exception:
            traceback.print_exc()  # a bug, not a missing picture: keep it visible in a console
        # Signals emitted here are delivered on the UI thread (the loader lives there).
        # The loader can be deleted while a picture decodes (the app closing).
        with contextlib.suppress(RuntimeError):
            self.loader._finished.emit(self.key, image)


class ArtLoader(QObject):
    _finished = Signal(str, QImage)

    def __init__(self, cache: images.ImageCache | None = None) -> None:
        super().__init__()
        self.cache = cache or images.ImageCache()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(THREADS)
        self.pending: set[str] = set()
        # Only the tiles waiting for a picture hear about it. A signal to every tile made
        # each finished picture call every tile in the app (tiles times pictures).
        self.watchers: dict[str, weakref.WeakSet] = {}
        self.failed: dict[str, float] = {}  # cache key -> when it failed
        self.clock = time.monotonic
        # Room for the same number of pictures whatever the display's scale.
        screen = QGuiApplication.primaryScreen()
        ratio = screen.devicePixelRatio() if screen is not None else 1.0
        QPixmapCache.setCacheLimit(round(MEMORY_CACHE_KB * ratio * ratio))
        self._finished.connect(self._on_finished)

    def pixmap(
        self,
        url: str | None,
        size: QSize,
        watcher: ArtTile | None = None,
        network: bool = True,
    ) -> QPixmap | None:
        """The picture if it's ready. Otherwise starts loading it and returns None;
        `watcher` is told when it arrives or fails. `network=False`: only a picture already
        in the disk cache is decoded, nothing is downloaded (For You's lists that are not
        in front are made ready this way: pictures download when someone looks)."""
        if not images.allowed(url):
            return None
        key = cache_key(url, size)
        found = QPixmapCache.find(key)
        if found is not None and not found.isNull():
            return found
        if not network and not self.cache.path_for(url).is_file():
            return None
        failed_at = self.failed.get(key)
        if failed_at is not None and self.clock() - failed_at >= images.RETRY_TRANSIENT_SECONDS:
            if self.cache.failed_for_good(url):
                self.failed[key] = self.clock()  # a 404 or not an image: not this session
            else:
                del self.failed[key]  # a timeout or a server error: worth another try
                failed_at = None
        if key not in self.pending and failed_at is None:
            self.pending.add(key)
            self.pool.start(_Job(self, url, QSize(size), key))
        if watcher is not None and key in self.pending:
            self.watchers.setdefault(key, weakref.WeakSet()).add(watcher)
        return None

    def _on_finished(self, key: str, image: QImage) -> None:
        self.pending.discard(key)
        tiles = [tile for tile in self.watchers.pop(key, ()) if isValid(tile)]
        if image.isNull():
            self.failed[key] = self.clock()
            for tile in tiles:
                tile._on_failed(key)
            return
        QPixmapCache.insert(key, QPixmap.fromImage(image))
        for tile in tiles:
            tile._on_loaded(key)

    def is_idle(self) -> bool:
        return not self.pending

    def clear(self) -> None:
        """Delete the saved pictures and forget which ones failed, so all get a fresh try.
        On a big cache the deletion takes a while: the Settings page runs `cache.clear()` in
        a worker and calls `forget_failures()` when it ends."""
        self.cache.clear()
        self.forget_failures()

    def forget_failures(self) -> None:
        self.cache.clear_failures()
        self.failed.clear()

    def shutdown(self, wait_ms: int = 3000) -> None:
        """Drop queued downloads, cut off the running ones, and give them a moment to end.
        Waiting alone could run out first: a stalled download blocks for its timeout."""
        self.pool.clear()
        self.cache.close()
        self.pool.waitForDone(wait_ms)


class ArtTile(QWidget):
    """A fixed-size rounded picture with a lettered placeholder."""

    def __init__(
        self,
        loader: ArtLoader,
        size: QSize,
        *,
        radius: int = 10,
        accent: str = theme.LILAC,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.loader = loader
        self.art_size = QSize(size)
        self.radius = radius
        self.accent = QColor(accent)
        self.url: str | None = None
        self.fallback: str | None = None
        self.letter = ""
        self._pixmap: QPixmap | None = None
        self._opacity = 1.0  # below 1 while a picture that just arrived fades in
        self._asked_at = 0.0  # when the picture was last asked for
        self._deferred = False  # no download until the tile is shown (set_art eager=False)
        self._ratio = 0.0  # the display scale the current picture was asked for at
        # A sidebar sliding open resizes every tile on every frame. The sharp picture is
        # asked for once the size settles; until then the current one is drawn scaled.
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(RESIZE_SETTLE_MS)
        self._settle.timeout.connect(self._load_at_size)
        self.setFixedSize(size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_art(
        self,
        url: str | None,
        title: str = "",
        fallback: str | None = None,
        eager: bool = True,
    ) -> None:
        """`fallback` is tried when `url` can't be had (missing, refused, too big).
        `eager=False`: a picture already on disk or in memory shows at once, but nothing is
        downloaded until the tile is shown."""
        self.url = url
        self.fallback = fallback
        self._opacity = 1.0
        self._deferred = not eager
        self._asked_at = time.monotonic()
        self.letter = (title.strip()[:1] or "?").upper()
        self.setToolTip(plain_tip(title))
        self._pixmap = self.loader.pixmap(url, self._pixels(), self, network=eager)
        if self._pixmap is None and eager and not self._waiting():
            self._use_fallback()
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        if self._deferred:
            self._deferred = False
            if self.url and self._pixmap is None:
                self._pixmap = self.loader.pixmap(self.url, self._pixels(), self)
            if self._pixmap is None and not self._waiting():
                self._use_fallback()  # no picture of its own, or it can't be had
            self.update()

    def set_size(self, size: QSize) -> None:
        """Show the picture at a new size. The old one is drawn scaled until the new
        one is decoded, so growing a shelf never flashes the placeholder. A size worked
        out before a layout has its width (For You at launch) can be zero or negative;
        it's kept to at least 1 x 1 instead of a Qt warning per tile."""
        size = QSize(max(size.width(), 1), max(size.height(), 1))
        if size == self.art_size:
            return
        self.art_size = QSize(size)
        self.setFixedSize(size)
        if self.url:
            self._settle.start()
        self.update()

    def _pixels(self) -> QSize:
        """The picture's size in screen pixels. A display scaled to 150% has 1.5 times as
        many each way: a picture decoded at the tile's own size was stretched to cover
        them, and every poster looked soft."""
        self._ratio = self.devicePixelRatioF()
        return QSize(
            max(round(self.art_size.width() * self._ratio), 1),
            max(round(self.art_size.height() * self._ratio), 1),
        )

    def _load_at_size(self) -> None:
        if self.url and not self._deferred:
            found = self.loader.pixmap(self.url, self._pixels(), self)
            if found is not None:
                self._pixmap = found
                self.update()

    def has_picture(self) -> bool:
        return self._pixmap is not None

    def _waiting(self) -> bool:
        """True while the current picture is still downloading."""
        return bool(self.url) and cache_key(self.url, self._pixels()) in self.loader.pending

    def _use_fallback(self) -> None:
        if self.fallback and self.fallback != self.url:
            self.url, self.fallback = self.fallback, None
            self._pixmap = self.loader.pixmap(self.url, self._pixels(), self)

    def _on_loaded(self, key: str) -> None:
        if self.url and key == cache_key(self.url, self._pixels()):
            first = self._pixmap is None
            self._pixmap = self.loader.pixmap(self.url, self._pixels())
            # One that took a moment (a download) fades in over the placeholder that was on
            # screen; one read back from the disk cache in a few milliseconds just appears.
            slow = time.monotonic() - self._asked_at > CACHED_MS / 1000
            if first and slow and self.isVisible():
                self._opacity = 0.0
                motion.tween(0.0, 1.0, self._set_opacity, motion.duration(260), owner=self)
            self.update()

    def _set_opacity(self, value: float) -> None:
        self._opacity = value
        self.update()

    def _on_failed(self, key: str) -> None:
        if self.url and key == cache_key(self.url, self._pixels()):
            self._use_fallback()
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if self.url and self._ratio != self.devicePixelRatioF():
            # Moved to a display with another scale: ask for the picture at that one.
            # Until it arrives the current one is drawn scaled, as for a new size.
            self._settle.start()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            rect = QRectF(self.rect())
            clip = QPainterPath()
            clip.addRoundedRect(rect, self.radius, self.radius)
            painter.setClipPath(clip)
            # An empty picture (0 by 0) draws the placeholder instead of dividing by zero.
            pm = self._pixmap if self._pixmap is not None and not self._pixmap.isNull() else None
            if pm is None:
                self._paint_placeholder(painter, rect)
                return
            if self._opacity < 1.0:
                self._paint_placeholder(painter, rect)
                painter.setOpacity(self._opacity)
            # Fill the box, cropping the overflow evenly (posters and square covers differ).
            scale = max(rect.width() / pm.width(), rect.height() / pm.height())
            w, h = pm.width() * scale, pm.height() * scale
            target = QRectF((rect.width() - w) / 2, (rect.height() - h) / 2, w, h)
            painter.drawPixmap(target, pm, QRectF(pm.rect()))
        finally:
            painter.end()

    def _paint_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        # A picture that was never there reads as a small designed tile, not a broken
        # image: the medium's color washed over the card tone, a faint inner edge, and the
        # title's first letter in the same color.
        base = QColor(theme.RAISED)
        top, bottom = QColor(base), QColor(base)
        for color, share in ((top, 0.20), (bottom, 0.05)):
            color.setRgbF(
                base.redF() + (self.accent.redF() - base.redF()) * share,
                base.greenF() + (self.accent.greenF() - base.greenF()) * share,
                base.blueF() + (self.accent.blueF() - base.blueF()) * share,
            )
        wash = QLinearGradient(rect.topLeft(), rect.bottomRight())
        wash.setColorAt(0.0, top)
        wash.setColorAt(1.0, bottom)
        painter.fillRect(rect, wash)
        edge = QColor(self.accent)
        edge.setAlphaF(0.22)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        inner = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(inner, self.radius, self.radius)
        letter = QColor(self.accent)
        letter.setAlphaF(0.85)
        painter.setPen(letter)
        painter.setFont(theme.heading_font(max(int(min(rect.width(), rect.height()) / 3), 10)))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.letter)
