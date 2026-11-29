"""The shared readers for odd API values, and the guard that skips a bad row."""

import pytest

from taste.sources import coerce


@pytest.mark.parametrize(
    "value, expected",
    [(7, 7), ("12", 12), (" 3 ", 3), (4.0, 4), (4.5, None), (1e999, None), (float("nan"), None),
     (True, None), (None, None), ("x", None), (2**63, None), ("9" * 5000, None), ([1], None)],
)  # fmt: skip
def test_opt_int(value, expected):
    assert coerce.opt_int(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [(7, 7), (0, None), (-1, None), ("7", None), (7.0, None), (True, None), (2**63, None)],
)
def test_opt_id_takes_only_positive_json_integers(value, expected):
    assert coerce.opt_id(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [(1.5, 1.5), (2, 2.0), ("6.5", 6.5), ("1e999", None), (float("inf"), None), (False, None),
     ("six", None), ({}, None)],
)  # fmt: skip
def test_opt_float(value, expected):
    assert coerce.opt_float(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-09-12T20:15:00.000Z", "2026-09-12 20:15:00"),
        ("2024-04-20T15:30:00-07:00", "2024-04-20 22:30:00"),
        ("2026-01-01", "2026-01-01 00:00:00"),
        ("not a date", None),
        (12, None),
        ("2" * 100, None),
    ],
)
def test_opt_utc(value, expected):
    assert coerce.opt_utc(value) == expected


def test_required_readers_name_the_field_and_never_the_value():
    with pytest.raises(coerce.BadRow) as info:
        coerce.as_int("example-secret-value", "episodes")
    assert info.value.field == "episodes"
    assert "example-secret-value" not in str(info.value)


def test_a_skipped_row_leaves_nothing_behind(conn):
    conn.execute("CREATE TABLE example_rows (n INTEGER)")
    guard = coerce.RowGuard(conn)
    conn.execute("BEGIN")
    for value in (1, "x", 3):
        with guard.row():
            conn.execute("INSERT INTO example_rows VALUES (0)")
            conn.execute("INSERT INTO example_rows VALUES (?)", (coerce.as_int(value, "n"),))
    conn.execute("COMMIT")
    assert [r[0] for r in conn.execute("SELECT n FROM example_rows")] == [0, 1, 0, 3]
    lines = []
    guard.report("Example", "rows", lines.append)
    assert lines == ["Example: skipped 1 rows that couldn't be read (n)"]
