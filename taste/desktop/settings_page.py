"""Settings: a row of tabs across the top and the chosen section's cards under it.

Sections: Sources (taste.desktop.sources_card), one per group of the settings registry
(Profile, Last.fm, Reports, Recommendations, Recaps, Syncing and storage), Display (how
much the app moves), Hidden picks, Backups, and About. The settings forms are generated
from the registry, one card per group, each setting a tile (settings_layout). A section's
cards are stacked, each as tall as its tiles. Simple hides the Advanced settings, and a
section with nothing left in it leaves the tabs.
"""

from __future__ import annotations

import os
import sys
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from taste import __version__, auto_backup, backup, db, local_time, profiles, settings
from taste.config import data_dir
from taste.desktop import motion, sheets, theme, ui_state
from taste.desktop.backup_sheet import check_off_the_ui_thread
from taste.desktop.context import AppContext, profile_guard
from taste.desktop.dialogs import ConfirmDeleteDialog
from taste.desktop.hidden_card import HiddenPicksCard
from taste.desktop.settings_layout import (
    CONTENT_MAX,
    FormCard,
    SectionTabs,
    SettingTile,
    WrapLabel,
    columns_for,
    help_text,
)
from taste.desktop.sources_card import USERNAMES, SourcesCard
from taste.desktop.widgets import (
    Card,
    ElidedLabel,
    ScrollArea,
    Segmented,
    card_title,
    label,
    page_title,
    plain_tip,
    section,
)
from taste.desktop.workers import BackupWorker, CallWorker
from taste.settings import SettingError

CACHE_SIZES = ((100, "100 MB"), (300, "300 MB"), (1000, "1 GB"))
# Recommendations moved to For You's Tune panel (5.1): its section is one card saying so.
MOVED_GROUP = "Recommendations"
FORM_SETTINGS = [
    f for f in settings.SETTINGS if f.group in settings.FORM_GROUPS and f.group != MOVED_GROUP
]
TMDB_LOGO_HEIGHT = 14  # the app's own logo is 30 px in the top bar
SAVED_TEXT = "Settings saved."
SAVED_MS = 6000  # how long it stays beside the Save button
DELETE_WAIT_MS = 5000  # a cancelled check stops between media, a recap between periods
CARD_PAD = theme.CARD_PADDING[0]
CREDITS = (
    "Built with Python and Qt for Python (PySide6, used under the LGPL 3.0), plus requests, "
    "keyring, python-dotenv, and tzdata. Fonts: Space Grotesk and Inter (SIL Open Font "
    "License). Anime data comes from MyAnimeList, music data from Last.fm, some artist "
    "photos from Deezer, books from Hardcover, and film and TV data "
    "from TMDB; Taste Engine isn't affiliated with any of them. This product uses the TMDB "
    "API but is not endorsed or certified by TMDB."
)


def section_key(group: str) -> str:
    """A registry group's section key: "Syncing and storage" is "syncing-and-storage"."""
    return group.lower().replace(" ", "-")


def build_sections() -> list[tuple[str, str]]:
    """(key, name) of every section, in order: Sources, the registry's groups (Backups
    among them: its card also holds the folder and the Back up and Restore tiles), then the
    cards that aren't settings of the registry."""
    return [
        ("sources", "Sources"),
        *((section_key(group), group) for group in settings.FORM_GROUPS),
        ("display", "Display"),
        ("hidden-picks", "Hidden picks"),
        ("about", "About"),
    ]


SECTIONS = build_sections()
SECTION_KEYS = [key for key, _ in SECTIONS]


def write_settings(conn, values: dict) -> None:
    """Save checked form values in one go (on the write queue's thread)."""
    with db.transaction(conn):
        for key, value in values.items():
            settings.set_value(conn, key, value)


def check_backup_folder(
    path: str | Path | None, default: Path, old: Path
) -> tuple[Path | None, str, bool]:
    """On a worker's thread: (the folder to use, or None and why not, whether the folder
    backups are leaving holds any). `path` None means the default folder, which needs no
    check. Everything that touches the disk is here."""
    if path is None or not str(path).strip():
        folder, problem = default, ""
    else:
        folder, problem = check_off_the_ui_thread(path)
    return folder, problem, folder is not None and auto_backup.has_backups(old)


class SettingsPage(QWidget):
    backup_folder_set = Signal(bool)  # a Change or Use default ended: whether it took
    profile_restored = Signal(str)
    transfer_busy = Signal()
    message = Signal(str)
    backup_now = Signal()  # Back up now was clicked (the main window runs it)
    profile_deleted = Signal(str)
    settings_saved = Signal(list)  # keys that changed
    open_tuning = Signal()  # the Recommendations card's button: For You's Tune panel

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.profile_id: str | None = None
        self.backup_worker: BackupWorker | None = None
        self.backup_folder_worker: CallWorker | None = None  # a chosen folder being checked
        self._transfer_active = False
        # Per profile, the values a save on its way will store.
        self._saving: dict[str, dict[str, object]] = {}
        self.is_busy = lambda: False  # the main window points this at "is a sync running?"
        self._stored: dict[str, object] = {}  # the saved values, to tell what was changed
        self._loading = False  # the form is being filled in, not edited

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*theme.PAGE_MARGINS)
        outer.setSpacing(theme.PAGE_SPACING)
        # The top line: the title, then (right) how the last save went, Save once something
        # changed, and the Simple | Advanced switch.
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(page_title("Settings"))
        self.settings_message = ElidedLabel("")
        self._saved_timer = QTimer(self)
        self._saved_timer.setSingleShot(True)
        self._saved_timer.setInterval(SAVED_MS)
        self._saved_timer.timeout.connect(self._clear_saved)
        self.settings_message.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        top.addWidget(self.settings_message, 1)
        self.save_button = QPushButton("Save settings")
        self.save_button.setProperty("role", "primary")
        self.save_button.clicked.connect(self.save_settings)
        top.addWidget(self.save_button)
        self.save_button.setVisible(False)  # until a field differs from what's saved
        self.mode_switch = Segmented([("simple", "Simple"), ("advanced", "Advanced")])
        self.mode_switch.setToolTip("Advanced adds report limits, sync, and storage settings.")
        self.mode_switch.changed.connect(self.set_mode)
        self.mode_buttons = self.mode_switch.buttons
        top.addWidget(self.mode_switch)
        outer.addLayout(top)

        # The tabs across the top (with the count of Advanced settings after them), and the
        # chosen section's cards under them.
        self.section_tabs = SectionTabs(SECTIONS)
        self.section_tabs.chosen.connect(self._section_chosen)
        self.hidden_note = label("", role="caption")
        self.section_tabs.add_note(self.hidden_note)
        outer.addWidget(self.section_tabs)
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        holder = QWidget()
        self.scroll.setWidget(holder)
        # The cards sit at the left under the tabs and never run wider than CONTENT_MAX;
        # whatever the window has beyond that is left bare, not stretched over.
        across = QHBoxLayout(holder)
        across.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        content.setMaximumWidth(CONTENT_MAX)
        across.addWidget(content, 1000)
        across.addStretch(1)
        self.pages = QVBoxLayout(content)
        self.pages.setContentsMargins(0, 0, 0, 0)
        self.pages.setSpacing(0)
        outer.addWidget(self.scroll, 1)
        self.section_widgets: dict[str, QWidget] = {}
        self.section_of: dict[str, str] = {}  # every registry setting -> its section's key

        # Every source in one card: keys, usernames, connecting, syncing
        self.sources = SourcesCard(ctx)
        self.sources_card = self.sources
        self._add_section("sources", [self.sources])
        for key in USERNAMES.values():
            self.section_of[key] = "sources"

        # Profile settings, generated from the registry, one card per group
        self.inputs: dict[str, QWidget] = {}
        self.descriptions: dict[str, QLabel] = {}
        self.rows: dict[str, SettingTile] = {}
        self.headings: list[str] = []
        self.heading_widgets: dict[str, FormCard] = {}  # a group's card
        self.group_of: dict[str, str] = {}
        self.form_cards: list[FormCard] = []  # the registry's cards
        self.tile_cards: list[FormCard] = []  # every card of tiles, those too
        for group in settings.FORM_GROUPS:
            if group == MOVED_GROUP:
                self._add_section(section_key(group), [self._moved_card()])
                continue
            fields = [f for f in FORM_SETTINGS if f.group == group]
            if not fields:
                continue
            rows = []
            for field in fields:
                widget = self._input_for(field)
                self.inputs[field.key] = widget
                self.group_of[field.key] = group
                self.section_of[field.key] = section_key(group)
                self.descriptions[field.key] = help_text(field.help)
                row = SettingTile(
                    field.label,
                    self.descriptions[field.key],
                    widget,
                    advanced=field.advanced,
                )
                self._watch(widget)
                self.rows[field.key] = row
                rows.append(row)
            if group == "Backups":
                rows.extend(self._backup_rows())
            card = self._tile_card(group, rows)
            self.headings.append(group)
            self.heading_widgets[group] = card
            self.form_cards.append(card)
            cards: list[QWidget] = [card]
            if group == "Profile":
                cards.append(self._delete_card())
            elif group == "Syncing and storage":
                cards.append(self._data_card())
            self._add_section(section_key(group), cards)

        # Display: how much the app moves (every profile, like the sidebar)
        self.appearance_card = self._display_card()
        self._add_section("display", [self.appearance_card])
        self.set_motion(motion.chosen(), remember=False)

        # What "Not interested" hid, with an Undo for each (both modes)
        self.hidden_picks = HiddenPicksCard(ctx)
        self._add_section("hidden-picks", [self.hidden_picks])

        self.about_card = self._about_card()
        self._add_section("about", [self.about_card])
        self.pages.addStretch(1)  # the cards keep their own height; the rest is bare

        self.mode = ""
        self.cell_columns = 0
        self.current_section = ""
        self.set_mode(ui_state.load().get("settings_mode", "simple"), remember=False)
        self.arrange(1000)
        self.scroll.viewport_resized.connect(self.arrange)
        wanted = ui_state.settings_section()
        self._show_section(wanted if wanted in self.section_tabs.shown() else "sources")

    # -- building -------------------------------------------------------------

    def _add_section(self, key: str, cards: list[QWidget]) -> None:
        """A section's cards, one above the other, each as tall as its contents."""
        widget = QWidget()
        column = QVBoxLayout(widget)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme.GAP)
        for card in cards:
            column.addWidget(card)
        self.pages.addWidget(widget)
        widget.setVisible(False)  # (in its layout first)
        self.section_widgets[key] = widget

    def _tile_card(self, title: str, rows: list[SettingTile]) -> FormCard:
        """A card of tiles; `arrange` gives every one the same number of columns."""
        card = FormCard(title, rows)
        self.tile_cards.append(card)
        return card

    def _moved_card(self) -> Card:
        card = Card()
        card.body.addWidget(card_title("Recommendations"))
        card.body.addWidget(
            label(
                "Recommendation settings are on the For You page now, under Tune, beside "
                "the sliders and filters for each list.",
                role="muted",
                wrap=True,
            )
        )
        button = QPushButton("Open Tune on For You")
        button.clicked.connect(self.open_tuning)
        card.body.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        self.moved_button = button
        return card

    def _display_card(self) -> Card:
        self.motion_switch = Segmented([("full", "Full"), ("reduced", "Reduced"), ("off", "Off")])
        self.motion_switch.changed.connect(self.set_motion)
        self.motion_note = help_text("")
        return self._tile_card(
            "Display", [SettingTile("Motion", self.motion_note, self.motion_switch)]
        )

    def _delete_card(self) -> Card:
        self.delete_button = QPushButton("Delete this profile")
        self.delete_button.setProperty("role", "danger")
        self.delete_button.clicked.connect(lambda: self.delete_profile())
        return self._tile_card(
            "Delete this profile",
            [
                SettingTile(
                    "Delete this profile",
                    help_text(
                        "Permanently deletes the profile's data and its saved API keys from "
                        "this computer. You'll be asked to type its id first.",
                    ),
                    self.delete_button,
                )
            ],
        )

    def _data_card(self) -> Card:
        """Where the data lives, and the pictures kept beside it."""
        self.data_path = help_text("")
        open_folder = QPushButton("Open data folder")
        open_folder.clicked.connect(self.open_data_folder)
        folder_row = SettingTile("Data folder", self.data_path, open_folder)
        # Posters and covers are kept on disk for every profile (Advanced).
        self.picture_use = help_text("")
        self.cache_switch = Segmented([(str(mb), name) for mb, name in CACHE_SIZES])
        self.cache_switch.changed.connect(self.set_cache_size)
        self.picture_row = SettingTile(
            "Pictures kept on disk", self.picture_use, self.cache_switch, advanced=True
        )
        self.clear_button = QPushButton("Clear pictures")
        self.clear_button.setToolTip(
            "Delete the saved posters and covers. They download again when shown."
        )
        self.clear_button.clicked.connect(self.clear_pictures)
        self.clear_row = SettingTile(
            "Clear pictures",
            help_text(
                "Deletes the saved posters and covers. They download again when shown.",
            ),
            self.clear_button,
            advanced=True,
        )
        self.clear_worker: CallWorker | None = None
        self.count_worker: CallWorker | None = None  # adds up the picture cache
        self._count_again = False  # asked again while a count ran
        self._count_generation = 0  # a clear makes a count already running stale
        self.cache_switch.set_value(str(ui_state.load().get("image_cache_mb", 300)))
        return self._tile_card(
            "Data on this computer", [folder_row, self.picture_row, self.clear_row]
        )

    def _backup_rows(self) -> list[SettingTile]:
        """The Backups card's tiles that aren't registry settings: where backups go, the
        last one and Back up now, Back up this profile, and Restore."""
        self.backup_button = QPushButton("Back up this profile…")
        self.restore_button = QPushButton("Restore a profile…")
        self.backup_button.clicked.connect(self.backup_profile)
        self.restore_button.clicked.connect(self.restore_profile)
        # The automatic backup: when the last one ran, and one on request.
        self.last_backup_line = help_text("")
        self.backup_now_button = QPushButton("Back up now")
        self.backup_now_button.setToolTip(
            plain_tip("Save a copy in the backup folder now, whether or not one is due")
        )
        self.backup_now_button.clicked.connect(self._request_backup_now)
        # Where the weekly backups go: one folder for every profile, a subfolder each.
        self.backup_folder_line = ElidedLabel("", role="caption")
        self.backup_change_button = QPushButton("Change…")
        self.backup_change_button.clicked.connect(self.change_backup_folder)
        self.backup_open_button = QPushButton("Open")
        self.backup_open_button.clicked.connect(self.open_backup_folder)
        # Short, so all three fit the tile's control column (280 px) side by side.
        self.backup_default_button = QPushButton("Use default")
        self.backup_default_button.setToolTip(
            plain_tip("Go back to the data folder's backups folder")
        )
        self.backup_default_button.clicked.connect(self.use_default_backup_folder)
        folder_buttons = QWidget()
        folder_row = QHBoxLayout(folder_buttons)
        folder_row.setContentsMargins(0, 0, 0, 0)
        folder_row.setSpacing(8)
        for button in (
            self.backup_default_button,
            self.backup_change_button,
            self.backup_open_button,
        ):
            button.setProperty("compact", True)
            folder_row.addWidget(button)
        self.refresh_backup_folder()
        return [
            SettingTile("Backup folder", self.backup_folder_line, folder_buttons),
            SettingTile(
                "Back up this profile",
                help_text("Saves its history, recaps, and picture to a file you choose."),
                self.backup_button,
            ),
            SettingTile(
                "Restore a profile",
                help_text(
                    "Brings a saved profile back as a new one. Enter its source keys "
                    "again afterwards.",
                ),
                self.restore_button,
            ),
            SettingTile("Last backup", self.last_backup_line, self.backup_now_button),
        ]

    def _about_card(self) -> Card:
        """The app on the left; what it is built on and where its data comes from on the
        right (two columns, so the card isn't one long line of text)."""
        about = Card()
        about.body.addWidget(card_title("About"))
        columns = QHBoxLayout()
        columns.setSpacing(48)
        app_column = QVBoxLayout()
        app_column.setSpacing(10)
        name = label(f"Taste Engine {__version__}", role="strong")
        name.setFont(theme.heading_font(20))
        app_column.addWidget(name)
        app_column.addWidget(label("Free and open source under the MIT License.", wrap=True))
        self.notices_button = QPushButton("Third-party notices")
        self.notices_button.clicked.connect(self.open_notices)
        found = notices_path()
        self.notices_button.setEnabled(found is not None)
        if found is None:
            self.notices_button.setToolTip("Included with the downloadable app.")
        app_column.addSpacing(6)
        app_column.addWidget(self.notices_button, 0, Qt.AlignmentFlag.AlignLeft)
        app_column.addStretch(1)
        columns.addLayout(app_column, 2)
        credits = QVBoxLayout()
        credits.setSpacing(14)
        credits.addWidget(section("Credits"), 0, Qt.AlignmentFlag.AlignTop)
        text = WrapLabel(CREDITS, role="muted")
        text.setMaximumWidth(760)
        credits.addWidget(text, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # TMDB asks apps using its data to credit it with its logo, kept under the app's
        # own in size, and with its notice (the last sentence above).
        self.tmdb_logo = QLabel()
        self.tmdb_logo.setPixmap(theme.tmdb_logo(TMDB_LOGO_HEIGHT))
        self.tmdb_logo.setToolTip("Film and TV data from TMDB (themoviedb.org)")
        credits.addWidget(self.tmdb_logo, 0, Qt.AlignmentFlag.AlignLeft)
        credits.addStretch(1)
        columns.addLayout(credits, 3)
        about.body.addLayout(columns)
        return about

    # -- sections -------------------------------------------------------------

    def _section_chosen(self, key: str) -> None:
        """A click or an arrow key on the list: show that section and remember it."""
        if key == self.current_section:
            return
        self._show_section(key, fade=True)
        ui_state.set_settings_section(key)

    def show_section(self, key: str, remember: bool = False) -> None:
        """Show a section by key (an unknown one, or one Simple hides, is ignored)."""
        if key in self.section_tabs.shown() and key != self.current_section:
            self._show_section(key, fade=True)
            if remember:
                ui_state.set_settings_section(key)

    def _show_section(self, key: str, fade: bool = False) -> None:
        def switch() -> None:
            for name, widget in self.section_widgets.items():
                widget.setVisible(name == key)
            self.current_section = key
            self.section_tabs.set_current(key)
            self.scroll.verticalScrollBar().setValue(0)

        if fade:
            # The new section's cards fade in from the background, like a page change.
            motion.crossfade(self.scroll.viewport(), switch)
        else:
            switch()
        if key == "backups":
            self.refresh_backup_line()
        elif key == "syncing-and-storage" and self.mode == "advanced":
            self.refresh_picture_use()

    def section_has_content(self, key: str) -> bool:
        """Whether the current mode leaves anything in a section."""
        group = next((g for g in settings.FORM_GROUPS if section_key(g) == key), None)
        if group is None or group == MOVED_GROUP:
            return True  # Sources, Display, Hidden picks, Backups, About, Recommendations
        return any(
            not f.advanced or self.mode == "advanced" for f in FORM_SETTINGS if f.group == group
        )

    # -- layout -------------------------------------------------------------

    def arrange(self, width: int) -> None:
        """Tiles to a row (one narrow, two wide) for cards in a viewport this wide: the
        room a card has, less its padding."""
        columns = columns_for(min(width, CONTENT_MAX) - 2 * CARD_PAD)
        if columns == self.cell_columns:
            return
        self.cell_columns = columns
        for card in self.tile_cards:
            card.set_columns(columns)

    def set_mode(self, mode: str, remember: bool = True) -> None:
        """Simple shows the everyday settings; Advanced shows every one. Hidden settings
        keep their values and are saved unchanged."""
        mode = "advanced" if mode == "advanced" else "simple"
        if remember and mode != self.mode and self.isVisible():
            # Rows come and go and the columns reflow: fade it in like a page change.
            def switch() -> None:
                self.set_mode(mode, remember=False)
                ui_state.save(settings_mode=mode)

            motion.crossfade(self.scroll.viewport(), switch)
            return
        self.mode = mode
        self.mode_switch.set_value(mode)
        advanced = mode == "advanced"
        for field in FORM_SETTINGS:
            shown = advanced or not field.advanced
            self.rows[field.key].set_active(shown)
            # The input follows its row, so inputs[key].isHidden() still says whether the
            # setting is part of this mode.
            self.inputs[field.key].setVisible(shown)
        for row in (self.picture_row, self.clear_row):
            row.set_active(advanced)
        for card in self.tile_cards:
            card.reflow()
            card.setVisible(card.has_rows())
        if advanced:
            self.refresh_picture_use()
        hidden = sum(f.advanced for f in FORM_SETTINGS)
        self.hidden_note.setText(f"{hidden} more settings in Advanced.")
        self.hidden_note.setVisible(not advanced)
        # A section with nothing left in this mode leaves the list; if it was showing, the
        # one before it takes over.
        shown = [key for key in SECTION_KEYS if self.section_has_content(key)]
        self.section_tabs.set_shown(shown)
        if self.current_section and self.current_section not in shown:
            earlier = SECTION_KEYS[: SECTION_KEYS.index(self.current_section)]
            self._show_section(next((k for k in reversed(earlier) if k in shown), shown[0]))
        if remember:
            ui_state.save(settings_mode=mode)

    def _watch(self, widget: QWidget) -> None:
        """Save shows once a field is changed: every kind of input says so."""
        if isinstance(widget, ChoiceBoxes):
            widget.changed.connect(self._update_dirty)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(self._update_dirty)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(self._update_dirty)
        elif isinstance(widget, QComboBox):
            widget.currentTextChanged.connect(self._update_dirty)
        elif isinstance(widget, QLineEdit):
            widget.textChanged.connect(self._update_dirty)

    def _update_dirty(self, *_args) -> None:
        """Show Save while any field differs from what's saved (compared in stored form,
        as Save does, so a value that is invalid counts as changed)."""
        if self._loading:
            return
        changed = False
        if self._stored:
            for field in FORM_SETTINGS:
                try:
                    value = settings.validate(field.key, self._read_input(self.inputs[field.key]))
                except SettingError:
                    changed = True
                    break
                if value != self._stored[field.key]:
                    changed = True
                    break
        self.save_button.setVisible(changed)

    @staticmethod
    def _input_for(field: settings.Setting) -> QWidget:
        if field.kind == "bool":
            return QCheckBox()
        if field.kind == "int":
            box = QSpinBox()
            box.setRange(int(field.minimum or 0), int(field.maximum or 1_000_000))
            return box
        if field.kind == "float":
            box = QDoubleSpinBox()
            box.setDecimals(2)
            box.setSingleStep(0.05)
            box.setRange(field.minimum or 0.0, field.maximum or 1_000_000.0)
            return box
        if field.kind == "choice":
            combo = QComboBox()
            for value, text in (field.choices or {}).items():
                combo.addItem(text, value)
            return combo
        if field.kind == "multichoice":
            return ChoiceBoxes(field.choices or {})
        if field.kind == "timezone":
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItems(settings.timezone_names())
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)  # 'Phoenix' finds it
            return combo
        line = QLineEdit()
        line.setMaxLength(field.max_length)
        return line

    # -- loading ------------------------------------------------------------

    def set_profile(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        self.settings_message.setText("")
        self._stored = {}
        self.save_button.setVisible(False)
        self.sources.set_profile(profile_id)
        self.hidden_picks.set_profile(profile_id)
        self.refresh()

    @profile_guard
    def refresh(self, keep: frozenset[str] = frozenset()) -> None:
        """Load the form from the database; fields named in `keep` hold what's in them. A
        profile deleted meanwhile goes to ctx.on_profile_gone."""
        if not self.profile_id:
            return
        conn = self.ctx.connect(self.profile_id)
        try:
            values = settings.get_all(conn)
        finally:
            conn.close()
        self._loading = True
        try:
            for field in FORM_SETTINGS:
                if field.key not in keep:
                    self._set_input(self.inputs[field.key], field, values[field.key])
        finally:
            self._loading = False
        self._stored = values
        self._update_dirty()
        self.data_path.setText(f"Every profile is stored in {data_dir().resolve()}")
        self.refresh_backup_line()
        self.hidden_picks.refresh()  # "Include NSFW anime" decides what it may name
        self.refresh_status()

    @profile_guard
    def refresh_backup_line(self) -> None:
        """When the last automatic backup ran, in the profile's time zone, and how much
        room the backups take. A profile deleted meanwhile goes to ctx.on_profile_gone."""
        if not self.profile_id:
            self.last_backup_line.setText("")
            return
        conn = self.ctx.connect(self.profile_id)
        try:
            tz_name = settings.get(conn, "timezone")
            every = settings.get(conn, "backup_every")
            automatic = bool(settings.get(conn, "auto_backup"))
            _span, keep = auto_backup.schedule(conn)
        finally:
            conn.close()
        last = auto_backup.last_backup(self.profile_id, self.ctx.now())
        if last is None:
            unit = {"daily": "day", "weekly": "week", "monthly": "month"}[every]
            if automatic:
                plan = f"each {unit} the app makes another while it's open"
            else:
                plan = "automatic backups are off, so that's the only way one is made"
            self.last_backup_line.setText(
                f"No automatic backup yet. Back up now saves one, and {plan} "
                f"(the last {keep} are kept in {self._backup_place()})."
            )
            return
        when = local_time.describe(last.strftime("%Y-%m-%d %H:%M:%S"), tz_name, self.ctx.now())
        used = auto_backup.folder_size(self.profile_id) / (1 << 20)
        size = "under 1 MB" if used < 1 else f"{used:,.0f} MB"
        off = "" if automatic else " Automatic backups are off."
        self.last_backup_line.setText(
            f"Last automatic backup: {when}. The last {keep} are kept in "
            f"{self._backup_place()} ({size}).{off}"
        )

    @staticmethod
    def _backup_place() -> str:
        """Where the backups are, for a sentence: the default folder by name, a chosen one
        by its path."""
        chosen = auto_backup.chosen_root()
        return "the data folder's backups folder" if chosen is None else str(chosen)

    def refresh_backup_folder(self) -> None:
        """The Backup folder tile: its path (the whole path on hover) and, when it isn't the
        default, a way back. The line about the last backup follows the folder."""
        folder = auto_backup.root_folder()
        self.backup_folder_line.setText(str(folder))
        self.backup_folder_line.setToolTip(plain_tip(str(folder)))
        self.backup_default_button.setVisible(auto_backup.is_custom())
        self.refresh_backup_line()

    def change_backup_folder(self, path: str | Path | None = None) -> CallWorker | None:
        """Pick another folder (the system's picker, or `path` given directly). The folder is
        checked on a thread (making it and writing a probe file can take seconds on a network
        drive); `backup_folder_set` says how it went. Backups already made stay where they
        are; the toast says where. Returns the check, or None when none started."""
        if path is None or isinstance(path, bool):  # clicked(bool)
            path = QFileDialog.getExistingDirectory(
                self, "Choose a backup folder", str(auto_backup.root_folder())
            )
        if not path:
            return None
        return self._set_backup_folder(path)

    def use_default_backup_folder(self) -> CallWorker | None:
        return self._set_backup_folder(None)

    def _set_backup_folder(self, path: str | Path | None) -> CallWorker | None:
        if self.backup_folder_worker is not None or self.ctx.closing:
            return None  # one change at a time; closing starts nothing
        old = auto_backup.root_folder()  # read here, on the UI thread
        worker = CallWorker(partial(check_backup_folder, path, auto_backup.default_root(), old))
        worker.old = old
        worker.done.connect(self._backup_folder_checked)  # a bound method: Qt drops it
        worker.finished.connect(self._backup_folder_finished)
        self.backup_folder_worker = worker
        self._backup_folder_buttons(False)
        self.ctx.track(worker)
        worker.start()
        return worker

    def _backup_folder_buttons(self, enabled: bool) -> None:
        for button in (
            self.backup_default_button,
            self.backup_change_button,
            self.backup_open_button,
        ):
            button.setEnabled(enabled)

    def _backup_folder_finished(self) -> None:
        self.backup_folder_worker = None
        self._backup_folder_buttons(True)

    def _backup_folder_checked(self, result: object, error: str) -> None:
        worker = self.sender()
        if not isinstance(result, tuple):
            self.message.emit(error or "Couldn't check that folder. Try another.")
            self.backup_folder_set.emit(False)
            return
        folder, problem, left_behind = result
        if folder is None:
            self.message.emit(problem or "Couldn't check that folder. Try another.")
            self.backup_folder_set.emit(False)
            return
        try:
            new = auto_backup.record_folder(folder)  # two small files
        except auto_backup.FolderError as exc:
            self.message.emit(str(exc))
            self.backup_folder_set.emit(False)
            return
        old = worker.old
        self.refresh_backup_folder()
        if os.path.normcase(str(old)) != os.path.normcase(str(new)):
            line = f"Backups now go to {new}."
            if left_behind:
                line += f" The earlier ones are still in {old}."
            self.message.emit(line)
        self.backup_folder_set.emit(True)

    def open_backup_folder(self) -> bool:
        folder = auto_backup.root_folder()
        if not auto_backup.is_custom():
            folder.mkdir(parents=True, exist_ok=True)  # like the data folder: always there
        elif not folder.is_dir():
            self.message.emit(f"The backup folder {folder} isn't there.")
            return False
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve())))
        return True

    def set_backup_running(self, running: bool) -> None:
        self.backup_now_button.setEnabled(not running)

    def _request_backup_now(self) -> None:
        self.backup_now.emit()

    def refresh_status(self) -> None:
        """The sources' state lines (connected, last synced), without touching the form,
        so a sync ending never throws away settings being edited."""
        self.sources.refresh_status()

    @staticmethod
    def _set_input(widget: QWidget, field: settings.Setting, value) -> None:
        if isinstance(widget, ChoiceBoxes):
            widget.set_value(value)
        elif isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.setValue(value)
        elif isinstance(widget, QComboBox) and field.kind == "choice":
            widget.setCurrentIndex(max(widget.findData(value), 0))
        elif isinstance(widget, QComboBox):
            widget.setCurrentText(value)
        else:
            widget.setText(str(value))

    @staticmethod
    def _read_input(widget: QWidget):
        if isinstance(widget, ChoiceBoxes):
            return widget.value()
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            return widget.value()
        if isinstance(widget, QComboBox) and widget.isEditable():
            return widget.currentText()
        if isinstance(widget, QComboBox):
            return widget.currentData()
        return widget.text()

    def _clear_saved(self) -> None:
        if self.settings_message.text() == SAVED_TEXT:
            self.settings_message.setText("")

    def _message(self, widget, text: str, ok: bool) -> None:
        widget.setText(text)
        if widget is self.settings_message and ok and text == SAVED_TEXT:
            self._saved_timer.start()  # "Settings saved." fades away on its own
        widget.setProperty("role", "ok" if ok else "error")
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    # -- actions ------------------------------------------------------------

    def save_settings(self) -> bool:
        """Check the form here and save what changed off the UI thread (a sync may hold
        the database). Returns whether every value was valid; valid ones are saved even
        when another isn't, as before. The form reloads and `settings_saved` (recompute,
        clock, redraws) fires once the write has committed, in the order saves were made."""
        if not self.profile_id:
            return False
        errors = []
        values: dict[str, object] = {}
        # The form as Save found it: the reload after the write leaves alone any field
        # changed since, which a sync holding the database can make a 10 s window.
        clicked = {field.key: self._read_input(self.inputs[field.key]) for field in FORM_SETTINGS}
        try:
            conn = self.ctx.connect(self.profile_id)
        except profiles.ProfileError:  # deleted meanwhile (by the CLI, say)
            if self.ctx.on_profile_gone is not None:
                self.ctx.on_profile_gone(self.profile_id)
            return False
        pending = self._saving.setdefault(self.profile_id, {})
        try:
            for field in FORM_SETTINGS:
                value = clicked[field.key]
                try:
                    # Compare in stored form: ticked boxes are a list, the stored value text.
                    # A key whose save is still on its way is written again: that save may
                    # fail, and this one would have counted on it.
                    stored = settings.get(conn, field.key)
                    if field.key in pending or settings.validate(field.key, value) != stored:
                        settings.validate(field.key, value)
                        values[field.key] = value
                except SettingError as exc:
                    errors.append(str(exc))
        finally:
            conn.close()
        text = " ".join(errors) if errors else SAVED_TEXT
        if not values:
            self._settings_written(self.profile_id, {}, text, not errors, clicked, None, "")
            return not errors
        typed = {key: settings.validate(key, value) for key, value in values.items()}
        pending.update(typed)
        self._message(self.settings_message, "Saving...", ok=True)
        self.ctx.writes.submit(
            self.profile_id,
            partial(write_settings, values=values),
            partial(self._settings_written, self.profile_id, typed, text, not errors, clicked),
            owner=self,
            failure="Couldn't save your settings.",
        )
        return not errors

    def _settings_written(
        self, profile_id, typed: dict, text: str, ok: bool, clicked: dict, _result, error
    ):
        pending = self._saving.get(profile_id, {})
        for key, value in typed.items():
            if pending.get(key) == value:
                del pending[key]  # a later save of the same key keeps its own
        if profile_id != self.profile_id:
            return  # another profile is showing; its form and lists are its own
        if error:
            # The form keeps what was typed, so Save can simply be clicked again.
            self._message(self.settings_message, f"Your settings weren't saved. {error}", ok=False)
            return
        self._message(self.settings_message, text, ok=ok)
        edited = frozenset(
            key for key, value in clicked.items() if self._read_input(self.inputs[key]) != value
        )
        self.refresh(keep=edited)
        self.settings_saved.emit(list(typed))

    # -- Pictures -------------------------------------------------------------

    def set_cache_size(self, megabytes: str) -> None:
        """100 MB, 300 MB, or 1 GB of posters and covers, for every profile."""
        value = int(megabytes) if megabytes.isdigit() else 300
        self.cache_switch.set_value(str(value))
        self.ctx.art.cache.max_bytes = value << 20
        ui_state.save(image_cache_mb=value)
        self.refresh_picture_use()

    def refresh_picture_use(self) -> CallWorker | None:
        """Count the saved pictures in a worker: adding up a 1 GB cache on a slow drive
        held up Settings. Returns the worker, or None when a count is already running (it
        counts again when that one ends) or the app is closing."""
        if self.ctx.closing:
            return None
        if self.count_worker is not None:
            self._count_again = True
            return None
        cache = self.ctx.art.cache

        def count() -> int | None:
            for _ in range(3):
                try:
                    return cache.size()
                except OSError:  # a picture evicted by a download while it was counted
                    continue
            return None  # the line keeps its last count

        worker = CallWorker(count)
        worker.generation = self._count_generation
        self.count_worker = worker
        worker.done.connect(self._pictures_counted)
        worker.finished.connect(self._count_finished)
        self.ctx.track(worker)
        worker.start()
        return worker

    def _pictures_counted(self, size: object, error: str) -> None:
        worker = self.sender()
        if getattr(worker, "generation", None) != self._count_generation:
            return  # counted before a clear: the clear's own count is shown
        if not error and isinstance(size, int):
            self._show_picture_use(size / (1 << 20))

    def _count_finished(self) -> None:
        self.count_worker = None
        if self._count_again:
            self._count_again = False
            self.refresh_picture_use()

    def _show_picture_use(self, megabytes: float) -> None:
        self.picture_use.setText(
            "Using under 1 MB" if megabytes < 1 else f"Using {megabytes:,.0f} MB"
        )

    def clear_pictures(self) -> None:
        """Delete the saved pictures in a worker: a full 1 GB cache took long enough to
        freeze the window. Downloads wait on the cache's lock until the deletion is over."""
        if self.clear_worker is not None or self.ctx.closing:
            return
        cache = self.ctx.art.cache

        def delete() -> int:
            cache.clear()
            return cache.size()

        self._count_generation += 1
        self.picture_use.setText("Clearing…")
        self.clear_button.setEnabled(False)
        worker = CallWorker(delete)
        self.clear_worker = worker
        worker.done.connect(self._pictures_cleared)
        worker.finished.connect(self._clear_finished)
        self.ctx.track(worker)
        worker.start()

    def _pictures_cleared(self, size: object, error: str) -> None:
        self.ctx.art.forget_failures()  # every picture gets a fresh try
        if error or not isinstance(size, int):
            self.refresh_picture_use()
            return
        self._show_picture_use(size / (1 << 20))

    def _clear_finished(self) -> None:
        self.clear_worker = None
        self.clear_button.setEnabled(True)

    # -- Motion ---------------------------------------------------------------

    def set_motion(self, choice: str, remember: bool = True) -> None:
        """Full, Reduced (quick fades, nothing slides), or Off. Kept for every profile."""
        choice = choice if choice in motion.LEVELS else "full"
        self.motion_switch.set_value(choice)
        if remember:
            ui_state.save(motion=choice)
        notes = {
            "full": "Pages and new cards fade in, panels slide, and pictures fade in.",
            "reduced": "Quick fades only. Nothing slides or moves across the screen.",
            "off": "Everything changes at once.",
        }
        note = notes[choice]
        if not motion.windows_allows():
            note += " Windows' animation effects are off, so the app doesn't animate either."
        self.motion_note.setText(note)

    def is_transferring(self) -> bool:
        return self._transfer_active

    def backup_profile(self, path: str | Path | None = None) -> bool:
        if not self.profile_id or self.is_busy():
            return False
        if isinstance(path, bool):  # clicked(bool)
            path = None
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Back up this profile",
                "profile.tasteprofile",
                "Taste Engine profile (*.tasteprofile)",
            )
        return self._start_transfer("backup", path, self.profile_id) if path else False

    def restore_profile(
        self, path: str | Path | None = None, profile_id: str | None = None
    ) -> bool:
        if self.is_busy():
            return False
        if isinstance(path, bool):
            path = None
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Restore a profile", "", "Taste Engine profile (*.tasteprofile)"
            )
            if not path:
                return False
            # Offer the backup's own id, which suits a new computer. One already used here
            # (a profile or its retained recaps) needs a new one: restore never replaces.
            try:
                offered = profiles.validate_id(backup.read_manifest(path).get("profile_id"))
            except backup.BackupError as exc:
                self.message.emit(str(exc))
                return False
            except profiles.ProfileError:
                offered = ""
            prompt = (
                "That id is already used here. Type a new one."
                if offered and backup.id_in_use(offered)
                else "Profile id"
            )
            profile_id = sheets.ask_text(self, "Restore a profile", prompt, offered, yes="Restore")
            if profile_id is None:
                return False
            profile_id = profile_id.strip() or None  # blank keeps the backup's own id
        return self._start_transfer("restore", path, profile_id) if path else False

    def _start_transfer(self, operation: str, path, profile_id: str | None) -> bool:
        worker = BackupWorker(operation, Path(path), profile_id)
        self.backup_worker = worker
        worker.done.connect(self._transfer_done)
        worker.finished.connect(self._transfer_finished)
        self.ctx.track(worker)
        self.backup_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self._transfer_active = True
        worker.start()
        self.transfer_busy.emit()
        return True

    def _transfer_done(self, profile_id: str, error: str) -> None:
        if error:
            self.message.emit(error)
        elif self.backup_worker.operation == "restore":
            self.profile_restored.emit(profile_id)
            self.message.emit("Profile restored. Enter its source keys in Settings.")
        else:
            self.message.emit("Profile backup saved.")

    def _transfer_finished(self) -> None:
        self._transfer_active = False
        self.backup_button.setEnabled(True)
        self.restore_button.setEnabled(True)
        self.transfer_busy.emit()

    def open_data_folder(self) -> None:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve())))

    def open_notices(self) -> bool:
        path = notices_path()
        if path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        return path is not None

    def _confirm_delete(self) -> bool:
        return ConfirmDeleteDialog(self.profile_id, self).exec() == QDialog.DialogCode.Accepted

    def delete_profile(self, confirmed: bool | None = None) -> bool:
        if not self.profile_id:
            return False
        if self.is_busy():
            self._message(
                self.settings_message, "Wait for the sync to finish before deleting.", ok=False
            )
            return False
        if confirmed is None:
            confirmed = self._confirm_delete()
        if not confirmed:
            return False
        deleted = self.profile_id
        # A Hardcover sign-in for it would save tokens for a profile that's gone.
        self.sources.stop_hardcover()
        # A cancelled model check or a recap drawing can still hold the database open, and
        # Windows can't delete an open file: stop them first, as closing the window does.
        # A click's write still on its way (the write queue) and a CSV export (which has
        # its own connection) finish first too.
        jobs = [
            t
            for t in self.ctx.threads
            if getattr(t, "profile_id", None) == deleted or getattr(t, "serial_writes", False)
        ]
        for job in jobs:
            if hasattr(job, "cancel"):
                job.cancel()
        if not all(job.wait(DELETE_WAIT_MS) for job in jobs):
            self._message(
                self.settings_message,
                "Wait for the background work to finish before deleting.",
                ok=False,
            )
            return False
        self.ctx.forget(deleted)
        try:
            profiles.delete(deleted, store=self.ctx.store)
        except (OSError, profiles.ProfileError) as exc:
            # Open elsewhere (the CLI, another program): Windows refuses, and the profile
            # stays whole, keys included.
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            self._message(
                self.settings_message,
                f"The profile couldn't be deleted ({reason}). Close anything using it and "
                "try again.",
                ok=False,
            )
            return False
        self.profile_deleted.emit(deleted)
        return True


class ChoiceBoxes(QWidget):
    """A checkbox per choice, up to four to a row: as many as fit the width it gets, so
    long names (the Dashboard's cards) wrap instead of widening the page. Its minimum
    is one box wide. The value is the ticked keys, in order."""

    MOST = 4
    SPACING = 18
    changed = Signal()  # a box was ticked or cleared

    def __init__(self, choices: dict[str, str]) -> None:
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 4, 0, 4)
        self.grid.setHorizontalSpacing(self.SPACING)
        # The widget's own minimum (one box), not the grid's (a full row).
        self.grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.boxes = {key: QCheckBox(text) for key, text in choices.items()}
        for box in self.boxes.values():
            box.toggled.connect(self.changed)
        self.per_row = 0
        self._place(self.MOST)

    def _widest(self) -> int:
        return max((box.sizeHint().width() for box in self.boxes.values()), default=0)

    def fits(self, width: int) -> int:
        """The most boxes to a row that fit in `width`, each column as wide as its own
        widest box (short names sit closer than long ones)."""
        widths = [box.sizeHint().width() for box in self.boxes.values()]
        for per_row in range(self.MOST, 1, -1):
            columns = [max(widths[j::per_row], default=0) for j in range(per_row)]
            if sum(columns) + self.SPACING * (per_row - 1) <= width:
                return per_row
        return 1

    def _place(self, per_row: int) -> None:
        if per_row == self.per_row:
            return
        self.grid.setColumnStretch(self.per_row, 0)
        self.per_row = per_row
        for box in self.boxes.values():
            self.grid.removeWidget(box)
        for i, box in enumerate(self.boxes.values()):
            self.grid.addWidget(box, i // per_row, i % per_row)
        self.grid.setColumnStretch(per_row, 1)
        self.updateGeometry()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(self._widest(), self.grid.minimumSize().height())

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._place(self.fits(event.size().width()))
        super().resizeEvent(event)

    def set_value(self, stored: str) -> None:
        picked = {part.strip().lower() for part in stored.split(",")}
        for key, box in self.boxes.items():
            box.setChecked(key in picked)

    def value(self) -> list[str]:
        return [key for key, box in self.boxes.items() if box.isChecked()]


def notices_path() -> Path | None:
    """THIRD_PARTY_NOTICES.txt next to the packaged exe. Running from source there's none."""
    if not getattr(sys, "frozen", False):
        return None
    path = Path(sys.executable).resolve().parent / "THIRD_PARTY_NOTICES.txt"
    return path if path.is_file() else None
