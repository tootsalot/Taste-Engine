"""The app on a scaled Windows display (125%, 150%, 200%): nothing clipped, misaligned, or
drawn soft. Qt reads QT_SCALE_FACTOR when the application starts, so each scale runs
tests/scaling_probe.py in a process of its own and reports what it found."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("factor", ["1.25", "1.5", "2"])
def test_a_scaled_display_draws_every_page_cleanly(factor, tmp_path):
    env = {**os.environ, "QT_SCALE_FACTOR": factor, "QT_QPA_PLATFORM": "offscreen"}
    done = subprocess.run(
        [sys.executable, "-m", "tests.scaling_probe"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    report = json.loads(done.stdout.strip().splitlines()[-1])
    assert report["ratio"] == float(factor), "Qt didn't scale the display"
    assert not report["problems"], "\n".join(report["problems"])
