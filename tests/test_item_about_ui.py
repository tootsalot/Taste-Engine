"""The About block of a details sheet: it shows the text that is stored, waits with a short
line while the missing text is fetched in the background, shows it when it arrives, and
shows one quiet line when there is none or the service can't be asked, so every sheet has
the same shape. Real widgets offscreen; fake HTTP (tests/test_about.py's World)."""

import threading
from datetime import datetime, timezone

import pytest

from taste import about, local_time, search
from taste.desktop.context import AppContext
from taste.desktop.item_dialog import ItemDialog, open_item
from taste.desktop.main_window import MainWindow
from taste.secrets_store import SecretStore
from tests import search_world
from tests.conftest import FakeKeyring
from tests.fake_images import FakeImageSession
from tests.test_about import World, connect_everything

SYNOPSIS = "A made-up story about Neon Garden."


class GatedWorld(World):
    """Services that answer only once the test lets them, to see the waiting state."""

    def __init__(self, conn, store) -> None:
        super().__init__(conn, store)
        self.gate = threading.Event()
        self.gate.set()

    def handler(self, url, params):
        self.gate.wait(10)
        return super().handler(url, params)


@pytest.fixture
def env(qtbot):
    store = SecretStore(backend=FakeKeyring())
    holder = {}

    def factory(secrets):
        return holder["world"].factory(secrets)

    ctx = AppContext(
        store=store,
        client_factory=factory,
        image_session=FakeImageSession(),
        clock=lambda: datetime.now(timezone.utc),
    )
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    assert win.new_profile(("me", "Me"))
    conn = ctx.connect("me")
    try:
        search_world.seed(conn)
        conn.execute("UPDATE stg_mal_anime SET synopsis = NULL")
        conn.execute("UPDATE stg_hardcover_books SET description = NULL")
        search_world.music(conn, "Example Unknown", "Nothing Song", 1)
        local_time.refresh(conn)
        connect_everything(conn, store)
        holder["world"] = GatedWorld(conn, store)
        world = holder["world"]
        # The world's own connection is only for its bookkeeping; the sheet uses its own.
        index = search.build(conn)
        hits = {
            "anime": index.search("neon garden", include_nsfw=False, limit=3)[0].hits[0],
            "cafe": index.search("orbit", include_nsfw=False, limit=3)[0].hits[0],
            "book": next(
                h
                for g in index.search("garden atlas", include_nsfw=False, limit=5)
                for h in g.hits
                if h.medium == "book"
            ),
            "artist": next(
                h
                for g in index.search("neon ferry", include_nsfw=False, limit=5)
                for h in g.hits
                if h.medium == "artist"
            ),
            "track": next(
                h
                for g in index.search("signal", include_nsfw=False, limit=5)
                for h in g.hits
                if h.medium == "track"
            ),
        }
    finally:
        conn.close()
    win.resize(1180, 820)
    win.show()
    qtbot.waitExposed(win)
    yield win, world, hits
    world.gate.set()
    ctx.shutdown()


def open_sheet(qtbot, win, hit) -> ItemDialog:
    dialog = open_item(win.ctx, win, "me", hit)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.loaded, timeout=5000)
    return dialog


def settled(qtbot, dialog, state):
    qtbot.waitUntil(lambda: dialog.about_state == state, timeout=8000)


def test_the_text_that_is_missing_is_fetched_and_shown_when_it_arrives(qtbot, env):
    win, world, hits = env
    world.gate.clear()
    dialog = open_sheet(qtbot, win, hits["anime"])
    assert dialog.about_state == "loading"
    assert dialog.about_label.text() == "Loading the description…"
    assert dialog.about_heading.text() == "About"
    # The waiting line keeps the room the text will take.
    assert dialog.about_label.minimumHeight() >= 3 * dialog.about_label.fontMetrics().lineSpacing()
    world.gate.set()
    settled(qtbot, dialog, "found")
    assert dialog.about_label.text() == SYNOPSIS
    assert dialog.about_label.minimumHeight() == 0
    assert world.mal.detail_calls == [100]


def test_the_second_time_it_is_already_there_and_nothing_is_asked(qtbot, env):
    win, world, hits = env
    first = open_sheet(qtbot, win, hits["anime"])
    settled(qtbot, first, "found")
    first.close()
    second = open_sheet(qtbot, win, hits["anime"])
    assert second.about_state == "found" and second.about_label.text() == SYNOPSIS
    assert world.mal.detail_calls == [100]


def test_a_show_with_no_synopsis_says_so_quietly_and_is_not_asked_again(qtbot, env):
    win, world, hits = env
    dialog = open_sheet(qtbot, win, hits["cafe"])
    settled(qtbot, dialog, "none")
    assert dialog.about_label.text() == "MyAnimeList has no synopsis for this one."
    dialog.close()
    again = open_sheet(qtbot, win, hits["cafe"])
    assert again.about_state == "none"
    assert again.about_label.text() == "MyAnimeList has no synopsis for this one."
    assert world.mal.detail_calls == [101]


def test_without_a_key_the_sheet_says_it_could_not_ask_and_shows_no_error(qtbot, env):
    win, world, hits = env
    win.ctx.store.delete("me", "MAL_CLIENT_ID")
    dialog = open_sheet(qtbot, win, hits["anime"])
    settled(qtbot, dialog, "unavailable")
    assert dialog.about_label.text() == about.UNREACHABLE["anime"]
    assert world.requests == 0


def test_a_book_an_artist_and_a_track_get_their_text(qtbot, env):
    win, world, hits = env
    book = open_sheet(qtbot, win, hits["book"])
    settled(qtbot, book, "found")
    assert book.about_label.text() == "A made-up book called The Garden Atlas."
    artist = open_sheet(qtbot, win, hits["artist"])
    settled(qtbot, artist, "found")
    assert artist.about_label.text() == "Neon Ferry is a made-up band & friends."
    assert artist.about_heading.text() == "About"
    # The track has no description of its own, so its artist's bio stands in, and says so.
    track = open_sheet(qtbot, win, hits["track"])
    settled(qtbot, track, "found")
    assert track.about_heading.text() == "About the artist"
    assert track.about_label.text() == "Neon Ferry is a made-up band & friends."


def test_a_track_shows_its_own_description_when_last_fm_has_one(qtbot, env):
    win, world, hits = env
    world.lastfm.wikis["Signal 1"] = "A made-up song."
    track = open_sheet(qtbot, win, hits["track"])
    settled(qtbot, track, "found")
    assert track.about_heading.text() == "About"
    assert track.about_label.text() == "A made-up song."


def test_the_text_is_plain_text_never_markup(qtbot, env):
    win, world, hits = env
    world.mal.details[100]["synopsis"] = "<b>Bold</b> & <i>quiet</i>"
    dialog = open_sheet(qtbot, win, hits["anime"])
    settled(qtbot, dialog, "found")
    assert dialog.about_label.text() == "<b>Bold</b> & <i>quiet</i>"
    assert dialog.about_label.textFormat().name == "PlainText"
