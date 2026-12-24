"""For You's Tune panel: one list's controls, above the lists.

Two kinds of control. The sliders and filters reorder and filter the list's saved pool
at once, with no network and no recompute (taste.recommend.tuning); the page saves them
a moment after the last change. The list settings under them (the model, how many cards,
and the rest that used to sit in Settings) rebuild the lists from what's cached, as Save
did in Settings.
"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from taste import db, settings
from taste.desktop import motion
from taste.desktop.settings_page import SettingsPage
from taste.desktop.widgets import Card, Segmented, card_title, label, plain_tip, section
from taste.recommend import Rec, tuning
from taste.recommend.tuning import Tuning

RATED = tuning.RATED
SLIDER_STEPS = 10  # a slider's notches per unit of its value
APPLY_MS = 60  # a slider's reorders wait this long for the next move
SETTINGS_MS = 700  # a list setting is saved (and the lists rebuilt) after this pause
SETTINGS_NOTE = "These rebuild the lists from what's saved, in a few seconds."
LENGTH_SUFFIX = {"anime": " episodes", "film": " min", "tv": " episodes", "book": " pages"}
LENGTH_MOST = {"anime": 2000, "film": 600, "tv": 2000, "book": 5000}
CROWD_WORDS = {"anime": "MAL score", "film": "TMDB score", "tv": "TMDB score", "book": "Stars"}
GENRE_WORDS = {"music_discover": "tags", "music_rediscover": "tags"}
ORDER_NAMES = (("balanced", "Balanced"), ("best", "Best first"), ("rotation", "Rotation"))
WILD_NAMES = (("off", "Off"), ("10", "1 in 10"), ("5", "1 in 5"))
# The settings each list's panel shows, from the old Recommendations section of Settings.
LIST_SETTINGS = {
    "anime": ("rec_model_anime", "rec_media_types", "rec_min_raters"),
    "film": ("rec_model_film", "film_prior_votes"),
    "tv": ("rec_model_tv", "film_prior_votes", "rec_theme_transfer"),
    "book": ("rec_model_book", "rec_theme_transfer"),
    "music_discover": ("rec_seed_artists",),
    "music_rediscover": (),
    "everything": (),
}
SIGNAL_SETTINGS = ("rec_dismissal_signal", "rec_recent_ratings")  # every rated list
SHARED_SETTINGS = ("rec_count",)  # every list
PANEL_SETTINGS = tuple(
    dict.fromkeys(
        key for keys in (*LIST_SETTINGS.values(), SIGNAL_SETTINGS, SHARED_SETTINGS) for key in keys
    )
)


def settings_for(kind: str) -> tuple[str, ...]:
    keys = LIST_SETTINGS[kind] + (SIGNAL_SETTINGS if kind in RATED else ()) + SHARED_SETTINGS
    return tuple(dict.fromkeys(keys))


class Slider(QWidget):
    """A labeled slider with words at both ends, holding a float."""

    moved = Signal()

    def __init__(self, name: str, low_word: str, high_word: str, low: float, high: float):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.name = label(name)
        layout.addWidget(self.name)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(round(low * SLIDER_STEPS), round(high * SLIDER_STEPS))
        self.slider.setPageStep(SLIDER_STEPS // 2)
        self.slider.setAccessibleName(name)
        self.slider.valueChanged.connect(self.moved)
        layout.addWidget(self.slider)
        ends = QHBoxLayout()
        ends.addWidget(label(low_word, role="muted"))
        ends.addStretch()
        ends.addWidget(label(high_word, role="muted"))
        layout.addLayout(ends)

    def value(self) -> float:
        return self.slider.value() / SLIDER_STEPS

    def set_value(self, value: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(round(value * SLIDER_STEPS))
        self.slider.blockSignals(False)


def _literal(text: str) -> str:
    """Text for a button or a menu, where a lone & is taken as a shortcut and not shown."""
    return text.replace("&", "&&")


class GenrePicker(QToolButton):
    """A button whose menu ticks genres (or tags), most common in the pool first."""

    changed = Signal()

    def __init__(self, title: str) -> None:
        super().__init__()
        self.title = title
        self.setObjectName("TuneMenu")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_ = QMenu(self)
        self.menu_.aboutToShow.connect(motion.menu_effects)
        self.setMenu(self.menu_)
        self.picked: list[str] = []
        self.choices: list[tuple[str, int]] = []
        self._show()

    def set_choices(self, choices: list[tuple[str, int]], picked: list[str]) -> None:
        self.choices = choices
        self.picked = list(picked)
        self.menu_.clear()
        names = {name.casefold() for name, _ in choices}
        # A pick saved earlier that this pool doesn't have stays ticked, at the top.
        for name in [p for p in self.picked if p.casefold() not in names]:
            self._add(name, 0)
        for name, count in choices[:40]:
            self._add(name, count)
        self._show()

    def _add(self, name: str, count: int) -> None:
        text = f"{name} ({count})" if count else name
        action = self.menu_.addAction(_literal(text))
        action.setCheckable(True)
        action.setChecked(any(p.casefold() == name.casefold() for p in self.picked))
        action.toggled.connect(lambda on, n=name: self._toggle(n, on))

    def _toggle(self, name: str, on: bool) -> None:
        rest = [p for p in self.picked if p.casefold() != name.casefold()]
        self.picked = [*rest, name] if on else rest
        self._show()
        self.changed.emit()

    def _show(self) -> None:
        if not self.picked:
            self.setText(f"{self.title}: none")
        elif len(self.picked) <= 2:
            self.setText(f"{self.title}: {_literal(', '.join(self.picked))}")
        else:
            self.setText(f"{self.title}: {len(self.picked)} picked")
        self.setToolTip(plain_tip(", ".join(self.picked)) if self.picked else "")


class ChoicePicker(QToolButton):
    """A multiple-choice setting as a menu of ticks (Settings' row of checkboxes needs
    more room than the panel has). `boxes` are the menu's checkable actions."""

    changed = Signal()

    def __init__(self, name: str, choices: dict[str, str]) -> None:
        super().__init__()
        self.name = name
        self.setObjectName("TuneMenu")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self)
        menu.aboutToShow.connect(motion.menu_effects)
        self.setMenu(menu)
        self.boxes = {}
        for key, text in choices.items():
            action = menu.addAction(text)
            action.setCheckable(True)
            action.toggled.connect(self._toggled)
            self.boxes[key] = action
        self._show()

    def _toggled(self, _on: bool) -> None:
        self._show()
        self.changed.emit()

    def _show(self) -> None:
        picked = [a.text() for a in self.boxes.values() if a.isChecked()]
        self.setText(", ".join(picked) if picked else "None")

    def set_value(self, stored: str) -> None:
        picked = {part.strip().lower() for part in str(stored).split(",")}
        for key, action in self.boxes.items():
            action.blockSignals(True)
            action.setChecked(key in picked)
            action.blockSignals(False)
        self._show()

    def value(self) -> list[str]:
        return [key for key, action in self.boxes.items() if action.isChecked()]


def _input_for(field: settings.Setting) -> QWidget:
    if field.kind == "multichoice":
        return ChoicePicker(field.label, field.choices or {})
    return SettingsPage._input_for(field)


def _set_input(widget: QWidget, field: settings.Setting, value) -> None:
    if isinstance(widget, ChoicePicker):
        widget.set_value(value)
    else:
        SettingsPage._set_input(widget, field, value)


def _read_input(widget: QWidget):
    if isinstance(widget, ChoicePicker):
        return widget.value()
    return SettingsPage._read_input(widget)


class TuningPanel(Card):
    """The controls for the list in front. `tuned` carries every change at once (the
    page reorders and saves it); `settings_changed` carries list settings to save."""

    tuned = Signal(str, object)  # list kind, Tuning
    settings_changed = Signal(dict)  # {setting key: value}

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("TuningPanel")
        self.kind = ""
        self.tuning = Tuning()
        self.pool: list[Rec] = []
        self.stored: dict[str, object] = {}  # the panel's settings as saved
        self.inputs: dict[str, QWidget] = {}
        self.rows: dict[str, QWidget] = {}

        head = QHBoxLayout()
        self.title = card_title("Tune")
        head.addWidget(self.title)
        head.addStretch()
        self.count_line = label("", role="muted")
        head.addWidget(self.count_line)
        self.reset_button = QPushButton("Reset")
        self.reset_button.setToolTip(plain_tip("Put this list's sliders and filters back."))
        self.reset_button.clicked.connect(self.reset)
        head.addWidget(self.reset_button)
        self.body.addLayout(head)

        self.columns = QHBoxLayout()
        self.columns.setSpacing(28)
        self.body.addLayout(self.columns)

        # Order: three sliders, wild cards, Across media's order.
        order = QVBoxLayout()
        order.setSpacing(10)
        order.addWidget(section("Order"))
        self.taste = Slider("Crowd or your taste", "The crowd", "Your taste", 0.0, 2.0)
        self.discovery = Slider("Well known or lesser known", "Well known", "Lesser known", -1, 1)
        self.era = Slider("Older or newer", "Older", "Newer", -1.0, 1.0)
        for slider in (self.taste, self.discovery, self.era):
            slider.moved.connect(self._changed)
            order.addWidget(slider)
        self.wild_row = QWidget()
        wild = QHBoxLayout(self.wild_row)
        wild.setContentsMargins(0, 0, 0, 0)
        wild.addWidget(label("Wild cards"))
        wild.addStretch()
        self.wild = Segmented(WILD_NAMES)
        self.wild.changed.connect(self._changed)
        wild.addWidget(self.wild)
        order.addWidget(self.wild_row)
        self.order_row = QWidget()
        across = QHBoxLayout(self.order_row)
        across.setContentsMargins(0, 0, 0, 0)
        across.addWidget(label("Order of media"))
        across.addStretch()
        self.order = Segmented(ORDER_NAMES)
        self.order.changed.connect(self._changed)
        across.addWidget(self.order)
        order.addWidget(self.order_row)
        # A display choice for this list alone: Reset leaves it as it is.
        self.show_match = QCheckBox("Show scores and how well each pick fits")
        self.show_match.setToolTip(
            plain_tip(
                "Off, this list's cards show no score, no chance you'd love it, and no "
                "match words. The reasons stay."
            )
        )
        self.show_match.toggled.connect(self._changed)
        order.addWidget(self.show_match)
        self.show_details = QCheckBox("Show “Behind the score”")
        self.show_details.setToolTip(
            plain_tip("Off, this list's cards leave out the numbers under Behind the score.")
        )
        self.show_details.toggled.connect(self._changed)
        order.addWidget(self.show_details)
        order.addStretch()
        self.order_column = QWidget()
        self.order_column.setLayout(order)
        self.columns.addWidget(self.order_column, 1)

        # Filters: genres, the crowd's score, length, sequels, saved titles.
        filters = QVBoxLayout()
        filters.setSpacing(10)
        filters.addWidget(section("Filters"))
        self.boost = GenrePicker("Boost")
        self.block = GenrePicker("Never show")
        for picker in (self.boost, self.block):
            picker.changed.connect(self._changed)
            filters.addWidget(picker)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.crowd_label = label("Lowest crowd score")
        self.min_crowd = QDoubleSpinBox()
        self.min_crowd.setSpecialValueText("Any")
        self.min_crowd.valueChanged.connect(self._changed)
        grid.addWidget(self.crowd_label, 0, 0)
        grid.addWidget(self.min_crowd, 0, 1)
        self.length_label = label("Longest")
        self.max_length = QSpinBox()
        self.max_length.setSpecialValueText("Any")
        self.max_length.valueChanged.connect(self._changed)
        grid.addWidget(self.length_label, 1, 0)
        grid.addWidget(self.max_length, 1, 1)
        filters.addLayout(grid)
        self.sequels = QCheckBox("Include sequels and other seasons")
        self.saved = QCheckBox("Include your Plan to Watch")
        for box in (self.sequels, self.saved):
            box.toggled.connect(self._changed)
            filters.addWidget(box)
        filters.addStretch()
        self.filter_column = QWidget()
        self.filter_column.setLayout(filters)
        self.columns.addWidget(self.filter_column, 1)

        # List settings: saved, then the lists are rebuilt from the cache.
        self.settings_box = QVBoxLayout()
        self.settings_box.setSpacing(8)
        self.settings_box.addWidget(section("List settings"))
        self.settings_note = label(SETTINGS_NOTE, role="muted", wrap=True)
        self.settings_box.addWidget(self.settings_note)
        self.settings_grid = QGridLayout()
        self.settings_grid.setHorizontalSpacing(12)
        self.settings_grid.setVerticalSpacing(8)
        self.settings_grid.setColumnStretch(1, 1)
        self.settings_box.addLayout(self.settings_grid)
        self.settings_box.addStretch()
        self.settings_column = QWidget()
        self.settings_column.setLayout(self.settings_box)
        self.columns.addWidget(self.settings_column, 1)
        self._build_settings()

        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(SETTINGS_MS)
        self._settings_timer.timeout.connect(self._send_settings)
        self._filling = False

    # -- building -------------------------------------------------------------

    def _build_settings(self) -> None:
        for row, key in enumerate(PANEL_SETTINGS):
            field = settings.BY_KEY[key]
            widget = _input_for(field)
            widget.setToolTip(plain_tip(field.help))
            name = label(field.label, wrap=True)
            name.setToolTip(plain_tip(field.help))
            self.settings_grid.addWidget(name, row, 0)
            self.settings_grid.addWidget(widget, row, 1)
            self.inputs[key] = widget
            self.rows[key] = name
            self._watch(widget)

    def _watch(self, widget: QWidget) -> None:
        if isinstance(widget, ChoicePicker):
            widget.changed.connect(self._setting_edited)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(self._setting_edited)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(self._setting_edited)
        elif isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(self._setting_edited)

    # -- showing a list ---------------------------------------------------------

    def show_list(
        self,
        kind: str,
        title: str,
        pool: list[Rec],
        current: Tuning,
        stored: dict[str, object],
    ) -> None:
        """Fill the controls for one list. Changes nothing, except that a setting typed a
        moment ago and still waiting on its pause is sent first (it would be lost)."""
        if self._settings_timer.isActive():
            before = dict(self.stored)
            self.flush()
            sent = {k: v for k, v in self.stored.items() if k not in before or before[k] != v}
            stored = {**stored, **sent}
        self._filling = True
        try:
            self.kind, self.pool, self.tuning = kind, pool, current
            self.title.setText(f"Tune {title.split(' · ')[0]}")
            rated = kind in RATED
            self.taste.setVisible(rated or kind == "everything")
            self.era.setVisible(rated or kind == "everything")
            self.discovery.setVisible(kind != "music_rediscover")
            self.wild_row.setVisible(kind != "music_rediscover")
            self.order_row.setVisible(kind == "everything")
            self.taste.set_value(current.taste)
            self.discovery.set_value(current.discovery)
            self.era.set_value(current.era)
            self.wild.set_value(current.wild)
            self.order.set_value(current.order)
            words = GENRE_WORDS.get(kind, "genres")
            self.boost.title = f"Boost {words}"
            self.block.title = f"Never show {words}"
            choices = tuning.genre_choices(pool)
            self.boost.set_choices(choices, current.boost)
            self.block.set_choices(choices, current.block)
            for widget in (self.crowd_label, self.min_crowd, self.length_label, self.max_length):
                widget.setVisible(rated)
            self.saved.setVisible(rated)
            self.sequels.setVisible(kind == "anime")
            if rated:
                self.crowd_label.setText(f"Lowest {CROWD_WORDS[kind]}")
                stars = kind == "book"
                self.min_crowd.blockSignals(True)
                self.min_crowd.setRange(0.0, 5.0 if stars else 10.0)
                self.min_crowd.setSingleStep(0.25 if stars else 0.5)
                self.min_crowd.setDecimals(2 if stars else 1)
                self.min_crowd.setValue(current.min_crowd)
                self.min_crowd.blockSignals(False)
                self.max_length.blockSignals(True)
                self.max_length.setRange(0, LENGTH_MOST[kind])
                self.max_length.setSingleStep(10 if kind in ("film", "book") else 1)
                self.max_length.setSuffix(LENGTH_SUFFIX[kind])
                self.max_length.setValue(current.max_length)
                self.max_length.blockSignals(False)
                self.saved.setText(f"Include your {tuning.SAVED_WORDS[kind]}")
            # Rediscover's number is plays, and it has no Behind the score.
            self.show_match.setVisible(kind != "music_rediscover")
            self.show_details.setVisible(kind != "music_rediscover")
            for box, value in (
                (self.sequels, current.sequels),
                (self.saved, current.saved),
                (self.show_match, current.show_match),
                (self.show_details, current.show_details),
            ):
                box.blockSignals(True)
                box.setChecked(value)
                box.blockSignals(False)
            self.filter_column.setVisible(True)
            self.show_settings(stored)
            self.reset_button.setEnabled(not tuning.is_default(kind, current))
        finally:
            self._filling = False

    def show_settings(self, stored: dict[str, object]) -> None:
        """The list settings as saved (after a recompute, say), for the list in front."""
        self._filling, was = True, self._filling
        try:
            self.stored = dict(stored)
            wanted = set(settings_for(self.kind)) if self.kind else set()
            for key, widget in self.inputs.items():
                shown = key in wanted
                widget.setVisible(shown)
                self.rows[key].setVisible(shown)
                if key in stored:
                    widget.blockSignals(True)
                    _set_input(widget, settings.BY_KEY[key], stored[key])
                    widget.blockSignals(False)
        finally:
            self._filling = was

    def set_counts(self, shown: int, pool: int) -> None:
        self.count_line.setText(f"Showing {shown} of {pool}" if pool else "")

    # -- changes ----------------------------------------------------------------

    def current(self) -> Tuning:
        return replace(
            self.tuning,
            taste=self.taste.value(),
            discovery=self.discovery.value(),
            era=self.era.value(),
            wild=self.wild.value() or self.tuning.wild,
            order=self.order.value() or self.tuning.order,
            boost=sorted(self.boost.picked),
            block=sorted(self.block.picked),
            min_crowd=self.min_crowd.value(),
            max_length=self.max_length.value(),
            sequels=self.sequels.isChecked(),
            saved=self.saved.isChecked(),
            show_match=self.show_match.isChecked(),
            show_details=self.show_details.isChecked(),
        )

    def _changed(self, *_args) -> None:
        if self._filling or not self.kind:
            return
        self.tuning = self.current()
        self.reset_button.setEnabled(not tuning.is_default(self.kind, self.tuning))
        self.tuned.emit(self.kind, self.tuning)

    def reset(self) -> None:
        if not self.kind:
            return
        start = replace(
            tuning.defaults(self.kind),
            show_match=self.tuning.show_match,
            show_details=self.tuning.show_details,
        )
        self.show_list(self.kind, self.title.text()[5:], self.pool, start, self.stored)
        self.tuned.emit(self.kind, self.tuning)

    def _setting_edited(self, *_args) -> None:
        if not self._filling:
            self._settings_timer.start()  # typed digits wait for the last one

    def edited_settings(self) -> tuple[dict[str, object], list[str]]:
        """The list settings changed from what's saved, and what's wrong with any that
        can't be saved as they are."""
        changed, errors = {}, []
        for key in settings_for(self.kind):
            value = _read_input(self.inputs[key])
            try:
                typed = settings.validate(key, value)
            except settings.SettingError as exc:
                errors.append(str(exc))
                continue
            if key not in self.stored or typed != self.stored[key]:
                changed[key] = value
        return changed, errors

    def _send_settings(self) -> None:
        changed, errors = self.edited_settings()
        self.settings_note.setText(" ".join(errors) or SETTINGS_NOTE)
        self.settings_note.setProperty("role", "error" if errors else "muted")
        self.settings_note.style().unpolish(self.settings_note)
        self.settings_note.style().polish(self.settings_note)
        if changed:
            self.stored.update(typed_settings(changed))
            self.settings_changed.emit(changed)

    def flush(self) -> None:
        """Send a setting change still waiting on its pause (the page is going away)."""
        if self._settings_timer.isActive():
            self._settings_timer.stop()
            self._send_settings()


def typed_settings(values: dict) -> dict[str, object]:
    """The panel's settings as they read back once saved."""
    return {key: settings.validate(key, value) for key, value in values.items()}


def write_settings(conn, values: dict) -> None:
    """Save the panel's list settings in one go (on the write queue's thread)."""
    with db.transaction(conn):
        for key, value in values.items():
            settings.set_value(conn, key, value)


def stored_settings(conn) -> dict[str, object]:
    return {key: settings.get(conn, key) for key in PANEL_SETTINGS}
