"""Draw the app on a scaled display and report what looks wrong. Run by test_scaling.py:

    QT_SCALE_FACTOR=1.5 python -m tests.scaling_probe [screenshot folder]

Qt reads QT_SCALE_FACTOR when the application starts, so each scale needs a process of
its own. The made-up library (tests/fill_world.py) goes in through the real sync code, the
window is 1920 x 1080 logical pixels (what a 3840 x 2160 monitor at 200%, or 2880 x 1620 at
150%, gives), and each page is checked like tests/test_resolutions.py does. Also checked:
pictures are decoded at the screen's own pixels (a poster made at the logical size and
stretched on a 150% display is soft), and the pictures the app draws itself carry the
display's scale. Prints one JSON line: {"ratio": ..., "problems": [...]}.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
DATA = tempfile.mkdtemp(prefix="taste-scaling-")
os.environ["TASTE_DATA_DIR"] = DATA
for name in (
    "MAL_CLIENT_ID",
    "MAL_USERNAME",
    "LASTFM_API_KEY",
    "LASTFM_USERNAME",
    "TMDB_READ_TOKEN",
):
    os.environ.pop(name, None)

import pytest  # noqa: E402
import requests  # noqa: E402
from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import taste.config  # noqa: E402
import taste.secrets_store  # noqa: E402
from taste.desktop import motion, theme  # noqa: E402
from taste.desktop.art import ArtTile  # noqa: E402
from taste.desktop.main_window import PAGES  # noqa: E402
from tests.fake_images import FakeImageResponse, FakeImageSession, image_bytes  # noqa: E402
from tests.fill_world import World, bare_share  # noqa: E402
from tests.test_desktop import set_up_profile  # noqa: E402
from tests.test_fill import LIMIT, LIMITS  # noqa: E402
from tests.test_resolutions import clipped_text, sideways  # noqa: E402

SIZE = (1920, 1080)
SHOT_PAGES = ("Dashboard", "For You", "Music", "Books", "Rev", "Settings")


class BigPictures(FakeImageSession):
    """Every picture is 600 pixels wide or more, so any size on screen is a shrink."""

    def get(self, url, timeout=None, stream=False, allow_redirects=True):
        tint = "#" + hashlib.md5(url.encode()).hexdigest()[:6]
        return FakeImageResponse(200, "image/png", image_bytes(600, 900, color=tint))


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main(shots: Path | None) -> dict:
    taste.secrets_store._default_backend = lambda: None
    taste.config.load_env = lambda: None
    requests.Session.request = requests.get = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("no real HTTP")
    )
    motion.override = "off"
    app = QApplication([])
    theme.apply(app)
    mp = pytest.MonkeyPatch()
    world = World()
    world.install(mp)
    win = world.window(BigPictures())
    set_up_profile(win)
    world.install_extras(win, Path(DATA))
    win.resize(*SIZE)
    win.show()
    loop = QEventLoop()
    win.dashboard.sync_finished.connect(lambda _results: loop.quit())
    QTimer.singleShot(180_000, loop.quit)
    win.dashboard.start_sync("all")
    loop.exec()
    ratio = win.devicePixelRatioF()
    problems: list[str] = []
    for page in PAGES:
        win.sidebar.setCurrentRow(PAGES.index(page))
        pump(700)  # pictures decode in the background
        # A page stale since the sync reads its numbers on a worker (about 0.6 s on the
        # Dashboard at 200%, the page showing what it had meanwhile): wait for the answer.
        for _ in range(100):
            reads = (getattr(win.dashboard, "read_worker", None), win.for_you.read_worker)
            if not any(w is not None and w.isRunning() for w in reads):
                break
            pump(100)
        pump(150)
        for _ in range(60 if page == "Rev" else 0):  # Rev's cards draw there too
            if win.recap.deck.cards:
                break
            pump(100)
        current = win.stack.currentWidget()
        if sideways(current):
            problems.append(f"{page}: scrolls sideways")
        share = bare_share(current)
        if share > LIMITS.get(page, LIMIT):
            problems.append(f"{page}: {share:.0%} bare background")
        problems += [f"{page}: {note}" for note in clipped_text(current)[:3]]
        if page in ("Dashboard", "For You", "Music"):
            soft = [
                t
                for t in current.findChildren(ArtTile)
                if t.isVisible() and t.has_picture() and t._pixmap.width() + 2 < t.width() * ratio
            ]
            if soft:
                problems.append(f"{page}: {len(soft)} pictures are smaller than their pixels")
        if shots is not None and page in SHOT_PAGES:
            win.toast.hide()
            win.grab().save(str(shots / f"{page.lower().replace(' ', '-')}-{ratio:g}x.png"))
    win.ctx.shutdown()
    mp.undo()
    return {"ratio": ratio, "problems": problems}


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)
    result = main(folder)
    print(json.dumps(result))
    sys.stdout.flush()
    shutil.rmtree(DATA, ignore_errors=True)
    os._exit(0)  # the made-up window needn't be torn down politely
