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
exit code (0 healthy / 1 findings / 2 installation incomplete) stays
the machine-readable contract for monitoring wrappers. The printed
sections follow THE shared 'failed' definition (C28, B11): warning
findings appear in NEW WARNINGS, never as NEW FAILURES.
"""

import logging
from pathlib import Path

import yaml

from ..version import __version__
from .cluster_report import is_warning_finding_severity

logger = logging.getLogger(__name__)

# Statuses that count as a failure for the drift comparison. The
# analysis YAML stores plain strings ('FAILED', 'ERROR', ...).
FAILING_STATUSES = {"FAILED", "ERROR"}

# Display caps so a large diff cannot flood the cron mail
MAX_LINES_PER_SECTION = 15


def _is_warning_finding(result: dict) -> bool:
    """FAILED with WARNING/INFO severity: a warning finding, not a
    failure (THE shared definition, review round 2 C28 / B11)."""
    return str(result.get("status", "")) == "FAILED" and is_warning_finding_severity(
        str(result.get("severity", "WARN"))
    )


def _is_failing(result: dict) -> bool:
    """B11: the same 'failed' as the printed summary - a warning
    finding must not appear as a NEW FAILURE in the cron mail."""
    if str(result.get("status", "")) not in FAILING_STATUSES:
        return False
    return not _is_warning_finding(result)


def _index(results: list) -> dict:
    """Index a result list by (check_id, node).

    R-5 (five-pillar review 2026-12-16): the plain dict comprehension
    silently kept the LAST result for a duplicate (check_id, node) key -
    whether any check legitimately emits such duplicates was an open
    question. Duplicates are now logged (E1) and still last-wins, so
    the drift report's behavior is unchanged but no longer invisible.
    """
    indexed = {}
    for r in results:
        key = (r.get("check_id"), r.get("node"))
        if key in indexed:
            logger.warning(
                "drift_report: duplicate result key (check_id=%s, node=%s) - keeping the last result",
                key[0],
                key[1],
            )
        indexed[key] = r
    return indexed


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
    new_warnings = [
        r
        for key, r in cur.items()
        if _is_warning_finding(r) and not _is_warning_finding(base.get(key, {}))
    ]
    resolved = [
        r for key, r in cur.items() if not _is_failing(r) and key in base and _is_failing(base[key])
    ]

    new_checks = [r for key, r in cur.items() if r.get("check_id") not in base_ids]
    removed_checks = sorted(base_ids - cur_ids)
    return {
        "new_failures": new_failures,
        "new_warnings": new_warnings,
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
        # M4: cron mails the stdout - a debug-only skip was invisible.
        # The other skip cases below print; these two align with them.
        print("\n  No analysis YAML from this run - nothing to compare.")
        logger.debug("drift report skipped: no analysis YAML (report step disabled?)")
        return
    current_report = Path(current_report)
    if not current_report.exists():
        print(f"\n  [WARN] analysis YAML {current_report} not found - no drift comparison.")
        logger.debug("drift report skipped: analysis YAML %s not found", current_report)
        return

    try:
        from ..report_generator import find_analysis_yamls

        reports = find_analysis_yamls(Path(config_dir))
    except Exception as e:  # noqa: BLE001 - report degradation, never fatal
        # S-9: the drift report runs ONLY in cron - debug was invisible
        # in production; a warning tells the operator why there is no
        # drift output
        logger.warning("drift report: finding previous reports failed: %s", e)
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
        diff["new_failures"]
        or diff["new_warnings"]
        or diff["resolved"]
        or diff["new_checks"]
        or diff["removed_checks"]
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
        "NEW WARNINGS",
        diff["new_warnings"],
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
