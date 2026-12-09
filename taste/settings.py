"""Per-profile settings, stored in each profile's app_settings table.

One registry defines every setting's type, default, validation, and group, so
the Settings page, the CLI, and the report views all agree.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from taste.db import utc_now


class SettingError(ValueError):
    """A setting value failed validation."""


CAPTURE_SCOPES = {
    "desktop_only": "Desktop only",
    "mobile_only": "Phone only",
    "all_devices": "All devices",
    "unknown": "Not sure",
}

# Used when the scope note setting is blank.
STANDARD_SCOPE_NOTES = {
    "desktop_only": (
        "Desktop listening only. Only desktop plays reach Last.fm, so this is a sample "
        "of the listening, not all of it."
    ),
    "mobile_only": (
        "Phone listening only. Only phone plays reach Last.fm, so this is a sample "
        "of the listening, not all of it."
    ),
    "all_devices": "All devices. Every device used for listening scrobbles to Last.fm.",
    "unknown": (
        "Capture scope not set. It isn't known which devices scrobble to Last.fm, so "
        "treat this as a sample of the listening, not all of it."
    ),
}


CLOCK_FORMATS = {"12h": "12-hour (10:52 PM)", "24h": "24-hour (22:52)"}
WEEK_STARTS = {"sunday": "Sunday", "monday": "Monday"}
SYNC_ON_LAUNCH = {"off": "Off", "launch": "Every time the app opens", "daily": "Once a day"}
SYNC_WHILE_OPEN = {"off": "Off", "3h": "Every 3 hours", "6h": "Every 6 hours"}
SYNC_WHILE_OPEN_HOURS = {"3h": 3, "6h": 6}
# How often a profile is backed up automatically, and how many backups are kept (the
# defaults are what every profile did before these were settings).
BACKUP_EVERY = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly (every 30 days)"}
BACKUP_EVERY_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}
BACKUP_KEEP = {"2": "The last 2", "4": "The last 4", "8": "The last 8", "12": "The last 12"}
LASTFM_HISTORY = {
    "all": "All of it",
    "5": "The last 5 years",
    "2": "The last 2 years",
    "1": "The last year",
}
REPORT_SPANS = {"all": "All time", "year": "The latest year"}
REC_MODELS = {
    "usual": "Usual",
    "details": "More details",
    "similar": "Similar titles",
    "blend": "Blend",
}
# What a list's model setting can hold: Auto picks one of REC_MODELS for each list.
REC_MODEL_CHOICES = {"auto": "Auto", **REC_MODELS}
SIGNAL_CHOICES = {"auto": "Auto (on where it helps)", "on": "On", "off": "Off"}
MIX_BALANCE = {
    "balanced": "Balanced",
    "best": "Best first",
    "rotation": "Strict rotation",
}
REC_MODEL_DESCRIPTIONS = {
    "auto": (
        "Checks each model on your own ratings, list by list, and uses the one that "
        "guessed them best. Usual stays unless another is clearly better."
    ),
    "usual": (
        "Starts from the crowd's score and adjusts for how you usually differ from it, "
        "plus the genres and studios you rate higher or lower."
    ),
    "details": (
        "Also learns from the kind of title: its length, era, source, popularity, "
        "and the people behind it."
    ),
    "similar": "Looks at the titles you rated that are most like this one.",
    "blend": "Mixes the three above, weighted by how well each did on your ratings.",
}
REC_MODEL_HELP = " ".join(
    f"{REC_MODEL_CHOICES[name]}: {description}"
    for name, description in REC_MODEL_DESCRIPTIONS.items()
)
REC_MODEL_HELP += (
    " Checks use cached ratings and details, as in the lab. This setting changes only this list."
)
DASHBOARD_CARDS = {
    "taste": "Your taste",
    "crowd": "You vs the crowd",
    "scores": "Your scores",
    "month": "This month",
    "airing": "Airing now",
    "recent": "Recently finished",
    "repeat": "On repeat",
    "weeks": "Plays per week",
    "trend": "Taste over time",
    "genres": "Genres vs MAL",
    "books": "Recently read",
    "films": "Films rated",
    "tv": "TV rated",
}

ANIME_TYPES = {
    "tv": "TV",
    "movie": "Movie",
    "ona": "ONA",
    "ova": "OVA",
    "special": "Special",
    "tv_special": "TV special",
    "music": "Music",
}

# Headings on the Settings page, in order. Every setting names one. "Sources" settings
# sit in the Sources card's rows; the rest are the Profile settings form.
GROUPS = [
    "Sources",
    "Profile",
    "Last.fm",
    "Reports",
    "Recommendations",
    "Recaps",
    "Syncing and storage",
    "Backups",
]
FORM_GROUPS = GROUPS[1:]


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str  # text, int, float, bool, choice, multichoice, timezone
    default: Any
    help: str = ""
    choices: dict[str, str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    max_length: int = 200
    group: str = "Profile"
    advanced: bool = False  # shown only in the Settings page's Advanced mode


SETTINGS: list[Setting] = [
    Setting(
        "mal_username",
        "MyAnimeList username",
        "text",
        "",
        "Your MyAnimeList username. Your anime list has to be public.",
        group="Sources",
    ),
    Setting(
        "lastfm_username",
        "Last.fm username",
        "text",
        "",
        "Your Last.fm username.",
        group="Sources",
    ),
    Setting(
        "display_name",
        "Display name",
        "text",
        "",
        "The profile's name at the top of the sidebar. Leave it blank to use the profile ID.",
    ),
    Setting(
        "timezone",
        "Time zone",
        "timezone",
        "America/Phoenix",
        "Used for the times shown in the app, and to put your plays in the right hour, "
        "day, and month.",
    ),
    Setting(
        "include_nsfw",
        "Include NSFW anime",
        "bool",
        True,
        "Show anime MyAnimeList marks as adult on your pages, recaps, and suggestions. Off, "
        "they still sync and count in your numbers, but are never named or pictured. Their "
        "posters stay hidden on the Dashboard either way.",
    ),
    Setting(
        "clock_format",
        "Clock",
        "choice",
        "12h",
        "How times read everywhere in the app, from when you last synced to Rev's cards.",
        choices=CLOCK_FORMATS,
    ),
    Setting(
        "week_start",
        "Weeks start on",
        "choice",
        "sunday",
        "The first day of the week for plays per week, plays by day, and Rev's calendar.",
        choices=WEEK_STARTS,
    ),
    Setting(
        "dashboard_cards",
        "Dashboard cards",
        "multichoice",
        ",".join(DASHBOARD_CARDS),
        "Which cards the Dashboard shows. The ones left share the room.",
        choices=DASHBOARD_CARDS,
        advanced=True,
    ),
    Setting(
        "show_hot_takes",
        "Show hot takes",
        "bool",
        True,
        "Show the Hot takes card on the Anime, Books, and Films and TV pages: the titles you "
        "rate furthest from everyone else. Off, the card is hidden.",
    ),
    Setting(
        "hot_takes_count",
        "Hot takes to show",
        "int",
        5,
        "How many titles each side of the Hot takes card lists, from 1 to 10.",
        minimum=1,
        maximum=10,
    ),
    Setting(
        "hot_takes_skip_dropped",
        "Leave dropped titles out of hot takes",
        "bool",
        False,
        "Skip anime you dropped on MyAnimeList and books you marked Did not finish on "
        "Hardcover. TMDB has no dropped list, so Films and TV are unchanged.",
    ),
    Setting(
        "lastfm_capture_scope",
        "Which devices scrobble to Last.fm?",
        "choice",
        "unknown",
        "Tells the reports how much of your listening reaches Last.fm. Plays synced from "
        "now on get this label; older plays keep theirs.",
        choices=CAPTURE_SCOPES,
        group="Last.fm",
    ),
    Setting(
        "lastfm_scope_note",
        "Last.fm scope note",
        "text",
        "",
        "Your own wording for the note shown with Last.fm reports. Leave it blank for the "
        "standard note.",
        max_length=500,
        group="Last.fm",
        advanced=True,
    ),
    Setting(
        "genre_min_sample",
        "Genre minimum sample",
        "int",
        5,
        "Genres with fewer of your scored shows than this are left out of the genre charts.",
        minimum=1,
        maximum=1000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "in_line_threshold",
        "In-line threshold",
        "float",
        0.25,
        "How close to the MAL average, in points, still counts as in line. Used in the "
        "genre report export.",
        minimum=0,
        maximum=9,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "top_n_all_time",
        "Top N, all time",
        "int",
        50,
        "How many artists and tracks the all-time reports keep. The Reports page shows the top 10.",
        minimum=1,
        maximum=1000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "top_n_per_year",
        "Top N, per year",
        "int",
        25,
        "How many artists and tracks each year keeps in the yearly report exports.",
        minimum=1,
        maximum=1000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "top_n_per_month",
        "Top N, per month",
        "int",
        10,
        "How many artists and tracks each month keeps in the monthly report exports.",
        minimum=1,
        maximum=1000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "hot_takes_min_mal",
        "MAL scorers before a hot take",
        "int",
        100,
        "A show counts in the Anime page's Hot takes only once this many people have scored it "
        "on MAL, so an average from a few early scores can't top the list.",
        minimum=1,
        maximum=1000000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "hot_takes_min_hardcover",
        "Hardcover ratings before a hot take",
        "int",
        20,
        "A book counts in the Books page's Hot takes only once this many people have rated it "
        "on Hardcover.",
        minimum=1,
        maximum=1000000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "hot_takes_min_tmdb",
        "TMDB votes before a hot take",
        "int",
        100,
        "A film or show counts in the Films and TV page's Hot takes only once this many people "
        "have voted on it on TMDB.",
        minimum=1,
        maximum=1000000,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "report_span",
        "Report pages open on",
        "choice",
        "all",
        "What each Reports page shows when you open a profile: all time, or its latest year.",
        choices=REPORT_SPANS,
        group="Reports",
        advanced=True,
    ),
    Setting(
        "rec_count",
        "Recommendations per list",
        "int",
        30,
        "How many cards each For You tab shows.",
        minimum=5,
        maximum=200,
        group="Recommendations",
    ),
    Setting(
        "rec_min_raters",
        "Minimum MAL raters for anime suggestions",
        "int",
        5000,
        "Skips shows rated by fewer MyAnimeList users than this, since their scores are "
        "less settled.",
        minimum=0,
        maximum=5_000_000,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_media_types",
        "Anime types to suggest",
        "multichoice",
        "tv,movie,ona,ova",
        "Only these kinds of anime are suggested.",
        choices=ANIME_TYPES,
        group="Recommendations",
    ),
    Setting(
        "rec_include_plan_to_watch",
        "Include my Plan to Watch in suggestions",
        "bool",
        True,
        "Also suggest shows already on your Plan to Watch, with a label.",
        group="Recommendations",
    ),
    Setting(
        "film_prior_votes",
        "TMDB votes before an average is trusted",
        "int",
        1000,
        "Film and TV suggestions trust a TMDB average from this many votes halfway, the rest being "
        "TMDB's typical average, so a new title's early hype counts for less. 0 trusts every "
        "average as it is.",
        minimum=0,
        maximum=1_000_000,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_seed_artists",
        "Artists to base music suggestions on",
        "int",
        50,
        "How many of your most played artists from the past year music suggestions start "
        "from. Recent plays count more.",
        minimum=5,
        maximum=200,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_model_anime",
        "Anime rating model",
        "choice",
        "auto",
        REC_MODEL_HELP,
        choices=REC_MODEL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_model_film",
        "Film rating model",
        "choice",
        "auto",
        REC_MODEL_HELP,
        choices=REC_MODEL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_model_tv",
        "TV rating model",
        "choice",
        "auto",
        REC_MODEL_HELP,
        choices=REC_MODEL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_model_book",
        "Book rating model",
        "choice",
        "auto",
        REC_MODEL_HELP,
        choices=REC_MODEL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_dismissal_signal",
        "Learn a little from Not interested",
        "bool",
        True,
        "Pull down genres and credited people a little when they're shared with picks you "
        "said Not interested to, and with anime and books you dropped without rating. "
        "Only lists using Usual use this signal.",
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_recent_ratings",
        "Give recent ratings more weight",
        "choice",
        "auto",
        "Weight dated ratings from the last two years 25% more. MAL uses the last list edit. "
        "Undated ratings keep their usual weight. Auto turns it on only for a list where it "
        "predicts your held-out ratings better. Only lists using Usual use this signal.",
        choices=SIGNAL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "rec_theme_transfer",
        "Borrow themes for TV and books",
        "choice",
        "auto",
        "Let sparse TV and book ratings borrow a little theme evidence from other media. "
        "Auto turns it on only for a list where it predicts your held-out ratings better. "
        "Only lists using Usual use this signal.",
        choices=SIGNAL_CHOICES,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "mix_balance",
        "Across media order",
        "choice",
        "balanced",
        "Order cross-media picks from anime, films, TV, and books. Balanced makes room for "
        "each medium in the first ten and limits streaks while other media have picks. "
        "Best first follows cross support. Strict rotation takes one pick from each "
        "available medium in turn. This changes Across media only.",
        choices=MIX_BALANCE,
        group="Recommendations",
        advanced=True,
    ),
    Setting(
        "drift_min_titles",
        "Titles before a yearly comparison",
        "int",
        10,
        "Compare a medium only when both years have this many finished, read, or rated titles.",
        minimum=2,
        maximum=1000,
        group="Recaps",
        advanced=True,
    ),
    Setting(
        "drift_min_plays",
        "Plays before a yearly music comparison",
        "int",
        100,
        "Compare recorded listening only when both years have at least this many plays.",
        minimum=10,
        maximum=100000,
        group="Recaps",
        advanced=True,
    ),
    Setting(
        "recap_monthly",
        "Make a recap every month",
        "bool",
        True,
        "After a month ends, make its recap cards by themselves the next time the app opens "
        "or syncs, and keep them up to date for two weeks while late plays and dates come in.",
        group="Recaps",
        advanced=True,
    ),
    Setting(
        "recap_yearly",
        "Make a recap every year",
        "bool",
        True,
        "The same for each year, made in January.",
        group="Recaps",
        advanced=True,
    ),
    Setting(
        "lastfm_history",
        "Last.fm history to sync",
        "choice",
        "all",
        "How far back Last.fm plays are read. A shorter span makes the first sync faster "
        "and the database smaller, but reports count an artist as new the first time they "
        "appear in the synced plays. Choosing a longer span later reads the older plays on "
        "the next sync; a shorter one never deletes plays already synced.",
        choices=LASTFM_HISTORY,
        group="Syncing and storage",
    ),
    Setting(
        "lastfm_lookback_days",
        "Last.fm lookback days",
        "int",
        14,
        "Each sync looks this many days back for plays that reached Last.fm late.",
        minimum=0,
        maximum=365,
        group="Syncing and storage",
        advanced=True,
    ),
    Setting(
        "raw_retention_days",
        "Keep raw API pages for (days)",
        "int",
        180,
        "How many days to keep copies of the raw API responses. Older copies are cleared "
        "after each sync, except the newest of each and any still in use. 0 keeps them all.",
        minimum=0,
        maximum=3650,
        group="Syncing and storage",
        advanced=True,
    ),
    Setting(
        "sync_on_launch",
        "Sync when the app opens",
        "choice",
        "off",
        "Sync everything in the background when the app opens: every time, or only when "
        "the last sync was a day ago or more.",
        choices=SYNC_ON_LAUNCH,
        group="Syncing and storage",
    ),
    Setting(
        "sync_while_open",
        "Sync while the app is open",
        "choice",
        "off",
        "Sync everything in the background every few hours while the app stays open. A "
        "sync that comes due while something else is running waits for the next one.",
        choices=SYNC_WHILE_OPEN,
        group="Syncing and storage",
    ),
    Setting(
        "auto_backup",
        "Back up automatically",
        "bool",
        True,
        "While the app is open it saves a copy of this profile (history, recaps and "
        "picture, never your keys) in the backup folder, as often as you choose below.",
        group="Backups",
    ),
    Setting(
        "backup_every",
        "How often to back up",
        "choice",
        "weekly",
        "A backup is made when the last one is older than this: a day, a week, or 30 days.",
        choices=BACKUP_EVERY,
        group="Backups",
    ),
    Setting(
        "backup_keep",
        "Backups to keep",
        "choice",
        "4",
        "How many of this profile's newest backups stay in the backup folder. Older ones "
        "are deleted after a new one is saved.",
        choices=BACKUP_KEEP,
        group="Backups",
        advanced=True,
    ),
]
BY_KEY = {s.key: s for s in SETTINGS}


def _to_text(setting: Setting, value: Any) -> str:
    if setting.kind == "bool":
        return "1" if value else "0"
    return str(value)


def _from_text(setting: Setting, text: str) -> Any:
    if setting.kind == "int":
        return int(text)
    if setting.kind == "float":
        return float(text)
    if setting.kind == "bool":
        return text == "1"
    return text


def validate(key: str, raw: Any) -> Any:
    """Check a raw value (form text, CLI text, or Python value) and return it typed."""
    setting = BY_KEY.get(key)
    if setting is None:
        raise SettingError(f"Unknown setting: {key}")
    if setting.kind == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "on", "yes"}
    if setting.kind == "multichoice":
        return _validate_multichoice(setting, raw)
    text = str(raw).strip()
    if setting.kind in ("int", "float"):
        try:
            value = int(text) if setting.kind == "int" else float(text)
        except ValueError:
            raise SettingError(f"{setting.label} must be a number.") from None
        if not math.isfinite(value):  # "nan" passed every range check before
            raise SettingError(f"{setting.label} must be a number.")
        if setting.minimum is not None and value < setting.minimum:
            raise SettingError(f"{setting.label} must be at least {setting.minimum:g}.")
        if setting.maximum is not None and value > setting.maximum:
            raise SettingError(f"{setting.label} must be at most {setting.maximum:g}.")
        return value
    if setting.kind == "choice":
        if text not in (setting.choices or {}):
            raise SettingError(f"{setting.label}: pick one of the listed options.")
        return text
    if setting.kind == "timezone":
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError):
            raise SettingError(f"Unknown time zone: {text!r}.") from None
        return text
    if len(text) > setting.max_length:
        raise SettingError(f"{setting.label} is too long (max {setting.max_length}).")
    return text


def _validate_multichoice(setting: Setting, raw: Any) -> str:
    """A list or comma-separated text. Stored comma-separated, in the choices' order."""
    parts = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    picked = {str(p).strip().lower() for p in parts if str(p).strip()}
    choices = setting.choices or {}
    unknown = sorted(picked - set(choices))
    if unknown:
        raise SettingError(f"{setting.label}: no choice called {', '.join(unknown)}.")
    if not picked:
        raise SettingError(f"{setting.label}: pick at least one.")
    return ",".join(key for key in choices if key in picked)


AUTO_MODELS_KEY = "rec_models_auto"  # app_state: profiles moved from Usual to Auto


def ensure_defaults(conn: sqlite3.Connection) -> None:
    """Insert any missing settings with their defaults. Report views rely on every row existing."""
    now = utc_now()
    for setting in SETTINGS:
        conn.execute(
            "INSERT INTO app_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (setting_key) DO NOTHING",
            (setting.key, _to_text(setting, setting.default), now),
        )
    _move_models_to_auto(conn, now)


def _move_models_to_auto(conn: sqlite3.Connection, now: str) -> None:
    """Once per profile, the recommendation defaults of 5.1: a list still on Usual, the
    default before Auto existed, moves to Auto, which keeps Usual unless another model is
    clearly better on that list (a list set to another model stays as it was chosen),
    learning from Not interested, off by default before, is turned on, and the recency and
    theme switches move to Auto unless I had turned them on."""
    done = conn.execute(
        "SELECT 1 FROM app_state WHERE state_key = ?", (AUTO_MODELS_KEY,)
    ).fetchone()
    if done:
        return
    conn.execute(
        "UPDATE app_settings SET setting_value = 'auto', updated_at = ? "
        "WHERE setting_value = 'usual' AND setting_key IN "
        "('rec_model_anime', 'rec_model_film', 'rec_model_tv', 'rec_model_book')",
        (now,),
    )
    conn.execute(
        "UPDATE app_settings SET setting_value = '1', updated_at = ? "
        "WHERE setting_key = 'rec_dismissal_signal'",
        (now,),
    )
    # The two old on/off switches became Auto, On, or Off: one I turned on stays on.
    conn.execute(
        "UPDATE app_settings SET setting_value = CASE setting_value WHEN '1' THEN 'on' "
        "ELSE 'auto' END, updated_at = ? "
        "WHERE setting_key IN ('rec_recent_ratings', 'rec_theme_transfer')",
        (now,),
    )
    conn.execute(
        "INSERT INTO app_state (state_key, state_value, updated_at) VALUES (?, '1', ?) "
        "ON CONFLICT (state_key) DO NOTHING",
        (AUTO_MODELS_KEY, now),
    )


def get(conn: sqlite3.Connection, key: str) -> Any:
    """A setting's stored value, or its default when none is stored or the stored one
    can't be used: not a number, not finite, a choice or time zone this version doesn't
    know (an older version's, a hand edit). Such a value used to stop the profile from
    opening, or the recommendations from being built. A number outside its range is
    still read as stored: it can't break anything, and tests write small ones directly."""
    setting = BY_KEY[key]
    row = conn.execute(
        "SELECT setting_value FROM app_settings WHERE setting_key = ?", (key,)
    ).fetchone()
    if row is None:
        return setting.default
    try:
        value = _from_text(setting, row[0])
        if setting.kind in ("int", "float") and not math.isfinite(value):
            return setting.default
        if setting.kind in ("choice", "multichoice", "timezone"):
            validate(key, row[0])
    except (SettingError, ValueError):
        return setting.default
    return value


def get_all(conn: sqlite3.Connection) -> dict[str, Any]:
    return {s.key: get(conn, s.key) for s in SETTINGS}


def set_value(conn: sqlite3.Connection, key: str, raw: Any) -> Any:
    """Validate and store one setting. Returns the typed value."""
    value = validate(key, raw)
    conn.execute(
        "INSERT INTO app_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value, "
        "updated_at = excluded.updated_at",
        (key, _to_text(BY_KEY[key], value), utc_now()),
    )
    if key in ("lastfm_capture_scope", "lastfm_scope_note"):
        apply_source_notes(conn)
    if key == "timezone":
        from taste import local_time  # local import: local_time imports this module

        local_time.refresh(conn)
    return value


def lastfm_scope_note(conn: sqlite3.Connection) -> str:
    note = get(conn, "lastfm_scope_note")
    return note or STANDARD_SCOPE_NOTES[get(conn, "lastfm_capture_scope")]


def apply_source_notes(conn: sqlite3.Connection) -> None:
    """Copy the profile's Last.fm scope settings into core_sources, where reports read them."""
    conn.execute(
        "UPDATE core_sources SET default_capture_scope = ?, scope_note = ? WHERE source = 'lastfm'",
        (get(conn, "lastfm_capture_scope"), lastfm_scope_note(conn)),
    )


def timezone_names() -> list[str]:
    return sorted(available_timezones())
