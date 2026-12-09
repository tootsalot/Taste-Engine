"""The sheet a search result opens: one title, book, artist, or track in full.

It looks like the chart details sheet (taste.desktop.details_dialog) and loads the same
way: a worker thread reads the card with its own database connection while the sheet is
already up with the name and picture, so it never waits on the database. A title shows its
poster, my score against the crowd's, status and dates, and its synopsis where one is
cached (fetched when the sheet opens, taste.about); an artist shows a cover, my plays,
first and last played, and top tracks and albums (a top track opens its own sheet over
this one); a book shows its author, stars, pages, and read dates. A chart's list opens the
same sheet for one of its rows (`open_row_details`). Everything is plain text, and the link
goes through the same check as For You's (only https to the services the data came from).
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from taste import about, db, item_details, profiles
from taste.desktop import motion, theme
from taste.desktop.art import ArtTile
from taste.desktop.context import AppContext
from taste.desktop.details_dialog import DetailRow, _read
from taste.desktop.for_you import safe_link
from taste.desktop.sheets import CLOSE_ROOM, Sheet
from taste.desktop.widgets import ACCENTS, Card, heading, label, section
from taste.desktop.workers import CallWorker
from taste.details import Row
from taste.recommend import more_like
from taste.search import Hit, shown_title

POSTER = QSize(112, 160)  # titles and books
SQUARE = QSize(128, 128)  # artists and tracks
WIDTH, HEIGHT = 560, 700
# The accent of a medium's window: its picture's placeholder and the link button.
ACCENT_NAME = {
    "anime": "anime",
    "film": "screen",
    "tv": "screen",
    "book": "books",
    "artist": "music",
    "track": "music",
}
KIND = {"anime": "anime", "film": "screen", "tv": "screen", "book": "books"}


def open_safe_link(url: str | None) -> bool:
    """Open `url` in the browser when it is an https link to one of the services the
    app's data comes from; anything else is ignored."""
    link = safe_link(url)
    if link:
        QDesktopServices.openUrl(QUrl(link))
    return link is not None


def _describe(path: Path, hit: Hit):
    """On the worker's thread: the card, or None when it is gone or may not be shown."""
    return _read(path, partial(item_details.describe, medium=hit.medium, key=hit.key))


def _fetch_about(path: Path, profile_id: str, hit: Hit, store, client_factory, now):
    """On the worker's thread, with its own connection: ask the service for the text this
    sheet is missing (taste.about), save it, and return what is stored."""
    if not path.is_file():  # deleted since: connecting would create an empty database
        raise profiles.ProfileError("the profile was deleted")
    conn = db.connect(path, setup=False)
    try:
        return about.fetch(
            conn,
            profile_id,
            hit.medium,
            hit.key,
            store=store,
            client_factory=client_factory,
            now=now,
        )
    finally:
        conn.close()


class ItemDialog(Sheet):
    """A sheet over the dimmed page: Esc, the x, or a click outside closes it."""

    def __init__(
        self, ctx: AppContext, profile_id: str, hit: Hit, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.hit = hit
        self.loaded = False  # the card (or the failure) is in
        self.profile_id = profile_id
        # Where the About text is: "" (no About block), "loading", "found", "none" (the
        # service has no text), or "unavailable" (it could not be asked).
        self.about_state = ""
        self.about_label: QLabel | None = None
        self.link: str | None = None
        self.rows: list[DetailRow] = []
        self.opened: ItemDialog | None = None  # what a row opened last (tests look at it)
        self.section_titles: list = []
        self.setWindowTitle(hit.title)
        self.resize(WIDTH, HEIGHT)
        self.set_preferred(QSize(WIDTH, HEIGHT))
        self.setMinimumSize(440, 420)
        accent = ACCENT_NAME.get(hit.medium, "anime")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.DIALOG_MARGINS)
        layout.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(18)
        layout.addLayout(top)
        square = hit.medium in ("artist", "track")
        self.art = ArtTile(
            ctx.art,
            SQUARE if square else POSTER,
            radius=10,
            accent=ACCENTS.get(accent, theme.LILAC),
        )
        top.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(6)
        top.addLayout(words, 1)
        self.heading = heading(shown_title(hit.title), theme.DIALOG_TITLE_PX)
        self.heading.setWordWrap(True)
        self.heading.setContentsMargins(0, 0, CLOSE_ROOM - 16, 0)  # the x is up there
        words.addWidget(self.heading)
        self.subtitle = label("Loading…", role="muted", wrap=True)
        words.addWidget(self.subtitle)
        self.facts = QGridLayout()
        self.facts.setHorizontalSpacing(14)
        self.facts.setVerticalSpacing(4)
        self.facts.setColumnStretch(1, 1)
        words.addLayout(self.facts)
        words.addStretch(1)
        self.art.set_art(hit.art, hit.title)  # after it has a parent: no stray window

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        layout.addWidget(self.scroll, 1)
        self.card = Card()
        self.card.body.setSpacing(10)
        holder = QWidget()  # the card keeps the height of what is in it
        held = QVBoxLayout(holder)
        held.setContentsMargins(0, 0, 0, 0)
        held.addWidget(self.card)
        held.addStretch(1)
        self.scroll.setWidget(holder)
        self.card.setVisible(False)  # until there is something to put in it

        self.note = label("", role="caption", wrap=True)
        layout.addWidget(self.note)
        self.note.setVisible(False)
        buttons = QHBoxLayout()
        self.link_button = QPushButton("Open")
        self.link_button.setProperty("role", "primary")
        self.link_button.setProperty("accent", accent)
        self.link_button.setEnabled(False)
        self.link_button.clicked.connect(self._open_link)
        buttons.addWidget(self.link_button)
        self.more_button: QPushButton | None = None
        if hit.medium in more_like.MEDIA and ctx.on_more_like is not None:
            self.more_button = QPushButton("More like this")
            self.more_button.clicked.connect(self._more_like)
            buttons.addWidget(self.more_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.link_button.setVisible(False)

        # Resolved here, on the UI thread: a data folder that changes under the worker
        # (a test ending) can't send it to another file.
        worker = CallWorker(partial(_describe, profiles.db_path(profile_id), hit))
        worker.done.connect(self._on_loaded)  # a bound method: Qt drops it with the dialog
        worker.profile_id = profile_id  # deleting the profile waits for it (it holds the file)
        ctx.track(worker)  # so closing the app waits for it, even if this dialog is gone
        worker.start()

    def _on_loaded(self, card: item_details.Card | None, error: str) -> None:
        self.loaded = True
        if error:
            self.subtitle.setText("Couldn't load this. Close it and try again in a moment.")
            return
        if card is None:
            self.subtitle.setText("This isn't in your library any more.")
            return
        self.show_card(card)

    def show_card(self, card: item_details.Card) -> None:
        self.setWindowTitle(card.title)
        self.heading.setText(shown_title(card.title, [self.hit.title]))
        self.subtitle.setText(card.subtitle)
        self.art.set_art(card.art, card.title)
        for row, (name, value) in enumerate(card.facts):
            key = label(name, role="muted")
            key.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            text = label(value, wrap=True)
            self.facts.addWidget(key, row, 0, Qt.AlignmentFlag.AlignTop)
            self.facts.addWidget(text, row, 1)
        body = self.card.body
        has_about = bool(card.about or card.about_missing or card.about_fetch)
        if has_about:
            self._show_about(card)
        kind = KIND.get(card.medium, "music")
        for part in card.sections:
            title = section(part.title)
            self.section_titles.append(title)
            body.addWidget(title)
            for row in part.rows:
                widget = DetailRow(self.ctx, kind, row)
                widget.picked.connect(self.open_row)  # a top track opens its own details
                body.addWidget(widget)
                widget.show()
                self.rows.append(widget)
        self.card.setVisible(has_about or bool(card.sections))
        self.note.setText(card.note)
        self.note.setVisible(bool(card.note))
        self.link = safe_link(card.link)
        self.link_button.setText(card.link_label or "Open")
        self.link_button.setEnabled(self.link is not None)
        self.link_button.setVisible(self.link is not None)
        self.setAccessibleName(f"{card.title}. {card.subtitle}")

    def _show_about(self, card: item_details.Card) -> None:
        """The About block: the text when there is some, a short wait line while it is being
        fetched, else one quiet line, so every sheet has the same shape."""
        body = self.card.body
        self.about_heading = section(card.about_title)
        body.addWidget(self.about_heading)
        self.about_label = label(card.about, wrap=True)
        self.about_missing = card.about_missing
        self.about_title = card.about_title
        body.addWidget(self.about_label)
        if card.about:
            self.about_state = "found"
        elif card.about_fetch and self._start_about_fetch():
            self.about_state = "loading"
            self.about_label.setText("Loading the description…")
            self.about_label.setProperty("role", "caption")
            # Room for about three lines, so the text arriving doesn't shove what is below.
            self.about_label.setMinimumHeight(3 * self.about_label.fontMetrics().lineSpacing())
            self.about_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        else:
            self._show_no_about("unavailable" if card.about_fetch else "none")

    def _start_about_fetch(self) -> bool:
        """Start the worker that asks the service. False when it can't (closing, profile
        gone)."""
        ctx = self.ctx
        if not ctx.may_start_job(self.profile_id):
            return False
        # Resolved here, on the UI thread, like the card's worker.
        worker = CallWorker(
            partial(
                _fetch_about,
                profiles.db_path(self.profile_id),
                self.profile_id,
                self.hit,
                ctx.store,
                ctx.client_factory,
                ctx.now(),
            )
        )
        worker.done.connect(self._on_about)  # a bound method: Qt drops it with the dialog
        worker.profile_id = self.profile_id
        ctx.track(worker)
        worker.start()
        return True

    def _on_about(self, found: about.Found | None, error: str) -> None:
        label_ = self.about_label
        if label_ is None or self.about_state != "loading":
            return
        if found is not None and found.text:
            if found.title != self.about_title:
                self.about_heading.setText(found.title)
            self._set_about_text(found.text, "found")
        else:
            self._show_no_about(
                "none" if found is not None and not found.pending else "unavailable"
            )

    def _show_no_about(self, state: str) -> None:
        """The quiet line: the service has nothing ("none"), or couldn't be asked."""
        if self.about_label is None:
            return
        medium = self.hit.medium
        self._set_about_text(
            self.about_missing
            if state == "none"
            else about.UNREACHABLE.get(medium, self.about_missing),
            state,
        )

    def _set_about_text(self, text: str, state: str) -> None:
        """Put the About text in (fading in when it arrives late) and let go of the room kept
        for it."""
        label_ = self.about_label
        late = self.about_state == "loading"
        self.about_state = state
        label_.setProperty("role", "caption" if state != "found" else "")
        label_.setText(text)
        label_.setMinimumHeight(0)
        label_.style().unpolish(label_)  # the role changed: restyle
        label_.style().polish(label_)
        if late and state == "found":
            motion.fade_in([label_], stagger=False)

    def _open_link(self) -> None:
        open_safe_link(self.link)

    def _more_like(self) -> None:
        """For You's tab for this medium, showing what's like this one (the sheets close)."""
        if self.ctx.on_more_like is not None:
            # The card's own title once it has loaded, else the search result's.
            self.ctx.on_more_like(self.hit.medium, str(self.hit.key), self.windowTitle())

    def open_row(self, row: Row):
        """One of this sheet's rows (an artist's top track), opened over it."""
        self.opened = open_row_details(self.ctx, self, self.profile_id, row)
        return self.opened


def open_item(
    ctx: AppContext, parent: QWidget, profile_id: str | None, hit: Hit, over: bool = False
) -> ItemDialog | None:
    """Show one search result. None while the app is closing or the profile is gone.
    `over`: on top of the sheet that is open, which comes back when this one closes."""
    if not profile_id or not ctx.may_start_job(profile_id):
        return None
    dialog = ItemDialog(ctx, profile_id, hit, parent)
    dialog.open(over=over)
    return dialog


def open_row_details(
    ctx: AppContext, parent: QWidget, profile_id: str | None, row: Row
) -> ItemDialog | None:
    """The details of a row in a chart's list (or a details sheet's own list), as search
    shows them, opened over the sheet the row is in. None for a row with nothing to open."""
    if not row.medium or row.key is None:
        return None
    hit = Hit(row.medium, row.key, row.title, row.subtitle, row.art)
    return open_item(ctx, parent, profile_id, hit, over=True)
