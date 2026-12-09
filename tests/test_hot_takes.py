"""Hot takes: the titles I rate furthest from the crowd, both ways, on the Anime, Books,
and Films and TV pages. Made-up titles and numbers only."""

from PySide6.QtCore import Qt

from taste import core, hottakes, settings
from taste.desktop.item_dialog import ItemDialog
from tests.test_fill import PAGES, library, pump  # noqa: F401 (the made-up library fixture)

SCALES = {"mal": (1, 10), "hardcover": (0.5, 5), "tmdb": (0.5, 10)}
ID_TYPES = {"mal": "mal_anime_id", "hardcover": "hardcover_book_id"}
MEDIA = {"mal": "anime", "hardcover": "book"}


def add(conn, source, key, mine, crowd, raters, *, kind="movie", title=None, art=None):
    """One rated title with the crowd's average. Returns its core item id."""
    if source == "tmdb":
        id_type, media = ("tmdb_movie_id", "film") if kind == "movie" else ("tmdb_tv_id", "tv_show")
    else:
        id_type, media = ID_TYPES[source], MEDIA[source]
    low, high = SCALES[source]
    item = core.upsert_item(
        conn,
        source=source,
        id_type=id_type,
        external_id=str(key),
        media_type=media,
        title=title or f"Example {key}",
    )
    core.upsert_rating(
        conn,
        item_id=item,
        source=source,
        raw_score=mine,
        scale_min=low,
        scale_max=high,
        source_updated_at=None,
    )
    core.upsert_community_rating(
        conn,
        item_id=item,
        source=source,
        mean_score=crowd,
        scale_min=0 if source != "mal" else 1,
        scale_max=high,
        num_raters=raters,
    )
    if art:
        core.set_item_image(conn, item, source, "poster", art)
    return item


def test_the_biggest_gaps_each_way_with_enough_raters(conn):
    add(conn, "mal", 1, 10, 6.5, 5000, art="https://example.com/1.jpg")  # +3.5
    add(conn, "mal", 2, 9, 7.0, 5000)  # +2.0
    add(conn, "mal", 3, 4, 8.6, 5000)  # -4.6
    add(conn, "mal", 4, 7, 7.0, 5000)  # level: no take
    add(conn, "mal", 5, 10, 3.0, 12)  # too few scorers to trust
    hot = hottakes.load(conn, "anime")
    assert [r.title for r in hot.higher] == ["Example 1", "Example 2"]
    assert [r.title for r in hot.lower] == ["Example 3"]
    first = hot.higher[0]
    assert first.value == "+3.5" and first.subtitle == "You 10 · MAL 6.50"
    assert first.art == "https://example.com/1.jpg"
    assert (first.medium, first.key) == ("anime", 1)  # the search result's details sheet
    assert hot.lower[0].value == "-4.6"
    assert hot.considered == 4 and hot.minimum == 100
    settings.set_value(conn, "hot_takes_min_mal", 10)
    assert hottakes.load(conn, "anime").higher[0].title == "Example 5"


def test_only_the_titles_in_the_span_count_and_each_side_keeps_five(conn):
    for key in range(1, 9):
        add(conn, "mal", key, 10, 9 - key * 0.5, 1000)
    hot = hottakes.load(conn, "anime")
    assert len(hot.higher) == hottakes.SHOWN
    assert [r.key for r in hot.higher] == [8, 7, 6, 5, 4]  # the biggest gaps first
    year = hottakes.load(conn, "anime", [("mal_anime_id", 2), ("mal_anime_id", 3)])
    assert [r.key for r in year.higher] == [3, 2] and year.considered == 2
    assert hottakes.load(conn, "anime", []).higher == ()


def test_how_many_show_is_a_setting_from_1_to_10(conn):
    for key in range(1, 13):
        add(conn, "mal", key, 10, 9 - key * 0.5, 1000)
    settings.set_value(conn, "hot_takes_count", 10)
    assert len(hottakes.load(conn, "anime").higher) == 10
    settings.set_value(conn, "hot_takes_count", 1)
    assert [r.key for r in hottakes.load(conn, "anime").higher] == [12]
    for wrong in (0, 11):
        try:
            settings.set_value(conn, "hot_takes_count", wrong)
        except settings.SettingError:
            continue
        raise AssertionError(f"{wrong} was accepted")


def test_dropped_titles_can_be_left_out(conn):
    dropped = add(conn, "mal", 1, 10, 5.0, 1000)
    add(conn, "mal", 2, 9, 6.0, 1000)
    unfinished = add(conn, "hardcover", 11, 5, 2.0, 300)
    add(conn, "hardcover", 12, 5, 3.0, 300)
    for item, source, status in (
        (dropped, "mal", "dropped"),
        (unfinished, "hardcover", "did_not_finish"),
    ):
        core.upsert_curation(
            conn, item_id=item, source=source, curation_type="list_status", value=status
        )
    assert [r.key for r in hottakes.load(conn, "anime").higher] == [1, 2]  # off by default
    settings.set_value(conn, "hot_takes_skip_dropped", True)
    assert [r.key for r in hottakes.load(conn, "anime").higher] == [2]
    assert [r.key for r in hottakes.load(conn, "books").higher] == [12]


def test_adult_shows_are_left_out_while_hidden_and_never_pictured(conn):
    add(conn, "mal", 1, 10, 5.0, 1000, art="https://example.com/a.jpg")
    add(conn, "mal", 2, 9, 6.0, 1000)
    conn.execute(
        "INSERT INTO stg_mal_anime (mal_anime_id, title, nsfw_rating, loaded_at) "
        "VALUES (1, 'Example 1', 'black', '2026-01-01 00:00:00')"
    )
    settings.set_value(conn, "include_nsfw", False)
    assert [r.key for r in hottakes.load(conn, "anime").higher] == [2]
    settings.set_value(conn, "include_nsfw", True)
    shown = hottakes.load(conn, "anime").higher
    assert [r.key for r in shown] == [1, 2] and shown[0].art is None


def test_books_in_stars_and_films_and_tv_mixed(conn):
    add(conn, "hardcover", 11, 5, 3.4, 300)
    add(conn, "hardcover", 12, 1.5, 4.25, 300)
    books = hottakes.load(conn, "books", [("hardcover_book_id", 11), ("hardcover_book_id", 12)])
    assert books.higher[0].subtitle == "You 5★ · Hardcover 3.40"
    assert books.higher[0].value == "+1.6" and books.lower[0].value == "-2.8"
    assert (books.lower[0].medium, books.lower[0].key) == ("book", 12)
    add(conn, "tmdb", 21, 9, 6.1, 900)
    add(conn, "tmdb", 31, 10, 6.4, 900, kind="tv")
    keys = [("tmdb_movie_id", 21), ("tmdb_tv_id", 31)]
    screen = hottakes.load(conn, "screen", keys)
    assert [r.subtitle for r in screen.higher] == [
        "TV · You 10 · TMDB 6.4",
        "Film · You 9 · TMDB 6.1",
    ]
    assert [(r.medium, r.key) for r in screen.higher] == [("tv", 31), ("film", 21)]


def test_each_page_shows_its_hot_takes_and_a_row_opens_its_details(qtbot, library):  # noqa: F811
    win = library
    reports = win.reports
    for name, view in (("Anime", "anime"), ("Books", "books"), ("Films and TV", "screen")):
        win.sidebar.setCurrentRow(PAGES.index(name))
        pump()
        card = getattr(reports, view).hot
        assert card.isVisible() and card.title.text() == "Hot takes"
        rows = card.higher.shown() + card.lower.shown()
        assert rows, f"no hot takes on {name}"
        assert all(r.medium and r.key is not None for r in rows)
    win.sidebar.setCurrentRow(PAGES.index("Anime"))
    pump()
    card = reports.anime.hot
    column = card.higher if card.higher.shown() else card.lower
    row = column.rows[0]
    assert row.opens
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    opened = [d for d in win.findChildren(ItemDialog) if d.isVisible()]
    assert len(opened) == 1 and opened[0].hit.key == row.row.key
    opened[0].reject()
    pump()


def test_music_has_no_hot_takes(library):  # noqa: F811
    assert not hasattr(library.reports.music, "hot")  # Last.fm has no scores (the owner)


def test_hot_takes_can_be_turned_off(library):  # noqa: F811
    win = library
    conn = win.ctx.connect(win.current_profile())
    try:
        settings.set_value(conn, "show_hot_takes", False)
        conn.commit()
    finally:
        conn.close()
    win.reports.refresh()  # as after Save settings: each section redraws when shown
    for name, view in (("Anime", "anime"), ("Books", "books"), ("Films and TV", "screen")):
        win.sidebar.setCurrentRow(PAGES.index(name))
        pump()
        assert getattr(win.reports, view).hot.isHidden(), name
