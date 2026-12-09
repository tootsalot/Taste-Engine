"""Run the test suite in several pytest processes at once.

Each test file goes to one of N shards, balanced by how long each file took last time
(tests/durations.json), and every shard is its own `python -m pytest` with its own temp
folder. Nothing beyond pytest is needed. Extra arguments go to every pytest run.

Some tests time fades, slides and waits, and a PC running every shard at once can be too
busy for them. So a test that fails gets one more try at the end, alone, and the run
names every test that only passed on that try. A crash or a hang is never retried.

    python scripts/run_tests.py                 # one shard per CPU, up to 8
    python scripts/run_tests.py -n 4 -x         # four shards, each stops at its first failure
    python scripts/run_tests.py --record        # also rewrite tests/durations.json

Exits with 0 when every shard passed, else 1.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
DURATIONS = TESTS / "durations.json"
MAX_SHARDS = 8  # past this, starting Qt and building the shared test libraries outweighs it
PROBLEM = re.compile(r"^(FAILED|ERROR) ")


def test_files() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in TESTS.glob("test_*.py"))


def load_durations() -> dict[str, float]:
    try:
        data = json.loads(DURATIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))}


def shards(files: list[str], durations: dict[str, float], n: int) -> list[list[str]]:
    """Longest file first onto the shard with the least time so far."""
    known = [durations[f] for f in files if f in durations]
    typical = sorted(known)[len(known) // 2] if known else 1.0
    cost = {f: durations.get(f, typical) for f in files}
    bins: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(n)]
    for f in sorted(files, key=lambda f: -cost[f]):
        i = min(range(n), key=lambda i: bins[i][0])
        bins[i] = (bins[i][0] + cost[f], [*bins[i][1], f])
    return [b for _, b in bins if b]


def file_times(junit: Path) -> dict[str, float]:
    """Seconds per test file from one shard's JUnit report."""
    times: dict[str, float] = {}
    try:
        tree = ET.parse(junit)
    except (OSError, ET.ParseError):
        return times
    for case in tree.iter("testcase"):
        module = (case.get("classname") or "").split(".")
        if len(module) >= 2 and module[0] == "tests":
            name = f"tests/{module[1]}.py"
            times[name] = times.get(name, 0.0) + float(case.get("time") or 0)
    return times


def pytest_command(
    work_dir: Path, tmp: str, junit: Path | None, extra: list[str], targets: list[str]
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "pytest",  # quiet already, from pyproject.toml; a second -q drops the summary
        "-p",
        "no:cacheprovider",
        "-o",
        "console_output_style=classic",
        "--basetemp",
        str(work_dir / tmp),
    ]
    if junit is not None:
        command += ["--junitxml", str(junit)]
    return [*command, *extra, *targets]


def failed_ids(lines: list[str]) -> list[str]:
    """The test ids on pytest's FAILED and ERROR summary lines."""
    found = []
    for ln in lines:
        if PROBLEM.match(ln):
            test = ln.split(" ", 1)[1].split(" - ", 1)[0].strip()
            if "::" in test and test not in found:
                found.append(test)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-n", type=int, default=min(os.cpu_count() or 2, MAX_SHARDS))
    parser.add_argument("--record", action="store_true", help="rewrite tests/durations.json")
    args, extra = parser.parse_known_args()

    files = test_files()
    groups = shards(files, load_durations(), max(1, args.n))
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="taste-tests-") as work:
        work_dir = Path(work)
        running = []
        for i, group in enumerate(groups):
            log = work_dir / f"shard-{i}.txt"
            junit = work_dir / f"shard-{i}.xml"
            handle = log.open("w", encoding="utf-8", errors="replace")
            process = subprocess.Popen(
                pytest_command(work_dir, f"tmp-{i}", junit, extra, group),
                cwd=ROOT,
                stdout=handle,
                stderr=subprocess.STDOUT,
                text=True,
            )
            running.append((i, process, handle, log, junit))
        print(f"{len(files)} test files in {len(groups)} shards", flush=True)

        crashed = False
        rerun: list[str] = []
        times: dict[str, float] = {}
        for i, process, handle, log, junit in running:
            code = process.wait()
            handle.close()
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            summary = next((ln for ln in reversed(lines) if ln.strip()), "(no output)")
            print(f"shard {i}: exit {code}, {summary.strip()}", flush=True)
            times.update(file_times(junit))
            if code == 0:
                continue
            ids = failed_ids(lines)
            for ln in [ln for ln in lines if ln.startswith("E ")][:30]:
                print(f"  {ln}")
            if code == 1 and ids:
                rerun += ids
            else:
                # A crash, a hang, or an error outside any test leaves nothing to retry:
                # show the end of the log.
                crashed = True
                for ln in lines[-40:]:
                    print(f"  {ln}")

        failed = crashed
        if rerun and not crashed:
            # Fades, slides and waits are timed, and a PC running every shard at once can
            # be too busy for them. Each test that failed gets one more try with nothing
            # else running; a real failure fails again.
            print(f"Trying {len(rerun)} failed test(s) again, one process, nothing else running")
            log = work_dir / "rerun.txt"
            with log.open("w", encoding="utf-8", errors="replace") as handle:
                code = subprocess.run(
                    pytest_command(work_dir, "tmp-rerun", None, extra, rerun),
                    cwd=ROOT,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    text=True,
                ).returncode
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            if code == 0:
                print("They passed. Only passed on the retry (timing under load):")
                for test in rerun:
                    print(f"  {test}")
            else:
                failed = True
                for ln in [ln for ln in lines if PROBLEM.match(ln) or ln.startswith("E ")]:
                    print(f"  {ln}")
                if not failed_ids(lines):
                    for ln in lines[-40:]:
                        print(f"  {ln}")

    print(f"{'Failed' if failed else 'Passed'} in {time.monotonic() - started:.0f} s")
    if args.record and not failed and not rerun:
        recorded = {f: round(times[f], 1) for f in sorted(times)}
        DURATIONS.write_text(json.dumps(recorded, indent=1) + "\n", encoding="utf-8")
        print(f"Wrote {DURATIONS.relative_to(ROOT).as_posix()}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
