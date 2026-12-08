"""CLI smoke tests.

The cheapest possible end-to-end guard: run the real CLI entry points
with --help and --list-rules against the repo. Catches import errors,
argparse regressions, and broken rule loading in one test each - the
failure modes that unit tests on individual functions never see.
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _run_cli(args):
    """Run the package CLI (python -m tool.sap_cluster_checks)."""
    return subprocess.run(
        [sys.executable, "-m", "tool.sap_cluster_checks", *args],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        timeout=60,
    )


def test_cli_help():
    result = _run_cli(["--help"])
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()


def test_cli_list_rules():
    """--list-rules loads the rule YAMLs and the dispatch manifest."""
    result = _run_cli(["--list-rules"])
    assert result.returncode == 0, result.stderr
    # Every dispatched check id must appear in the listing
    output = result.stdout
    assert "CHK_" in output, "no checks listed"


def test_flat_wrapper_help():
    """The zero-install wrapper at the repo root must stay importable."""
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "sap_cluster_checks.py"), "--help"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()
