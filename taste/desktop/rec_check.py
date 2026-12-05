"""The card at the foot of each Reports page: how well For You predicts me, from the
check saved with the latest recommendations (no fitting here)."""

from __future__ import annotations

import sqlite3

from taste import recommend
from taste.desktop.cards import chart_card
from taste.desktop.widgets import Card, label
from taste.recommend import comparison

TITLE = "How well For You predicts you"
NOTES = {
    "anime": "Each rating is hidden while the model learns from the rest, then guessed.",
    "screen": "Each rating is hidden while the model learns from the rest, then guessed.",
    "books": "Each rating is hidden while the model learns from the rest, then guessed.",
    "music": "Your last 90 days of plays are hidden, and Discover is built from the rest.",
}
# The For You lists behind each Reports page, with a heading when a page has two.
LISTS = {
    "anime": (("anime", ""),),
    "screen": (("film", "Films"), ("tv", "TV")),
    "books": (("book", ""),),
    "music": (("music_discover", ""),),
}


def check_card(section: str) -> Card:
    text = label("", wrap=True)
    card = chart_card(TITLE, text, NOTES[section])
    card.text = text
    return card


def check_lines(conn: sqlite3.Connection, section: str) -> str:
    parts = []
    for kind, heading in LISTS[section]:
        line = comparison.check_text(kind, recommend.latest_metrics(conn, kind).get("check"))
        parts.append(f"{heading}: {line}" if heading else line)
    return "\n\n".join(parts)


def show_check(card: Card, conn: sqlite3.Connection, section: str) -> None:
    card.text.setText(check_lines(conn, section))
