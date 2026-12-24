"""For You: suggestions as a grid of posters, with the selected one explained in full.

Lists come from the latest saved run (recommend.latest). "Refresh
recommendations" fetches what's missing and recomputes in a background thread,
like a sync. Tabs build their cards the first time they're shown, so pictures
download only when someone looks.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from taste import db, local_time, profiles, recommend, settings
from taste.desktop import motion, theme, tuning_panel, ui_state
from taste.desktop.art import ArtTile
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.widgets import (
    Card,
    LazyPage,
    ScrollArea,
    Segmented,
    card_title,
    elided_lines,
    label,
    page_title,
    plain_tip,
    progress_counts,
    section,
)
from taste.desktop.workers import CallWorker, RecsWorker
from taste.recommend import Rec, comparison, more_like, tuning, whole_score

LISTS = (
    ("anime", "Anime"),
    ("music_discover", "Discover music"),
    ("music_rediscover", "Rediscover"),
    ("film", "Films"),
    ("tv", "TV"),
    ("book", "Books"),
    ("everything", "Across media"),
)
LINK_HOSTS = {
    "myanimelist.net": "MyAnimeList",
    "www.last.fm": "Last.fm",
    "www.themoviedb.org": "TMDB",
    "hardcover.app": "Hardcover",
}
ACCENTS = {
    "anime": theme.LILAC,
    "film": theme.TEAL,
    "tv": theme.TEAL,
    "book": theme.AMBER,
}  # music is coral
# Lists with posters or covers rather than square artwork.
PORTRAIT = ("anime", "film", "tv", "book")
SWITCH_ACCENTS = {  # the list switch lit in each medium's color
    "anime": "anime",
    "music_discover": "music",
    "music_rediscover": "music",
    "film": "screen",
    "tv": "screen",
    "book": "books",
    "everything": "anime",
}
TILE_POSTER = QSize(150, 214)
TILE_COVER = QSize(150, 150)
TILE_PAD = 8  # around a tile's picture, where the selected outline shows
TILE_GAP = 10
TILE_GROW = 2.2  # tiles grow to fill a tall window, up to this many times their base width
TILE_STEP = 4  # tile widths move in steps, so resizing doesn't redraw every picture
GRID_PAD = 14
DETAIL_POSTER = QSize(168, 240)
DETAIL_COVER = QSize(200, 200)
DETAIL_WIDTH = 440  # the panel that shows the selected suggestion in full
# A list's tiles are made a few at a time, a tick apart, so a list with 60 picks never holds
# the window for the 130 ms it takes in one go: this many at once for the list in front
# (a row or two, so it appears at once), then BATCH per tick for the rest, and for the lists
# that are not in front, which are made in the background so switching to one is instant.
FIRST_BATCH = 15
BATCH = 8

MEDIUM_LABELS = {"anime": "Anime", "film": "Film", "tv": "TV", "book": "Book"}


def medium_label(kind) -> str:
    """The badge for a pick's medium. Saved runs come from the database, so a kind this
    version doesn't know (an older or newer run) gets a plain name, never a KeyError."""
    if kind in MEDIUM_LABELS:
        return MEDIUM_LABELS[kind]
    text = str(kind or "").split("_")[0]
    return text.capitalize() or "Pick"


EMPTY = {
    "everything": "For cross-media picks, add ratings in at least two of Anime, Films, TV, "
    "and Books, then press Refresh recommendations.",
    "anime": (
        "No anime suggestions yet. Sync MyAnimeList, then press Refresh recommendations. "
        "The first refresh can take 10 minutes or more for a big list; later ones take seconds."
    ),
    "music_discover": ("No new artists yet. Sync Last.fm, then press Refresh recommendations."),
    "music_rediscover": (
        "Nobody to rediscover yet. This lists artists you played at least "
        f"{recommend.REDISCOVER_MIN_PLAYS} times who have been quiet for "
        f"{recommend.REDISCOVER_QUIET_DAYS} days."
    ),
    "film": (
        "No film suggestions yet. Connect your TMDB account in Settings, sync, then press "
        "Refresh recommendations. They start from the films you rated highest."
    ),
    "tv": (
        "No TV suggestions yet. Connect your TMDB account in Settings, sync, then press "
        "Refresh recommendations. They start from the shows you rated highest."
    ),
    "book": (
        "No book suggestions yet. Connect your Hardcover account in Settings, sync, then press "
        "Refresh recommendations. They start from the books you rated highest."
    ),
}
EMPTY_AFTER_RUN = {
    "everything": "No cross-media picks with these settings. Add ratings in at least two "
    "of Anime, Films, TV, and Books, then press Refresh recommendations.",
    "anime": (
        "Nothing to suggest with the current settings. Lowering the minimum MAL raters "
        "or adding anime types under Tune widens the pool."
    ),
    "music_discover": "No new artists found among the ones similar to what you play.",
    "music_rediscover": EMPTY["music_rediscover"],
    "tv": "No TV shows to suggest yet. Rating a few more shows on TMDB gives it more to go on.",
    "film": "No films to suggest yet. Rating a few more films on TMDB gives it more to go on.",
    "book": "No books to suggest yet. Rating a few more books on Hardcover gives it more to go on.",
}


def safe_link(url: str | None) -> str | None:
    """Only https links to the services the picks come from are opened."""
    if not url or not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    ok = (
        parts.scheme == "https"
        and parts.hostname in LINK_HOSTS
        and parts.username is None
        and port in (None, 443)
    )
    return url if ok else None


# A pick's score in words simple enough for a small child (the owner asked, 2026-12-08).
GUESS = "You'd probably give it this"
CROWD = " People on {} gave it {}."


def score_text(kind: str, rec: Rec) -> tuple[str, str]:
    """(big number or label, caption) for a card. Runs saved before facts existed still read."""
    if kind == "everything":
        return score_text(rec.facts.get("list_kind", rec.kind), rec)
    if rec.facts.get("like"):
        return like_score_text(kind, rec)
    if rec.score is None:
        return "-", ""
    if kind == "anime":
        # The whole score you'd most likely give, since MAL scores are whole numbers,
        # with the exact prediction to one decimal (good to about a point, not a hundredth).
        whole, exact = whole_score(rec.score), f"{rec.score:.1f}"
        mal = rec.facts.get("mal_mean")
        return str(whole), GUESS + f" ({exact})." + (
            CROWD.format("MAL", f"{mal:.2f}") if mal else ""
        )
    if kind in ("film", "tv"):
        # TMDB ratings come in half points, so one decimal, not a whole number.
        mean = rec.facts.get("tmdb_mean")
        return f"{rec.score:.1f}", GUESS + "." + (
            CROWD.format("TMDB", f"{mean:.1f}") if mean else ""
        )
    if kind == "book":
        mean = rec.facts.get("hardcover_mean")
        return f"{rec.score:.1f}★", GUESS + "." + (
            CROWD.format("Hardcover", f"{mean:.2f}★") if mean else ""
        )
    if kind == "music_discover":
        # The closest Last.fm similarity, 0 to 1, as a percentage; the words say which third
        # of the list it's in. Runs saved before best_match have only the words.
        words = rec.facts.get("match_label") or "Match"
        best = rec.facts.get("best_match")
        return (f"{best:.0%}", words) if best is not None else (words, "")
    return f"{int(rec.score):,}", "plays"


LIKE_CAPTIONS = {
    "anime": "MAL score",
    "film": "TMDB score",
    "tv": "TMDB score",
    "book": "Hardcover average",
}


def like_score_text(kind: str, rec: Rec) -> tuple[str, str]:
    """A More like this card: the crowd's score (Last.fm's match for an artist), never a
    prediction, since these follow the service's order, not my model."""
    if kind == "music_discover":
        best = rec.facts.get("best_match")
        return (f"{best:.0%}", "Last.fm match") if best is not None else ("-", "")
    if rec.score is None:
        return "-", "no crowd score yet"
    if kind == "book":
        return f"{rec.score:.2f}★", LIKE_CAPTIONS[kind]
    number = f"{rec.score:.2f}" if kind == "anime" else f"{rec.score:.1f}"
    return number, LIKE_CAPTIONS.get(kind, "")


def chance_text(chance: float, kind: str = "anime") -> str:
    if kind == "book":
        return f"Chance you'd love it (4★ or more): {chance:.0%}"
    return f"Chance you'd love it (8 or more): {chance:.0%}"


class PosterTile(QFrame):
    """One suggestion in the grid: its picture, title, and score. Click to see why."""

    clicked = Signal(int)

    def __init__(
        self,
        ctx: AppContext,
        list_kind: str,
        rec: Rec,
        index: int,
        width: int = 0,
        eager: bool = True,
    ) -> None:
        """`width`: the tile's width when the grid already knows it, so the picture is asked
        for at its final size once (a tile made at the base size and resized a moment later
        asked for two pictures and showed the letter between them)."""
        super().__init__()
        self.rec = rec
        visual_kind = (
            rec.facts.get("list_kind", list_kind) if list_kind == "everything" else list_kind
        )
        self.index = index
        self.setProperty("role", "tile")
        self.setProperty("selected", False)
        self.setProperty("accent", visual_kind.split("_")[0])  # anime, music, or film
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.poster = visual_kind in PORTRAIT
        size = TILE_POSTER if self.poster else TILE_COVER
        if width > 2 * TILE_PAD:
            picture = width - 2 * TILE_PAD
            ratio = TILE_POSTER.height() / TILE_POSTER.width() if self.poster else 1.0
            size = QSize(picture, round(picture * ratio))
        self.setFixedWidth(size.width() + 2 * TILE_PAD)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(TILE_PAD, TILE_PAD, TILE_PAD, TILE_PAD)
        layout.setSpacing(6)
        self.art = ArtTile(ctx.art, size, accent=ACCENTS.get(visual_kind, theme.CORAL))
        self.art.set_art(
            rec.image_url, rec.title, fallback=rec.facts.get("fallback_image"), eager=eager
        )
        layout.addWidget(self.art)
        if list_kind == "everything":
            layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.medium = label(medium_label(rec.kind), role="badge")
            self.medium.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            self.medium.setProperty("accent", SWITCH_ACCENTS.get(visual_kind, "music"))
            layout.addWidget(self.medium, 0, Qt.AlignmentFlag.AlignLeft)
        # The score sits beside the title (2.4), not under a two-line gap.
        number, _ = score_text(list_kind, rec)
        if rec.facts.get("hide_match"):
            number = ""  # scores turned off for this list under Tune
        elif visual_kind == "music_rediscover":
            number = f"{number} plays"
        self.score = label(number)
        self.score.setProperty("role", "tile-score")
        self.score.setProperty("accent", visual_kind.split("_")[0])
        self.score.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self.title = label("", wrap=True)
        font = QFont(theme.BODY_FAMILY)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        self.title.setFont(font)
        self.picture_width = size.width()
        self.title.setText(elided_lines(rec.title, font, self._title_width(), 2))
        self.title.setFixedHeight(self.title.fontMetrics().lineSpacing() * 2 + 2)
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(self.title, 1)
        line.addWidget(self.score, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(line)
        if list_kind == "everything" and not rec.facts.get("hide_match"):
            layout.addWidget(
                label(rec.facts.get("usual_comparison", ""), role="caption", wrap=True)
            )
        self.setToolTip(plain_tip(rec.title))

    def set_width(self, width: int) -> None:
        """Grow or shrink with the grid, so every row fills the panel."""
        picture = width - 2 * TILE_PAD
        if picture == self.picture_width:
            return
        self.picture_width = picture
        ratio = TILE_POSTER.height() / TILE_POSTER.width() if self.poster else 1.0
        self.art.set_size(QSize(picture, round(picture * ratio)))
        self.setFixedWidth(width)
        self.title.setText(elided_lines(self.rec.title, self.title.font(), self._title_width(), 2))

    def _title_width(self) -> int:
        """The title's room: the picture's width less the score beside it."""
        score = self.score.fontMetrics().horizontalAdvance(self.score.text()) + 12
        return max(self.picture_width - score - 8, 40)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.index)
        else:
            super().keyPressEvent(event)


class RecCard(Card):
    """The selected suggestion in full: picture, score, the reasons, and what to do."""

    dismissed = Signal(str, str)  # list kind, item key
    opened = Signal(str)  # url
    more_like = Signal(str, str, str)  # medium, key, title

    def __init__(self, ctx: AppContext, list_kind: str, rec: Rec, eager: bool = True) -> None:
        super().__init__()
        self.rec = rec
        visual_kind = (
            rec.facts.get("list_kind", list_kind) if list_kind == "everything" else list_kind
        )
        self.list_kind = list_kind
        poster = visual_kind in PORTRAIT
        accent = ACCENTS.get(visual_kind, theme.CORAL)
        self.body.setContentsMargins(22, 22, 22, 20)
        self.body.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(16)
        self.art = ArtTile(ctx.art, DETAIL_POSTER if poster else DETAIL_COVER, accent=accent)
        self.art.set_art(
            rec.image_url, rec.title, fallback=rec.facts.get("fallback_image"), eager=eager
        )
        top.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        side.setSpacing(4)
        number, caption = score_text(list_kind, rec)
        hide = bool(rec.facts.get("hide_match"))  # scores turned off for this list under Tune
        if hide:
            number, caption = "", ""
        self.score = label(number)
        self.score.setFont(theme.number_font(theme.NUMBER_PX))
        self.score.setStyleSheet(f"color: {accent};")
        side.addWidget(self.score, 0, Qt.AlignmentFlag.AlignLeft)
        if list_kind == "everything":
            caption = medium_label(rec.kind) + (" · " + caption if caption else "")
        self.caption = label(caption, role="muted", wrap=True)
        side.addWidget(self.caption)
        chance = rec.facts.get("chance_4_plus" if visual_kind == "book" else "chance_8_plus")
        if hide:
            chance = None
        self.chance = label(
            chance_text(chance, visual_kind) if chance is not None else "", role="muted", wrap=True
        )
        side.addWidget(self.chance)
        if rec.badge:
            badge = label(rec.badge, role="badge")
            badge.setProperty("accent", SWITCH_ACCENTS.get(visual_kind, "anime"))
            side.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        side.addStretch(1)
        top.addLayout(side, 1)
        self.body.addLayout(top)

        self.title = label(rec.title, wrap=True)
        self.title.setFont(theme.title_font(theme.ITEM_TITLE_PX))
        self.body.addWidget(self.title)
        if rec.subtitle:
            self.body.addWidget(label(rec.subtitle, role="muted", wrap=True))
        self.seeds = []
        if list_kind == "everything":
            for seed in rec.facts.get("cross_seeds", []):
                medium = seed.get("medium")
                score = f"{seed['my_score']:g}" + ("★" if medium == "book" else "")
                text = f"{medium_label(medium)} · {seed['title']} · you gave it {score}"
                seed_label = label(text, role="cross-seed", wrap=True)
                self.seeds.append(seed_label)
                self.body.addWidget(seed_label)
        for reason in rec.reasons:
            self.body.addWidget(label(reason, role="reason", wrap=True))
        self.shared_terms = []
        if list_kind == "everything":
            chips = QGridLayout()
            chips.setSpacing(6)
            for i, term in enumerate(rec.facts.get("shared_terms", [])):
                chip = label(term, role="chip", wrap=True)
                chip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                self.shared_terms.append(chip)
                chips.addWidget(chip, i // 2, i % 2)
            if self.shared_terms:
                self.body.addLayout(chips)
        # What it is, and how many people know it: the panel's room is for this.
        about = rec.facts.get("about") or ""
        self.about = label(about, wrap=True)
        if about:
            self.body.addSpacing(4)
            self.body.addWidget(section("About"))
            self.body.addWidget(self.about)
        popularity = rec.facts.get("popularity") or []
        self.popularity = [label(text, role="chip") for text in popularity]
        if popularity:
            self.body.addSpacing(4)
            self.body.addWidget(section("How popular"))
            chips = QGridLayout()  # two to a row, so they never push the panel wider
            chips.setSpacing(6)
            for i, chip in enumerate(self.popularity):
                chips.addWidget(chip, i // 2, i % 2, Qt.AlignmentFlag.AlignLeft)
            chips.setColumnStretch(2, 1)
            self.body.addLayout(chips)
        # Left out when "Behind the score" is turned off for this list under Tune.
        details = [] if rec.facts.get("hide_details") else rec.facts.get("details", [])
        if details:
            self.body.addSpacing(4)
            self.body.addWidget(section("Behind the score"))
            for line in details:
                self.body.addWidget(label(line, role="caption", wrap=True))
        # The numbers behind the words, also a hover away.
        self.setToolTip(plain_tip("\n".join(details)))
        # The buttons follow the words, together (2.4); spare height goes under them.
        self.body.addSpacing(8)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        link = safe_link(rec.url)
        self.open_button = QPushButton(
            f"Open on {LINK_HOSTS[urlsplit(link).hostname]}" if link else "No link"
        )
        self.open_button.setProperty("role", "primary")
        self.open_button.setProperty("accent", SWITCH_ACCENTS.get(visual_kind, "anime"))
        self.open_button.setEnabled(link is not None)
        self.open_button.clicked.connect(lambda: self.opened.emit(link))
        self.dismiss_button = QPushButton("Not interested")
        self.dismiss_button.setToolTip("Hide this for good. It won't be suggested again.")
        self.dismiss_button.clicked.connect(
            lambda: self.dismissed.emit(self.list_kind, self.rec.item_key)
        )
        buttons.addWidget(self.open_button)
        # More like this sits beside Open; Not interested goes under them, since three
        # buttons don't fit the panel's width side by side.
        target = more_like.medium_of(list_kind, rec)
        self.more_button: QPushButton | None = None
        if target is not None:
            self.more_button = QPushButton("More like this")
            self.more_button.setToolTip(
                plain_tip(f"Show what {more_like.SERVICE[target[0]]} links to {rec.title}.")
            )
            self.more_button.clicked.connect(lambda: self.more_like.emit(*target, rec.title))
            buttons.addWidget(self.more_button)
        buttons.addStretch()
        self.body.addLayout(buttons)
        under = QHBoxLayout()
        under.addWidget(self.dismiss_button)
        under.addStretch()
        self.body.addLayout(under)
        self.body.addStretch(1)
        # Only now do the labels have a parent. Showing a widget without one opens it
        # as its own window, which flashed up on screen for every card.
        self.score.setVisible(bool(number))
        self.caption.setVisible(bool(caption))
        self.chance.setVisible(chance is not None)


def columns_for(width: int) -> int:
    """How many tiles fit side by side in a grid this wide."""
    return max(1, (width + TILE_GAP) // (TILE_POSTER.width() + 2 * TILE_PAD + TILE_GAP))


class RecList(QWidget):
    """One tab: a note line, a grid of suggestions, and the selected one in full.

    More like this shows its results in the tab in place of the list, under a bar with
    "More like X" and a Back to For You chip; the list itself is kept (and kept up to date
    by reloads) and comes back with Back."""

    back = Signal()  # Back to For You was pressed

    def __init__(self, list_kind: str) -> None:
        super().__init__()
        self.list_kind = list_kind
        self.like: str | None = None  # the seed's title while More like this is shown
        self.like_empty = ""
        self._normal: tuple[list[Rec], bool, str, str] | None = None  # recs, has_run, note, tip
        self.on_more_like = None  # (medium, key, title): the page sets it
        self.recs: list[Rec] = []
        self.has_run = False
        self.dirty = True
        self.tiles: list[PosterTile] = []
        self.detail: RecCard | None = None
        self.selected = 0
        self.columns = 1
        self.tile_width = 0
        self.view = QSize(0, 0)  # the grid scroll area's viewport, as last reported
        self._old: dict[str, PosterTile] = {}  # earlier tiles not yet reused or dropped
        self._more = False  # a tick to make more tiles is waiting
        self._eager = True  # False: made in the background, pictures wait until it is shown
        self.fade_new = False
        self._ctx = None
        self._on_open = None
        self._on_dismiss = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)
        self.like_bar = QWidget()
        bar = QHBoxLayout(self.like_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(12)
        self.back_button = QPushButton("Back to For You")
        self.back_button.setProperty("role", "chip")
        self.back_button.clicked.connect(self.back.emit)
        bar.addWidget(self.back_button)
        self.like_title = label("", wrap=True)
        self.like_title.setFont(theme.title_font(theme.ITEM_TITLE_SMALL_PX))
        bar.addWidget(self.like_title, 1)
        layout.addWidget(self.like_bar)
        self.like_bar.setVisible(False)
        self.note = label("", role="muted", wrap=True)  # every tab's note alike
        layout.addWidget(self.note)
        body = QHBoxLayout()
        body.setSpacing(16)
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        holder = Card()  # the grid's own panel, beside the one showing the selected
        outer = holder.body
        outer.setContentsMargins(GRID_PAD, GRID_PAD, GRID_PAD, GRID_PAD)
        self.grid = QGridLayout()
        self.grid.setSpacing(TILE_GAP)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        outer.addLayout(self.grid)
        self.empty = label("", role="muted", wrap=True)
        outer.addWidget(self.empty)
        outer.addStretch(1)
        self.scroll.setWidget(holder)
        body.addWidget(self.scroll, 1)
        # The panel scrolls on its own when a suggestion has more to say than fits.
        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QScrollArea.Shape.NoFrame)
        self.panel.setFixedWidth(DETAIL_WIDTH)
        self.panel_body = QWidget()
        self.panel_layout = QVBoxLayout(self.panel_body)
        self.panel_layout.setContentsMargins(0, 0, 0, 0)
        self.panel.setWidget(self.panel_body)
        body.addWidget(self.panel)
        layout.addLayout(body, 1)
        self.panel.setVisible(False)
        # The width the tiles really get, which also shrinks when a scroll bar appears.
        self.scroll.viewport_size.connect(self._fit)

    def set_recs(self, recs: list[Rec], has_run: bool) -> None:
        if self._normal is not None:  # More like this is in front: the list waits behind it
            self._normal = (recs, has_run, *self._normal[2:])
            return
        if recs == self.recs and has_run == self.has_run and not self.dirty:
            return  # the same list again: its tiles stay as they are, nothing is rebuilt
        self.recs = recs
        self.has_run = has_run
        self.dirty = True

    def set_note(self, text: str, tip: str = "") -> None:
        """The list's own note (kept aside while More like this is in front)."""
        if self._normal is not None:
            self._normal = (*self._normal[:2], text, tip)
            return
        self.note.setText(text)
        self.note.setToolTip(tip)

    def start_like(self, title: str, looking: str) -> None:
        """More like `title` takes the tab's place: empty until its results arrive."""
        if self._normal is None:
            self._normal = (self.recs, self.has_run, self.note.text(), self.note.toolTip())
        self.like = title
        self.like_title.setText(f"More like {title}")
        self.like_bar.setVisible(True)
        self.note.setText(looking)
        self.note.setToolTip("")
        self.like_empty = ""
        self.recs, self.has_run, self.selected, self.dirty = [], True, 0, True

    def show_like(self, recs: list[Rec], note: str) -> None:
        """More like this's results, best first."""
        self.note.setText(note)
        self.like_empty = note
        self.recs, self.selected, self.dirty = recs, 0, True

    def drop(self, item_key: str) -> None:
        """A result hidden with Not interested leaves the More like this list."""
        self.recs = [r for r in self.recs if r.item_key != item_key]
        self.dirty = True

    def end_like(self) -> bool:
        """Back to the list. False when More like this wasn't in front."""
        if self._normal is None:
            return False
        recs, has_run, text, tip = self._normal
        self._normal, self.like, self.like_empty = None, None, ""
        self.like_bar.setVisible(False)
        self.note.setText(text)
        self.note.setToolTip(tip)
        self.recs, self.has_run, self.selected, self.dirty = recs, has_run, 0, True
        return True

    def shown_recs(self) -> list[Rec]:
        """The picks this list shows (the Tune panel counts them)."""
        return self.recs

    def render(
        self, ctx: AppContext, on_open, on_dismiss, first: int | None = None, eager: bool = True
    ) -> None:
        """Make the tiles for the current picks. `first`: how many to make now (the rest
        follow, a few per tick); None means FIRST_BATCH, 0 all of them later (a list that is
        not in front)."""
        self._ctx, self._on_open, self._on_dismiss = ctx, on_open, on_dismiss
        self._eager = eager
        # Only cards that weren't on screen fade in: in 2.0 every refresh, hidden pick,
        # and suggestions update faded the whole grid out and back, sometimes twice.
        # A tile whose suggestion is the same stays as it is: building a list's tiles
        # again took 135 ms for 60, after every hidden pick and every list a refresh saved.
        for tile in self.tiles:
            self._old[tile.rec.item_key] = tile
            self.grid.removeWidget(tile)
        self.fade_new = bool(self._old) and self.isVisible()  # a list that changes fades
        self.tiles = []
        self._make(FIRST_BATCH if first is None else first)
        texts = EMPTY_AFTER_RUN if self.has_run else EMPTY
        empty = self.like_empty if self.like is not None else texts[self.list_kind]
        self.empty.setText("" if self.recs else empty)
        self.empty.setVisible(not self.recs)
        self.panel.setVisible(bool(self.recs))
        self.dirty = False
        if self.recs:
            self.select(min(self.selected, len(self.recs) - 1), animate=False)
        else:
            self._clear_detail()

    def _make(self, budget: int) -> None:
        """Place tiles in the picks' order, reusing earlier ones, making at most `budget` new
        ones now; if more are needed a tick makes them."""
        start = len(self.tiles)
        fresh: list[PosterTile] = []
        while len(self.tiles) < len(self.recs):
            i = len(self.tiles)
            rec = self.recs[i]
            earlier = self._old.get(rec.item_key)
            if earlier is not None and earlier.rec == rec:
                del self._old[rec.item_key]
                earlier.index = i
                if earlier.property("selected"):
                    earlier.set_selected(False)  # select() lights the one at its place
                tile = earlier
            elif budget > 0:
                budget -= 1
                if earlier is not None:  # changed: made again
                    del self._old[rec.item_key]
                    earlier.deleteLater()
                tile = PosterTile(self._ctx, self.list_kind, rec, i, self.tile_width, self._eager)
                tile.clicked.connect(self.select)
                fresh.append(tile)
            else:
                break
            self.tiles.append(tile)
        done = len(self.tiles) >= len(self.recs)
        if done:
            for tile in self._old.values():  # gone from the list
                tile.deleteLater()
            self._old = {}
        if start == 0:
            self._place()
        else:
            for i in range(start, len(self.tiles)):
                self.grid.addWidget(self.tiles[i], i // self.columns, i % self.columns)
        if self.view.width() > 0:
            self._fit(self.view)  # a different number of tiles may want other columns
        if fresh and self.fade_new:
            motion.fade_in(fresh)
        if not done and not self._more:
            self._more = True
            QTimer.singleShot(0, self, self._make_more)

    def ensure_front(self) -> None:
        """The list was switched to while its tiles were still being made: the first
        screenful is made now, the rest goes on in the background."""
        self._eager = True  # in front now: what is made from here on loads its pictures
        if self._ctx is not None and len(self.tiles) < min(FIRST_BATCH, len(self.recs)):
            self._make(FIRST_BATCH - len(self.tiles))
            if 0 <= self.selected < len(self.tiles):
                self.tiles[self.selected].set_selected(True)

    def _make_more(self) -> None:
        self._more = False
        if self._ctx is None or len(self.tiles) >= len(self.recs):
            return
        self._make(BATCH)
        if 0 <= self.selected < len(self.tiles):
            self.tiles[self.selected].set_selected(True)

    def select(self, index: int, animate: bool = True) -> None:
        """Show one suggestion in full in the panel."""
        if not 0 <= index < len(self.recs):
            return
        # Only the outline that moves: restyling every tile on each click was most of it.
        previous, self.selected = self.selected, index
        for i in (previous, index):
            if 0 <= i < len(self.tiles):
                self.tiles[i].set_selected(i == index)
        if self.detail is not None and self.detail.rec == self.recs[index]:
            return  # already in the panel (the list was drawn again, or the same tile clicked)
        self._clear_detail()
        card = RecCard(self._ctx, self.list_kind, self.recs[index], self._eager)
        card.opened.connect(self._on_open)
        card.dismissed.connect(self._on_dismiss)
        card.more_like.connect(self._more_like)
        self.panel_layout.addWidget(card)
        self.detail = card
        if animate:
            motion.fade_in([card], stagger=False)

    def _more_like(self, medium: str, key: str, title: str) -> None:
        if self.on_more_like is not None:
            self.on_more_like(medium, key, title)

    def tile_for(self, item_key: str) -> PosterTile | None:
        return next((t for t in self.tiles if t.rec.item_key == item_key), None)

    def _clear_detail(self) -> None:
        if self.detail is not None:
            self.panel_layout.removeWidget(self.detail)
            self.detail.deleteLater()
            self.detail = None

    def _place(self) -> None:
        """Lay the tiles out row by row, as many across as fit."""
        for tile in self.tiles:
            self.grid.removeWidget(tile)
        for i, tile in enumerate(self.tiles):
            self.grid.addWidget(tile, i // self.columns, i % self.columns)

    def _fit(self, size: QSize) -> None:
        """As many tiles across as fit, widened so the row fills the panel. When there is
        more than one row, fewer and bigger tiles are chosen if all the rows still fit the
        height, so a tall window shows large posters instead of a band of empty panel."""
        self.view = QSize(size)
        room = size.width() - 2 * GRID_PAD - 2
        columns = columns_for(room)
        if len(self.tiles) > columns:
            columns = self._columns_to_fill(room, columns, size.height() - 2 * GRID_PAD - 4)
        tile = (room - (columns - 1) * TILE_GAP) // columns // TILE_STEP * TILE_STEP
        for t in self.tiles:
            t.set_width(tile)
        self.tile_width = tile
        # What the step leaves over goes between the tiles, so the row ends at the right edge.
        gap = TILE_GAP
        if columns > 1 and len(self.tiles) >= columns:
            gap += (room - columns * tile - (columns - 1) * TILE_GAP) // (columns - 1)
        if gap != self.grid.horizontalSpacing():
            self.grid.setHorizontalSpacing(gap)
        if columns != self.columns:
            self.columns = columns
            self._place()

    def _columns_to_fill(self, room: int, most: int, height: int) -> int:
        """The fewest columns (the biggest tiles, up to TILE_GROW times the base size) whose
        rows all still fit `height`. `most` is the answer when even that scrolls."""
        count = len(self.tiles)
        ratio = (
            TILE_POSTER.height() / TILE_POSTER.width() if any(t.poster for t in self.tiles) else 1.0
        )
        widest = round(TILE_POSTER.width() * TILE_GROW) + 2 * TILE_PAD
        # The text under a picture, measured at the narrowest tile: wider ones wrap less.
        narrow = (room - (most - 1) * TILE_GAP) // most // TILE_STEP * TILE_STEP
        text = max(
            (
                (t.heightForWidth(narrow) if t.hasHeightForWidth() else t.sizeHint().height())
                - t.art.height()
                for t in self.tiles
            ),
            default=0,
        )
        best = most
        for columns in range(most - 1, 0, -1):
            wide = (room - (columns - 1) * TILE_GAP) // columns // TILE_STEP * TILE_STEP
            if wide > widest:
                break
            rows = -(-count // columns)
            art = round((wide - 2 * TILE_PAD) * ratio)
            if rows * (art + text) + (rows - 1) * TILE_GAP > height:
                break
            best = columns
        return best


class OutsideCard(Card):
    """A compact, independently dismissible surprise above the cross-media grid."""

    dismissed = Signal(str, str)
    opened = Signal(str)

    def __init__(self, ctx: AppContext, rec: Rec) -> None:
        super().__init__()
        self.rec = rec
        self.link = safe_link(rec.url)
        self.body.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        art = ArtTile(ctx.art, QSize(76, 108), accent=ACCENTS.get(rec.kind, theme.CORAL))
        art.set_art(rec.image_url, rec.title, fallback=rec.facts.get("fallback_image"))
        row.addWidget(art, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addWidget(card_title("Outside your usual"))
        title = label(rec.title, wrap=True)
        title.setFont(theme.title_font(theme.ITEM_TITLE_SMALL_PX))
        words.addWidget(title)
        line = medium_label(rec.kind)
        if not rec.facts.get("hide_match"):  # scores turned off for Across media under Tune
            line += f" · {score_text('everything', rec)[0]} · " + rec.facts.get(
                "usual_comparison", ""
            )
        words.addWidget(label(line, role="muted", wrap=True))
        words.addWidget(label(rec.facts.get("surprise_reason", ""), wrap=True))
        actions = QHBoxLayout()
        self.open_button = QPushButton("Open pick")
        self.open_button.setEnabled(self.link is not None)
        self.open_button.setProperty("role", "primary")
        self.open_button.clicked.connect(self._open)
        self.dismiss_button = QPushButton("Not interested")
        self.dismiss_button.clicked.connect(self._dismiss)
        actions.addWidget(self.open_button)
        actions.addWidget(self.dismiss_button)
        actions.addStretch()
        words.addLayout(actions)
        row.addLayout(words, 1)
        self.body.addLayout(row)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _open(self) -> None:
        if self.link is not None:
            self.opened.emit(self.link)

    def _dismiss(self) -> None:
        self.dismissed.emit("everything", self.rec.item_key)


class MixedList(RecList):
    """One saved pool, instant viewer filters and a separate surprise card."""

    def __init__(self) -> None:
        super().__init__("everything")
        self.profile_id: str | None = None
        self.all_recs: list[Rec] = []
        self.surprise: Rec | None = None
        self.surprise_card: OutsideCard | None = None
        self.filters = Segmented(
            (
                ("all", "All"),
                ("anime", "Anime"),
                ("film", "Films"),
                ("tv", "TV"),
                ("book", "Books"),
            ),
            accents={
                "all": "anime",
                "anime": "anime",
                "film": "screen",
                "tv": "screen",
                "book": "books",
            },
        )
        self.filters.set_value("all")
        self.filters.changed.connect(self._filter_changed)
        self.layout().insertWidget(1, self.filters, 0, Qt.AlignmentFlag.AlignLeft)

    def set_profile(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        self.filters.set_value(ui_state.mix_filter(profile_id))
        self.set_recs([], False)

    def set_recs(self, recs: list[Rec], has_run: bool) -> None:
        self.all_recs = recs
        self.has_run = has_run
        self._apply_filter()

    def shown_recs(self) -> list[Rec]:
        return self.all_recs

    def _filter_changed(self, choice: str) -> None:
        ui_state.set_mix_filter(self.profile_id, choice)
        self._apply_filter()
        if self._ctx is not None:
            self.render(self._ctx, self._on_open, self._on_dismiss)

    def _apply_filter(self) -> None:
        choice = self.filters.value()
        shown = [rec for rec in self.all_recs if choice == "all" or rec.kind == choice]
        before = self.surprise
        self.surprise = next((rec for rec in shown if rec.facts.get("outside_usual")), None)
        super().set_recs([rec for rec in shown if not rec.facts.get("outside_usual")], self.has_run)
        if self.surprise != before:
            # The grid may be the same picks, but the card above it is not (a dismissed
            # surprise would otherwise stay on screen until something else changed).
            self.dirty = True

    def render(
        self, ctx: AppContext, on_open, on_dismiss, first: int | None = None, eager: bool = True
    ) -> None:
        if self.surprise_card is not None:
            self.layout().removeWidget(self.surprise_card)
            self.surprise_card.deleteLater()
            self.surprise_card = None
        super().render(ctx, on_open, on_dismiss, first, eager)
        if self.surprise is not None:
            card = OutsideCard(ctx, self.surprise)
            card.opened.connect(on_open)
            card.dismissed.connect(on_dismiss)
            self.layout().insertWidget(2, card)
            self.surprise_card = card
        elif not self.recs and self.all_recs:
            self.empty.setText("No picks in this filter yet. Choose All to see the other media.")


class ListSwitch(Segmented):
    """The list pills wrap on a narrow page, keeping the same selection and colors."""

    def __init__(self) -> None:
        super().__init__(LISTS, accents=SWITCH_ACCENTS)
        outer = self.layout()
        while outer.count():
            outer.takeAt(0)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(0)
        self.rows.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self.rows)
        self.wrap_width = 900
        self._lines = []
        self.reflow(self.wrap_width)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        buttons = getattr(self, "buttons", {})
        return QSize(
            max((b.minimumWidth() for b in buttons.values()), default=0) + 2 * self.MARGIN,
            self.height(),
        )

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(
            min(
                self.wrap_width,
                sum(b.minimumWidth() for b in self.buttons.values()) + 2 * self.MARGIN,
            ),
            self.minimumHeight(),
        )

    def set_text(self, key: str, text: str) -> None:
        super().set_text(key, text)
        self.reflow(self.wrap_width)

    def reflow(self, width: int) -> None:
        self.wrap_width = max(width, 1)
        groups, used = [], 0
        for key, button in self.buttons.items():
            size = button.minimumWidth()
            if not groups or used + size > self.wrap_width - 2 * self.MARGIN:
                groups.append([])
                used = 0
            groups[-1].append(key)
            used += size
        if groups == getattr(self, "_groups", None):
            # The same buttons on the same rows: every resize frame used to rebuild them.
            self.setMaximumWidth(self.wrap_width)
            self._move_pill(animate=False)
            return
        self._groups = groups
        while self.rows.count():
            old = self.rows.takeAt(0).layout()
            while old.count():
                old.takeAt(0)
            old.deleteLater()
        self._lines = []
        for keys in groups:
            line = QHBoxLayout()
            line.setSpacing(0)
            line.setContentsMargins(0, 0, 0, 0)
            for key in keys:
                line.addWidget(self.buttons[key])
            line.addStretch()
            self.rows.addLayout(line)
            self._lines.append(line)
        height = max(b.sizeHint().height() for b in self.buttons.values())
        self.setFixedHeight(len(self._lines) * height + 2 * self.MARGIN)
        self.setMaximumWidth(self.wrap_width)
        self.layout().activate()
        self.updateGeometry()
        self._move_pill(animate=False)


@dataclass
class Dismissal:
    """One Not interested on its way: the fade and the write finish in either order."""

    profile_id: str
    title: str
    tile: QWidget | None
    faded: bool = False
    error: str | None = None  # None while the write runs, "" once it committed
    tab: QWidget | None = None  # the list the tile was in
    item_key: str = ""

    def tile_gone(self) -> bool:
        """A redraw replaced the tile while it faded; its fade ended with it, so the
        fade's own callback never comes."""
        if self.tab is None or self.tile is None:
            return False
        return self.tile not in self.tab.tiles

    def restore_tile(self) -> None:
        """The write failed: the faded tile shows again (it stays in the grid)."""
        if self.tile is not None:
            with contextlib.suppress(RuntimeError):  # rebuilt meanwhile
                self.tile.setGraphicsEffect(None)


def read_lists(conn) -> SimpleNamespace:
    """The latest saved list of each kind, with the notes' numbers (no Qt: it runs on a
    worker's thread)."""
    lists, pools, tunings = {}, {}, {}
    count = settings.get(conn, "rec_count")
    for kind, _title in LISTS:
        pool, metrics, created = recommend.latest_pool(conn, kind)
        tunings[kind] = tuning.load(conn, kind)
        pools[kind] = pool
        recs = tuning.apply(kind, pool, tunings[kind], count) if created is not None else pool
        accuracy = None
        if created is not None and kind in ("anime", "film", "tv", "book"):
            model = metrics.get("selected_model", {}).get("name", "usual")
            accuracy = comparison.saved_accuracy(conn, kind, model)
        lists[kind] = (recs, metrics, created, accuracy)
    return SimpleNamespace(
        lists=lists,
        pools=pools,
        tunings=tunings,
        count=count,
        stored=tuning_panel.stored_settings(conn),
        withheld=any(recommend.withheld(conn, k) for k in ("anime", "everything", "film", "tv")),
        scope=settings.lastfm_scope_note(conn),
        tz_name=settings.get(conn, "timezone"),
    )


def _find_like_at(
    path: Path, profile_id: str, generation: int, medium: str, key: str, title: str,
    store, client_factory, now,
):  # fmt: skip
    """On the worker's thread, with its own connection: More like this for one seed."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise profiles.ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        found = more_like.find(
            conn, profile_id, medium, key, title,
            store=store, client_factory=client_factory, now=now,
        )  # fmt: skip
        return generation, profile_id, found
    finally:
        conn.close()


def _read_lists_at(path: Path, generation: int, profile_id: str):
    """On the worker's thread, with its own connection."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise profiles.ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        return generation, profile_id, read_lists(conn)
    finally:
        conn.close()


class ForYouPage(LazyPage, QWidget):
    refresh_started = Signal()
    refresh_finished = Signal(dict)
    hidden_changed = Signal()  # "Not interested" hid something
    settings_saved = Signal(list)  # the Tune panel saved list settings: recompute

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.worker: RecsWorker | None = None
        self.fetching = False  # True while a refresh calls the APIs (minutes, not a second)
        self.is_blocked = lambda: False  # the main window points this at "is a sync running?"
        self.withheld = False  # a saved list is held back until it's recomputed
        self.read_worker: CallWorker | None = None  # the lists being read
        self._generation = 0  # moves on whenever a read answers for an older request
        self._prebuilding = False
        self._rebuilt: set[str] = set()  # profiles whose held-back lists were recomputed
        self.pools: dict[str, list[Rec]] = {}  # each list's saved pool, for the Tune panel
        self.tunings: dict[str, tuning.Tuning] = {}
        self.count = 0  # cards per list
        self.stored: dict[str, object] = {}  # the panel's list settings as saved
        self._tuned_kinds: set[str] = set()  # lists whose controls wait to be saved
        # Every list whose controls moved on this profile: a read that began before their
        # save was written would bring back the old ones, so these win over what is read.
        self._moved: dict[str, tuning.Tuning] = {}
        self._like_generation = 0  # moves on with each More like this, so a late one is dropped
        self.like_worker: CallWorker | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.PAGE_MARGINS)
        layout.setSpacing(theme.PAGE_SPACING)
        top = QHBoxLayout()
        top.addWidget(page_title("For You"))
        top.addStretch()
        self.updated = label("", role="muted")
        top.addWidget(self.updated)
        self.tune_button = QPushButton("Tune")
        self.tune_button.setCheckable(True)
        self.tune_button.setToolTip(
            plain_tip("Reorder and filter this list, and change its settings.")
        )
        self.tune_button.toggled.connect(self.show_tuning)
        top.addWidget(self.tune_button)
        self.refresh_button = QPushButton("Refresh recommendations")
        self.refresh_button.setProperty("role", "primary")
        self.refresh_button.clicked.connect(lambda: self.start_refresh())
        top.addWidget(self.refresh_button)
        layout.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.status = label("", role="muted", wrap=True)
        self.status.setVisible(False)  # no empty band above the tabs
        layout.addWidget(self.status)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)  # no frame: the cards are the surface
        self.tabs.tabBar().setDrawBase(False)
        self.lists: dict[str, RecList] = {}
        for kind, title in LISTS:
            tab = MixedList() if kind == "everything" else RecList(kind)
            tab.on_more_like = self.more_like
            tab.back.connect(partial(self.end_more_like, kind))
            self.lists[kind] = tab
            self.tabs.addTab(tab, title)
        self.tabs.currentChanged.connect(lambda _: self._render_current())
        self.tabs.currentChanged.connect(lambda _: self._fill_panel())
        # The lists switch with the app's pill switch (2.4), lit in each medium's color;
        # the tab bar stays hidden and the two follow each other.
        self.tabs.tabBar().hide()
        self.switch = ListSwitch()
        self.switch.changed.connect(self._switch_to)
        self.tabs.currentChanged.connect(self._follow_tab)
        self.switch.set_value(LISTS[0][0])
        layout.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignLeft)
        self.panel = tuning_panel.TuningPanel()
        self.panel.setVisible(False)  # until Tune is pressed
        self.panel.tuned.connect(self._tuned)
        self.panel.settings_changed.connect(self._settings_from_panel)
        layout.addWidget(self.panel)
        layout.addWidget(self.tabs, 1)
        self._apply_timer = QTimer(self)  # a slider's reorders wait for its next move
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(tuning_panel.APPLY_MS)
        self._apply_timer.timeout.connect(self._show_tuned)
        self._save_timer = QTimer(self)  # and are saved a moment after the last one
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self._save_tuning)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self.switch.reflow(max(self.width() - 56, 1))

    def _switch_to(self, kind: str) -> None:
        self.tabs.setCurrentWidget(self.lists[kind])

    def current_kind(self) -> str:
        index = self.tabs.currentIndex()
        return LISTS[index][0] if 0 <= index < len(LISTS) else LISTS[0][0]

    def _follow_tab(self, index: int) -> None:
        kind = LISTS[index][0] if 0 <= index < len(LISTS) else None
        if kind is not None and self.switch.value() != kind:
            self.switch.set_value(kind)

    # -- data ---------------------------------------------------------------

    def set_profile(self, profile_id: str | None) -> None:
        self.panel.flush()  # both saved under the profile they were moved on, before it changes
        self._save_tuning()
        self._moved.clear()
        self.profile_id = profile_id
        self._like_generation += 1  # another profile's More like this never lands here
        for tab in self.lists.values():
            tab.end_like()
        self.lists["everything"].set_profile(profile_id)
        self.say("")
        self.reload()

    def lazy_refresh(self) -> None:  # LazyPage: after a sync, when it is the page in front
        self.reload()

    def refresh_in_front(self) -> None:  # LazyPage: after a sync, or stale and just shown
        if self.reload_async() is None:
            self.reload()

    @profile_guard
    def reload(self) -> None:
        """Read the latest saved lists and show them now, on this thread. Cards are rebuilt
        when their tab is shown."""
        if not self.profile_id:
            return
        self._generation += 1  # an answer still on its way is older than this
        conn = self.ctx.connect(self.profile_id)
        try:
            data = read_lists(conn)
        finally:
            conn.close()
        self._apply(data)

    def reload_async(self) -> CallWorker | None:
        """Read the lists on a worker thread and show them when they arrive. The page keeps
        what it showed last meanwhile (eight reads and the accuracy checks held the window
        for a moment on every visit after a sync)."""
        if not self.profile_id or not self.ctx.may_start_job(self.profile_id):
            return None
        self._generation += 1
        path = profiles.db_path(self.profile_id)  # resolved here, on the UI thread
        worker = CallWorker(partial(_read_lists_at, path, self._generation, self.profile_id))
        worker.profile_id = self.profile_id  # deleting the profile waits for it
        worker.done.connect(self._lists_read)  # a bound method: Qt drops it with the window
        self.read_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _lists_read(self, result, error: str) -> None:
        if error or result is None:
            gone = self.profile_id and not profiles.exists(self.profile_id)
            if gone and self.ctx.on_profile_gone is not None:
                self.ctx.on_profile_gone(self.profile_id)
            return  # the page keeps what it shows
        generation, profile_id, data = result
        if generation != self._generation or profile_id != self.profile_id:
            return  # a newer read, or another profile's
        self._apply(data)

    def _apply(self, data) -> None:
        # Controls moved since the read began are the newest word: they stay, and are saved.
        pending = dict(self._moved)
        self._save_tuning()
        self.pools, self.count, self.stored = data.pools, data.count, data.stored
        self.tunings = {**data.tunings, **pending}
        newest = None
        for kind, title in LISTS:
            recs, metrics, created, accuracy = data.lists[kind]
            if kind in pending and created is not None:
                recs = tuning.apply(kind, self.pools[kind], pending[kind], self.count)
            self.lists[kind].set_recs(recs, created is not None)
            index = self.tabs.indexOf(self.lists[kind])
            # "Anime · 30": the count after a dot, like the rest of the app (2.4).
            text = f"{title} · {len(recs)}" if created else title
            self.tabs.setTabText(index, text)
            self.switch.set_text(kind, text)
            if kind in ("anime", "film", "tv", "book"):
                self.lists[kind].set_note(
                    model_note(kind, metrics, accuracy) if created else "",
                    plain_tip(model_tip(kind, metrics, accuracy)) if created else "",
                )
            if kind == "everything":
                self.lists[kind].set_note(mixed_note(metrics) if created else "")
            newest = max(filter(None, (newest, created)), default=None)
        self.withheld = data.withheld
        for kind in ("music_discover", "music_rediscover"):
            self.lists[kind].set_note(f"Based on Last.fm plays. {data.scope}")
        self.updated.setText(
            f"Updated {local_time.describe(newest, data.tz_name, self.ctx.now())}"
            if newest
            else "Never refreshed"
        )
        self._render_current()
        self._fill_panel()
        self._prebuild_later()
        self.rebuild_withheld()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self.rebuild_withheld()

    def rebuild_withheld(self) -> None:
        """A stale list comes back from the cache once while this page is in front.

        This includes old cross-media runs and adult-visibility changes.
        """
        if (
            self.withheld
            and self.profile_id not in self._rebuilt
            and self.isVisibleTo(self.window())
            and self.start_refresh(fetch=False) is not None
        ):
            self._rebuilt.add(self.profile_id)

    # -- tuning -----------------------------------------------------------------

    def show_tuning(self, shown: bool) -> None:
        """Open or close the Tune panel (the Tune button)."""
        if self.tune_button.isChecked() != shown:
            self.tune_button.setChecked(shown)  # comes back here through toggled
            return
        if not shown:
            self.panel.flush()
        self.panel.setVisible(shown)
        self._fill_panel()

    def _fill_panel(self) -> None:
        if not self.panel.isVisibleTo(self):
            return
        kind = self.current_kind()
        title = dict(LISTS)[kind]
        pool = self.pools.get(kind, [])
        current = self.tunings.get(kind) or tuning.defaults(kind)
        self.panel.show_list(kind, title, pool, current, self.stored)
        self.panel.set_counts(len(self.lists[kind].shown_recs()), len(pool))

    def _tuned(self, kind: str, value: tuning.Tuning) -> None:
        """A control moved: reorder from the saved pool now, save a moment later."""
        self.tunings[kind] = value
        self._moved[kind] = value
        self._tuned_kinds.add(kind)
        self._apply_timer.start()
        self._save_timer.start()

    def _show_tuned(self) -> None:
        kind = self.current_kind()
        pool = self.pools.get(kind)
        if pool is None or kind not in self.tunings:
            return
        tab = self.lists[kind]
        has_run = tab.has_run or bool(pool)
        recs = tuning.apply(kind, pool, self.tunings[kind], self.count)
        tab.set_recs(recs, has_run)
        title = dict(LISTS)[kind]
        text = f"{title} · {len(recs)}" if has_run else title
        self.tabs.setTabText(self.tabs.indexOf(tab), text)
        self.switch.set_text(kind, text)
        self._render_current()
        self.panel.set_counts(len(tab.shown_recs()), len(pool))

    def _save_tuning(self) -> None:
        self._save_timer.stop()
        if not self.profile_id or not self._tuned_kinds:
            self._tuned_kinds.clear()
            return
        for kind in sorted(self._tuned_kinds):
            self.ctx.writes.submit(
                self.profile_id,
                partial(tuning.save, kind=kind, tuning=self.tunings[kind]),
                owner=self,
                failure="Couldn't save the Tune controls.",
            )
        self._tuned_kinds.clear()

    def _settings_from_panel(self, values: dict) -> None:
        """List settings changed in the panel: saved, then the lists rebuilt from the
        cache, as Save in Settings did."""
        if not self.profile_id:
            return
        profile_id = self.profile_id
        self.ctx.writes.submit(
            profile_id,
            partial(tuning_panel.write_settings, values=values),
            partial(self._panel_settings_written, profile_id, values),
            owner=self,
            failure="Couldn't save the list settings.",
        )

    def _panel_settings_written(self, profile_id: str, values: dict, _result, error: str) -> None:
        if profile_id != self.profile_id:
            return
        if error:  # the panel shows what is saved, so the same change can be tried again
            self.panel.show_settings(self.stored)
            return
        self.stored.update(tuning_panel.typed_settings(values))
        self.say("Rebuilding the lists with your new settings.")
        self.settings_saved.emit(sorted(values))

    def say(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _render_current(self) -> None:
        tab = self.tabs.currentWidget()
        if isinstance(tab, RecList) and tab.dirty:
            tab.render(self.ctx, self.open_link, self.dismiss)
        elif isinstance(tab, RecList):
            tab.ensure_front()

    def _prebuild_later(self) -> None:
        """The lists that are not in front get their tiles made in the background, a few a
        tick, so switching to one shows a finished grid at once."""
        if not self._prebuilding:
            self._prebuilding = True
            QTimer.singleShot(0, self, self._prebuild)

    def _prebuild(self) -> None:
        self._prebuilding = False
        front = self.tabs.currentWidget()
        if not isinstance(front, RecList) or front.dirty or self.ctx.closing:
            return
        for tab in self.lists.values():
            if tab is front or not tab.dirty:
                continue
            # They take the front list's size, so their pictures are asked for at the size
            # they will be shown at and nothing is resized when the tab opens.
            if not tab.tile_width and front.tile_width:
                tab.tile_width = front.tile_width
                tab.view = QSize(front.view)
                tab.columns = front.columns
            tab.render(self.ctx, self.open_link, self.dismiss, first=0, eager=False)

    # -- more like this -----------------------------------------------------

    def more_like(self, medium: str, key: str, title: str) -> CallWorker | None:
        """Show what's like one title or artist in its medium's tab, in place of the list
        (taste.recommend.more_like). Read, and asked for when nothing is saved, on a worker
        thread; the tab says it is looking meanwhile."""
        if medium not in more_like.LIST_KIND or not self.profile_id:
            return None
        if not self.ctx.may_start_job(self.profile_id):
            return None
        kind = more_like.LIST_KIND[medium]
        self._like_generation += 1
        self.show_tuning(False)  # the Tune panel is the list's, not these results'
        for other, tab in self.lists.items():
            if other != kind and tab.end_like():
                tab.dirty = True
        tab = self.lists[kind]
        noun = more_like.NOUNS[medium]
        tab.start_like(title, f"Finding {noun} like {title}…")
        self._switch_to(kind)
        self._render_current()
        worker = CallWorker(
            partial(
                _find_like_at,
                profiles.db_path(self.profile_id),  # resolved here, on the UI thread
                self.profile_id,
                self._like_generation,
                medium,
                key,
                title,
                self.ctx.store,
                self.ctx.client_factory,
                self.ctx.now(),
            )
        )
        worker.profile_id = self.profile_id  # deleting the profile waits for it
        worker.done.connect(self._like_found)  # a bound method: Qt drops it with the window
        self.like_worker = worker
        self.ctx.track(worker)
        worker.start()
        return worker

    def _like_found(self, answer, error: str) -> None:
        worker = self.sender()
        if worker is not None and worker is not self.like_worker:
            return  # an older one: its failure must not end the search that replaced it
        if answer is None:
            if not error:
                return
            tab = next((t for t in self.lists.values() if t.like is not None), None)
            if tab is not None:
                tab.show_like([], "Couldn't look that up. Try again in a moment.")
                self._render_current()
            return
        generation, profile_id, result = answer
        if generation != self._like_generation or profile_id != self.profile_id:
            return  # a newer More like this, or another profile's
        tab = self.lists[result.list_kind]
        if tab.like is None:
            return  # Back was pressed meanwhile
        tab.show_like(result.recs, more_like.note(result))
        self._render_current()

    def end_more_like(self, kind: str) -> None:
        """Back to For You: the list as it was (and as reloads kept it)."""
        self._like_generation += 1
        if self.lists[kind].end_like():
            self._render_current()

    # -- actions ------------------------------------------------------------

    def open_link(self, url: str | None) -> bool:
        link = safe_link(url)
        if link:
            QDesktopServices.openUrl(QUrl(link))
        return link is not None

    def dismiss(self, list_kind: str, item_key: str) -> None:
        """Hide a suggestion for good. Its tile fades out at once; the write runs off the
        UI thread (a sync may hold the database), and the grid closes up once both the
        fade and the write are done. A failed write brings the tile back."""
        if not self.profile_id:
            return
        kind = list_kind if list_kind in ("anime", "film", "tv", "book", "everything") else "artist"
        tab = self.lists[list_kind]
        pool = tab.all_recs if isinstance(tab, MixedList) else tab.recs
        hidden = next((r.title for r in pool if r.item_key == item_key), "")
        state = Dismissal(
            self.profile_id, hidden, tab.tile_for(item_key), tab=tab, item_key=item_key
        )
        # The title as shown, so Settings' Hidden picks can name it later.
        self.ctx.writes.submit(
            self.profile_id,
            partial(recommend.dismiss, kind=kind, item_key=item_key, title=hidden),
            partial(self._dismiss_written, state),
            owner=self,
            failure=f"Couldn't hide {hidden or 'that pick'}.",
        )
        if state.error is not None:
            return  # refused at once; the follow-up already put things back
        if state.tile is None:
            state.faded = True
        else:
            motion.fade_out(state.tile, partial(self._dismiss_faded, state))

    def _dismiss_faded(self, state: Dismissal) -> None:
        state.faded = True
        if state.error:
            state.restore_tile()  # the write failed while it faded
        self._close_up(state)

    def _dismiss_written(self, state: Dismissal, _result, error: str) -> None:
        state.error = error
        if error:
            state.restore_tile()
            return
        self.hidden_changed.emit()
        if state.tile_gone():
            state.faded = True  # a refresh redrew the list mid-fade
        if state.profile_id == self.profile_id:
            self.say(f"Hidden {state.title}. It won't be suggested again.")
        self._close_up(state)

    def _close_up(self, state: Dismissal) -> None:
        """Reload once the tile is gone from view and the hide is saved."""
        if state.faded and state.error == "" and state.profile_id == self.profile_id:
            if isinstance(state.tab, RecList) and state.tab.like is not None:
                state.tab.drop(state.item_key)  # a More like this result: gone from it too
            self.refresh_in_front()  # read on a worker: eight reads held the window

    # -- refreshing ---------------------------------------------------------

    def is_refreshing(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def is_fetching(self) -> bool:
        return self.is_refreshing() and self.fetching

    def set_blocked(self, blocked: bool) -> None:
        self.refresh_button.setEnabled(not blocked and not self.is_refreshing())
        if blocked and not self.is_refreshing():
            self.refresh_button.setToolTip("Wait for the sync to finish.")
        else:
            self.refresh_button.setToolTip("")

    def start_refresh(self, fetch: bool = True) -> RecsWorker | None:
        if not self.profile_id or self.is_refreshing() or self.is_blocked():
            return None
        if not self.ctx.may_start_job(self.profile_id):
            return None  # closing (a thread started now would outlive the window), or gone
        self.refresh_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.say(
            "Fetching what recommendations need. The first time can take 10 minutes or more."
            if fetch
            else "Recomputing recommendations."
        )
        kwargs = dict(self.ctx.recs_kwargs)
        kwargs["fetch"] = fetch
        self.fetching = fetch
        self.worker = RecsWorker(self.profile_id, self.ctx.store, self.ctx.client_factory, kwargs)
        self.worker.message.connect(self._on_message)
        # Each saved list reads them again, off the UI thread (a refresh saves several).
        self.worker.updated.connect(self.refresh_in_front)
        self.worker.done.connect(self._on_done)
        self.worker.start()
        self.refresh_started.emit()
        return self.worker

    def _on_message(self, message: str) -> None:
        self.say(message.removeprefix("Recommendations: "))
        counts = progress_counts(message)
        if counts:
            done, total = counts
            self.progress.setRange(0, total)
            self.progress.setValue(done)

    def _on_done(self, counts: dict) -> None:
        worker = self.sender() or self.worker
        worker.wait()
        if worker is not self.worker:
            # A refresh that ended just before another one started: the thread was done,
            # so is_refreshing let the next one in before this result arrived. Waiting on
            # self.worker here froze the window until the new refresh finished.
            return
        self.progress.setVisible(False)
        self.refresh_button.setEnabled(not self.is_blocked())
        if not counts:
            self.say(
                (self.status.text() + " " if self.status.text() else "")
                + "Whatever was fetched is kept; the next refresh continues."
            )
        self.refresh_in_front()  # the lists are read off the UI thread, like each save
        self.refresh_finished.emit(counts)


def mixed_note(metrics: dict) -> str:
    if not metrics.get("cross_media"):
        return "Refresh recommendations to build cross-media picks."
    mode = settings.MIX_BALANCE.get(metrics.get("balance"), "Balanced")
    return (
        "These picks have things in common with titles you liked in your other lists. "
        f"Each score is guessed the same way as on that list. {mode} order."
    )


def model_note(kind: str, metrics: dict, accuracy: dict | None = None) -> str:
    """Describe the saved model using the same held-out words as the startup question."""
    model = metrics.get("selected_model", {}).get("name", "usual")
    title = settings.REC_MODELS.get(model, "Selected model")
    prefix = f"Auto chose {title}" if metrics.get("auto") else title
    if accuracy is None:
        return f"{prefix}: recompute this list to check its accuracy."
    text = comparison.accuracy_text(kind, accuracy)
    if accuracy.get("within_one") is None:
        count = accuracy.get("count", 0)
        noun = "title" if count == 1 else "titles"
        return f"{prefix}: {count} rated {noun}. {text}"
    verdict = comparison.VERDICT_TEXT.get(accuracy.get("verdict"), "") if model != "usual" else ""
    verdict = verdict[:1].upper() + verdict[1:]
    return f"{prefix}: {text}" + (f" {verdict}." if verdict else "")


def model_tip(kind: str, metrics: dict, accuracy: dict | None = None) -> str:
    note = model_note(kind, metrics, accuracy)
    if accuracy is None:
        return note + " No current held-out check is saved for this model."
    if accuracy.get("within_one") is None:
        return note + " Each list needs at least 20 eligible ratings for this check."
    return (
        note + f" Checked on {accuracy['count']} ratings using the same five folds as the lab. "
        "Each prediction is fitted without that title's score."
    )
