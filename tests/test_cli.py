import subprocess
import sys


def test_help_runs_without_keys():
    result = subprocess.run(
        [sys.executable, "-m", "analyst_auditor.interfaces.cli", "--help"],
        capture_output=True, text=True, env={"PATH": ""},
    )
    assert result.returncode == 0
    assert "config" in result.stdout
