"""Reading fields from API answers that may not hold what the documentation says.

One odd value (a title that's a number, an id of 1e999, a date that isn't one) used to
stop a whole sync. The `as_*` readers raise BadRow for a value that can't be used, and
`RowGuard` skips that one row: its writes are rolled back, the rest of the sync goes
on, and the sync's log says how many rows it skipped. The `opt_*` readers are for
fields that may simply be missing: anything unusable reads as None.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from taste.db import TIMESTAMP_FORMAT

# SQLite stores integers in 8 bytes; a bigger one fails the insert.
INT_MIN, INT_MAX = -(2**63), 2**63 - 1


class BadRow(ValueError):
    """A row from an API that can't be read. The message names the field, never a value."""

    def __init__(self, field: str) -> None:
        super().__init__(f"{field} isn't readable")
        self.field = field


def opt_int(value: Any) -> int | None:
    """A whole number from an int, a whole float, or a string of digits, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(value.strip())
        except ValueError:  # also a string too long to be a number
            return None
    else:
        return None
    return number if INT_MIN <= number <= INT_MAX else None


def opt_id(value: Any) -> int | None:
    """A source's id: a positive JSON integer and nothing else (not "12", not 12.0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= INT_MAX else None


def opt_float(value: Any) -> float | None:
    """A finite number from an int, a float, or a numeric string, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def opt_str(value: Any) -> str | None:
    """The text itself when it is text, else None."""
    return value if isinstance(value, str) else None


def opt_utc(value: Any) -> str | None:
    """An ISO 8601 timestamp as our UTC text, else None. One without an offset is UTC."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT)
    except (ValueError, OverflowError, OSError):
        return None


def _required(reader: Callable[[Any], Any]) -> Callable[[Any, str], Any]:
    def read(value: Any, field: str) -> Any:
        result = reader(value)
        if result is None:
            raise BadRow(field)
        return result

    return read


as_int = _required(opt_int)
as_id = _required(opt_id)
as_float = _required(opt_float)
as_str = _required(opt_str)
as_utc = _required(opt_utc)


class RowGuard:
    """Skip rows that raise BadRow, rolling back what each one wrote.

    Use inside a transaction: `with guard.row(): ...` per row. Each row runs under a
    savepoint, so a row that fails halfway leaves nothing behind.
    """

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.skipped: list[str] = []

    @contextmanager
    def row(self) -> Iterator[None]:
        self.conn.execute("SAVEPOINT bad_row")
        try:
            yield
        except BadRow as exc:
            self.conn.execute("ROLLBACK TO bad_row")
            self.conn.execute("RELEASE bad_row")
            self.skipped.append(exc.field)
        else:
            self.conn.execute("RELEASE bad_row")

    def report(self, name: str, noun: str, out: Callable[[str], None]) -> None:
        """One log line when anything was skipped: '<name>: skipped 2 <noun> ...'."""
        say_skipped(name, noun, self.skipped, out)


def say_skipped(name: str, noun: str, fields: list[str], out: Callable[[str], None]) -> None:
    if not fields:
        return
    kinds = ", ".join(sorted(set(fields)))
    out(f"{name}: skipped {len(fields)} {noun} that couldn't be read ({kinds})")


def lost_most(missing: set[Any], listed: set[Any]) -> bool:
    """Whether a read left out more than half of what was on a list. That is more likely a
    bad answer than me clearing my list, so it's worth a second read before removing."""
    return 2 * len(missing) > len(listed)
