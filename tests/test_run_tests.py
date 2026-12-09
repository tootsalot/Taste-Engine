"""The parallel test runner's pieces: how files are split and which tests get a retry."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import run_tests  # noqa: E402


def test_files_are_split_so_the_shards_take_about_as_long():
    times = {"a.py": 9.0, "b.py": 5.0, "c.py": 4.0, "d.py": 3.0, "e.py": 3.0}
    groups = run_tests.shards(list(times), times, 2)
    assert sorted(sum(times[f] for f in g) for g in groups) == [12.0, 12.0]
    assert sorted(f for g in groups for f in g) == sorted(times)  # each file once


def test_a_file_with_no_time_yet_counts_as_a_typical_one():
    groups = run_tests.shards(["a.py", "b.py", "new.py"], {"a.py": 10.0, "b.py": 1.0}, 2)
    # Costed like the median known file (10 s), it gets a shard to itself; costed as
    # nothing, it would have joined the short one.
    assert ["new.py"] in groups


def test_more_shards_than_files_leaves_none_empty():
    assert run_tests.shards(["a.py"], {}, 4) == [["a.py"]]


def test_only_named_tests_are_retried():
    lines = [
        "FAILED tests/test_a.py::test_one - AssertionError: no",
        "FAILED tests/test_a.py::test_two[x]",
        "ERROR tests/test_b.py::test_three - RuntimeError",
        "ERROR tests/test_c.py - ImportError",  # a file that didn't load: nothing to retry
        "FAILED tests/test_a.py::test_one - again",
        "E       assert False",
    ]
    assert run_tests.failed_ids(lines) == [
        "tests/test_a.py::test_one",
        "tests/test_a.py::test_two[x]",
        "tests/test_b.py::test_three",
    ]
