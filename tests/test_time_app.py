"""The invented-library timing script documents its optional model measurements."""

import subprocess
import sys


def test_timing_help_explains_model_benchmarks_without_running_the_app():
    result = subprocess.run(
        [sys.executable, "scripts/time_app.py", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--models" in result.stdout
    assert "Launch to first paint" not in result.stdout


def test_the_timing_script_hides_every_source_secret():
    """The account tokens from connecting TMDB and Hardcover were left in the environment."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "time_app.py"
    spec = importlib.util.spec_from_file_location("time_app_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    environ = {
        "PATH": "x",
        "MAL_CLIENT_ID": "fake",
        "HARDCOVER_ACCESS_TOKEN": "fake",
        "HARDCOVER_REFRESH_TOKEN": "fake",
        "TMDB_USER_TOKEN": "fake",
        "TMDB_ACCOUNT_ID": "fake",
    }
    assert sorted(module.private_env_names(environ)) == sorted(set(environ) - {"PATH"})
