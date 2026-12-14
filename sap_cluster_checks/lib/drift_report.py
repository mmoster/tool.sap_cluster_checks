"""Changes-since-last-run report (--cron mode).

Compares the run's analysis YAML against the previous run's YAML in
the same config directory and prints what changed: new failures,
resolved findings, and checks that appeared or disappeared (for
example after a MANUALLY applied tool update brought new checks).

Known limitation: analysis filenames carry second granularity (C32:
one timestamp per run), so a rerun writing in the SAME second as the
previous run silently overwrites its YAML - the baseline is then
re-established. Production cron granularity is minutes, so scheduled
runs cannot collide.

The report is print-only: cron mails the stdout of the run, and the
exit code (0 healthy / 1 failed checks / 2 installation incomplete)
stays the machine-readable contract for monitoring wrappers.
"""

import logging
from pathlib import Path

import yaml

from ..version import __version__

logger = logging.getLogger(__name__)

# Statuses that count as a failure for the drift comparison. The
# analysis YAML stores plain strings ('FAILED', 'ERROR', ...).
FAILING_STATUSES = {"FAILED", "ERROR"}

# Display caps so a large diff cannot flood the cron mail
MAX_LINES_PER_SECTION = 15


def _is_failing(result: dict) -> bool:
    return str(result.get("status", "")) in FAILING_STATUSES


def _index(results: list) -> dict:
    """Index a result list by (check_id, node)."""
    return {(r.get("check_id"), r.get("node")): r for r in results}


def _short(message: str, limit: int = 80) -> str:
    message = (message or "").replace("\n", " ").strip()
    return message if len(message) <= limit else message[: limit - 3] + "..."


def build_run_diff(baseline_results: list, current_results: list) -> dict:
    """Pure comparison of two analysis-YAML result lists.

    Returns a dict with four lists:
    - new_failures: failing now, not failing in the baseline (or absent)
    - resolved: passing/skipped now, failing in the baseline
    - new_checks: check_ids present now, absent from the baseline
    - removed_checks: check_ids in the baseline, absent now
    """
    base = _index(baseline_results)
    cur = _index(current_results)
    base_ids = {r.get("check_id") for r in baseline_results}
    cur_ids = {r.get("check_id") for r in current_results}

    new_failures = [
        r for key, r in cur.items() if _is_failing(r) and not _is_failing(base.get(key, {}))
    ]
    resolved = [
        r for key, r in cur.items() if not _is_failing(r) and key in base and _is_failing(base[key])
    ]

    new_checks = [r for key, r in cur.items() if r.get("check_id") not in base_ids]
    removed_checks = sorted(base_ids - cur_ids)
    return {
        "new_failures": new_failures,
        "resolved": resolved,
        "new_checks": new_checks,
        "removed_checks": removed_checks,
    }


def _print_section(title: str, entries: list, formatter) -> None:
    if not entries:
        return
    print(f"\n  {title} ({len(entries)}):")
    for entry in entries[:MAX_LINES_PER_SECTION]:
        print(f"    {formatter(entry)}")
    if len(entries) > MAX_LINES_PER_SECTION:
        print(f"    ... and {len(entries) - MAX_LINES_PER_SECTION} more")


def print_changes_since_last_run(config_dir, current_report) -> None:
    """Print the changes report for the run that just wrote current_report.

    The baseline is the newest OTHER analysis YAML in config_dir (the
    current run's YAML is the newest). Never raises: a missing or
    unreadable baseline degrades to a first-run notice.
    """
    if not current_report:
        logger.debug("drift report skipped: no analysis YAML (report step disabled?)")
        return
    current_report = Path(current_report)
    if not current_report.exists():
        logger.debug("drift report skipped: analysis YAML %s not found", current_report)
        return

    try:
        from ..report_generator import find_analysis_yamls

        reports = find_analysis_yamls(Path(config_dir))
    except Exception as e:  # noqa: BLE001 - report degradation, never fatal
        logger.debug("drift report: finding reports failed: %s", e)
        return

    baseline_path = next((p for p in reports if p.resolve() != current_report.resolve()), None)

    print("\n" + "=" * 63)
    print(f" Changes since last run (tool {__version__})")
    print("=" * 63)

    if baseline_path is None:
        print("\n  First scheduled run - no previous report to compare against.")
        print("  This run establishes the baseline for the next run.")
        return

    try:
        baseline = yaml.safe_load(baseline_path.read_text(encoding="utf-8")) or {}
        current = yaml.safe_load(current_report.read_text(encoding="utf-8")) or {}
    except Exception as e:  # noqa: BLE001 - unreadable baseline degrades
        print(f"\n  [WARN] Cannot read previous report for comparison: {e}")
        return

    baseline_ts = str(baseline.get("timestamp", "unknown"))[:19]
    diff = build_run_diff(baseline.get("results", []), current.get("results", []))

    print(f"\n  Previous run: {baseline_ts}")

    if not (
        diff["new_failures"] or diff["resolved"] or diff["new_checks"] or diff["removed_checks"]
    ):
        print("\n  No changes versus the previous run.")
        return

    _print_section(
        "NEW FAILURES",
        diff["new_failures"],
        lambda r: (
            f"[{str(r.get('severity', 'WARN'))[:5]}] "
            f"{r.get('check_id')} ({r.get('node') or 'all'}): {_short(r.get('message'))}"
        ),
    )
    _print_section(
        "RESOLVED",
        diff["resolved"],
        lambda r: (
            f"{r.get('check_id')} ({r.get('node') or 'all'}): now {str(r.get('status', '?'))}"
        ),
    )
    _print_section(
        "NEW CHECKS",
        diff["new_checks"],
        lambda r: (
            f"{r.get('check_id')} ({r.get('node') or 'all'}): "
            f"{str(r.get('status', '?'))} - {_short(r.get('message'))}"
        ),
    )
    if diff["removed_checks"]:
        print(f"\n  REMOVED CHECKS ({len(diff['removed_checks'])}):")
        for check_id in diff["removed_checks"][:MAX_LINES_PER_SECTION]:
            print(f"    {check_id} (no longer shipped by this tool version)")
