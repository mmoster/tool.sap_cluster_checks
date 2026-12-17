"""End-of-run summary: result counts, installation status, the final
console output and the exit code.

Split out of lib/steps.py (review plan V2). summarize_check_results is
the ONE count definition shared by the console, the summary section
and the report.
"""

from datetime import datetime
import logging
import re

from ..access.config_display import delete_config, show_config
from ..access.discover_access import AccessDiscovery
from ..rules.engine import CheckStatus, Severity
from .install_checks import evaluate_install_steps
from .utils import prompt_choice

logger = logging.getLogger(__name__)


# Essential cluster commands - if these are missing, installation is needed
ESSENTIAL_COMMANDS = ["pacemaker", "corosync", "pcs", "crm_mon"]


# Sentinel the install prompt returns to request a rerun; run_all_checks
# loops on it instead of recursing (five-pillar M2 nit: run_all_checks ->
# finish_run -> run_all_checks burned a stack frame per monitor rerun).
RERUN = object()


INSTALL_STEP_KEYS = [
    ("subscription", "subscription_registered"),
    ("repos", "repos_enabled"),
    ("packages", "packages_installed"),
    ("pcsd", "pcsd_running"),
    ("cluster", "cluster_configured"),
    ("stonith", "stonith_configured"),
    ("hana_resources", "hana_resources"),
]


def results_count_line(check_results: list) -> str:
    """One-line counts of the run's results - THE same definition as the
    summary section and the report (M7, review round 2): the second
    summary in the run output used to re-count with its own filter
    (every FAILED status) and could disagree with the summary printed
    right before it; WARNING-severity findings get their own slot.
    """
    counts = summarize_check_results(check_results)
    line = (
        f"PASSED: {counts['passed']:3d}  FAILED: {counts['failed']:3d}"
        f"  SKIPPED: {counts['skipped']:3d}  ERROR: {counts['errors']:3d}"
    )
    if counts["warning_count"]:
        line += f"  WARN: {counts['warning_count']:3d}"
    return line


def _field(result, key, default=None):
    """Read a field from a CheckResult-like object or an analysis-YAML
    result dict (M1.4: the same helper serves live results and saved
    reports)."""
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


def reports_missing_packages(result) -> bool:
    """THE definition (M1.4, five-pillar review): a result that reports
    missing packages. Loose on purpose: the four hand-copies of this
    sniff had drifted into two variants - the exact rule wording
    ("Pacemaker package not found", pinned by CHK_PACKAGE_CONSISTENCY's
    acceptance cases) and the loose "package not found" (--suggest).
    The loose form matches both; any package-not-found finding points
    to the installation guide."""
    msg = (_field(result, "message", "") or "").lower()
    return "package not found" in msg


def missing_essential_commands(result) -> list:
    """THE definition (M1.4): the essential commands a result reports
    missing. Structured first - the engine records details
    ['missing_commands'] when a rule's command is unavailable (the old
    prose sniffing for "command 'X' not found" matched nothing since the
    message says 'Commands not found on ...' without quotes; the branch
    was dead in all four copies). The prose fallback keeps results from
    older recordings working."""
    details = _field(result, "details", None)
    if isinstance(details, dict):
        missing = details.get("missing_commands") or []
        if missing:
            return [c for c in missing if c in ESSENTIAL_COMMANDS]
    # prose fallback (results that predate the structured field)
    msg = (_field(result, "message", "") or "").lower()
    if "command '" not in msg or "not found" not in msg:
        return []
    match = re.search(r"command '(\w+)'", msg)
    if match and match.group(1) in ESSENTIAL_COMMANDS:
        return [match.group(1)]
    return []


def needs_install_trigger(results) -> bool:
    """Whether any result reports missing essential packages or commands
    (the exit-2 'installation required' path)."""
    return any(reports_missing_packages(r) or missing_essential_commands(r) for r in results or [])


def summarize_check_results(results: list) -> dict:
    """Pure: summary counts from check result objects (or anything with
    .status/.severity).

    ONE definition of 'failed' shared with the PDF report (review
    round 2, C28): a FAILED status with WARNING or INFO severity is a
    warning finding, not a failure. The executive summary used to
    count every FAILED status - 5 'Failed' in the summary over 2
    entries in the report's own Failed Checks section.
    """
    from .cluster_report import is_warning_finding_severity

    failed_results = [
        r
        for r in results
        if r.status == CheckStatus.FAILED and not is_warning_finding_severity(r.severity)
    ]
    warnings = [
        r
        for r in results
        if r.status == CheckStatus.FAILED and is_warning_finding_severity(r.severity)
    ]
    critical_failures = [
        r for r in failed_results if getattr(r.severity, "value", r.severity) == "CRITICAL"
    ]
    return {
        "total": len(results),
        "passed": sum(1 for r in results if r.status == CheckStatus.PASSED),
        "failed": len(failed_results),
        "skipped": sum(1 for r in results if r.status == CheckStatus.SKIPPED),
        "errors": sum(1 for r in results if r.status == CheckStatus.ERROR),
        "critical_failures": critical_failures,
        "warnings": warnings,
        "critical_count": len(critical_failures),
        "warning_count": len(warnings),
    }


def final_install_status(check) -> tuple:
    """Final installation-status probe (E1, review round 2).

    Fail-closed crash handling: the old inline 'except Exception: pass'
    left install_complete at its True initial value, so a CRASHED probe
    reported the cluster as fully configured. A crash now makes every
    step undeterminable (never 'missing') and logs the failure.

    Returns (install_complete, steps_done, missing_steps, unknown_steps,
    install_status).
    """
    try:
        install_status = check.check_install_status()
    except Exception as e:  # noqa: BLE001 - the boundary is logged
        logger.warning(
            "Installation status probe failed - treating all steps as undeterminable: %s", e
        )
        return False, 0, [], len(INSTALL_STEP_KEYS), {}
    steps_done, missing_steps, unknown_steps = evaluate_install_steps(install_status)
    install_complete = steps_done >= len(INSTALL_STEP_KEYS) and not unknown_steps
    return install_complete, steps_done, missing_steps, unknown_steps, install_status


def _print_run_banner(check) -> None:
    """The 'Health Check Complete' banner with cluster and node facts.
    Verbatim from finish_run (M2, five-pillar review)."""
    print("\n" + "=" * 63)
    print(" Health Check Complete")
    print("=" * 63)
    print(f"Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # Show cluster and nodes info
    if check.access_config:
        nodes = list(check.access_config.nodes.keys())
        # Find cluster name from config (display name, never the
        # cluster_id key - multi-cluster work instruction 2026-12-17)
        cluster_name = None
        for ckey, cinfo in check.access_config.clusters.items():
            if set(cinfo.get("nodes", [])) == set(nodes) or any(
                n in nodes for n in cinfo.get("nodes", [])
            ):
                cluster_name = cinfo.get("cluster_name", ckey)
                break

        if cluster_name:
            print(f"Cluster: {cluster_name}")
        print(f"Nodes checked: {', '.join(sorted(nodes))}")

        # Show detected HANA landscape from CHK_CLUSTER_TYPE
        if check.check_results:
            for r in check.check_results:
                if hasattr(r, "check_id") and r.check_id == "CHK_CLUSTER_TYPE":
                    cluster_type = (
                        r.details.get("cluster_type", "Unknown") if r.details else "Unknown"
                    )
                    print(f"HANA Landscape: {cluster_type}")
                    if r.message and "configuration" in r.message:
                        print(f"  ({r.message})")
                    break


def _print_steps_listing(check, results: dict, failed_steps: list) -> None:
    """The per-step status listing with the failing-step labels
    (shown when there are findings). Verbatim from finish_run."""
    # Show all steps with status and results (only when there are issues)
    print("\nSteps completed:")
    step_names = {
        "access": "Access Discovery",
        "config": "Cluster Configuration",
        "pacemaker": "Pacemaker/Corosync",
        "sap": "SAP HANA",
        "report": "Report Generation",
    }

    # Map check IDs to steps for counting (from dispatch manifest)
    step_checks = {}
    for sn in ["config", "pacemaker", "sap"]:
        step_checks[sn] = check.dispatch.get_all_check_ids(sn)

    for step, success in results.items():
        name = step_names.get(step, step)

        # Get detailed results for this step
        if step == "access":
            nodes = check.access_config.nodes if check.access_config else {}
            accessible = sum(1 for n in nodes.values() if n.get("preferred_method"))
            total = len(nodes)
            if accessible == total and total > 0:
                print(f"  [{accessible}/{total}] {name}: PASSED")
            else:
                print(f"  [{accessible}/{total}] {name}: {accessible} node(s) accessible")
        elif step in step_checks and check.check_results:
            check_ids = step_checks[step]
            step_results = [r for r in check.check_results if r.check_id in check_ids]
            # F-7 (re-review 2026-12-17): THE shared count rule (C28) -
            # FAILED with WARNING/INFO severity is a warning, not a
            # failure; the per-step line used to count both as 'failed'
            step_counts = summarize_check_results(step_results)
            passed = step_counts["passed"]
            failed = step_counts["failed"]
            warned = step_counts["warning_count"]
            skipped = step_counts["skipped"]
            errors = step_counts["errors"]
            total = len(step_results)

            logger.debug(
                "%s: %s",
                step,
                [(r.check_id, str(r.status), r.node) for r in step_results],
            )

            # Show ratio and details
            if passed == total and total > 0:
                print(f"  [{passed}/{total}] {name}: PASSED")
            else:
                details = []
                if failed:
                    details.append(f"{failed} failed")
                if warned:
                    details.append(f"{warned} warning{'s' if warned != 1 else ''}")
                if skipped:
                    details.append(f"{skipped} skipped")
                if errors:
                    details.append(f"{errors} errors")
                detail_str = f" ({', '.join(details)})" if details else ""
                print(f"  [{passed}/{total}] {name}{detail_str}")

                # List failed checks so the user doesn't have to scroll up
                failed_results = [r for r in step_results if r.status == CheckStatus.FAILED]
                for r in failed_results:
                    sev = "CRIT" if r.severity == Severity.CRITICAL else "WARN"
                    print(f"           [{sev}] {r.check_id}: {r.message}")
        elif step == "report":
            print(f"  [OK] {name}")
        else:
            status_icon = "[OK]" if success else "[FAIL]"
            print(f"  {status_icon} {name}")

    if failed_steps:
        failed_labels = [step_names.get(s, s) for s in failed_steps]
        print(f"\n[WARNING] Steps with failures: {', '.join(failed_labels)}")


def _install_prompt_loop(check):
    """The ACTION REQUIRED installation prompt with its option loop
    ([Enter] rerun, [i] guide, [d] delete reports, [q] quit).

    Returns exit code 2 - or RERUN, which run_all_checks loops on.
    Verbatim from finish_run."""
    # needs_install was checked by the caller
    if True:
        print("\n" + "=" * 63)
        print(" [ACTION REQUIRED] Cluster packages not installed.")
        print("=" * 63)

        # Show first suggested commands
        print("\n  Quick start (run on cluster nodes):")
        print(
            "    dnf install -y pacemaker pcs sap-hana-ha  # or resource-agents-sap-hana-scaleout"
        )
        print("    systemctl enable --now pcsd")
        print("    ... (more steps required)")
        print("\n  For full guide: ./sap_cluster_checks.py -i")

        if getattr(check, "noninteractive", False):
            # F2 (external audit 2026-12-16): --cron must never reach an
            # interactive prompt. The CLI cron guard only protects the
            # interactive STARTUP path; this end-of-run prompt used to
            # block on stdin (hung systemd units, prompt garbage in
            # cron mail). The "installation needed" exit contract is 2.
            print("\n  Non-interactive mode: rerun without --cron for the installation guide.")
            return 2

        print("\nOptions:")
        print("  [Enter]  Rerun health check (monitor installation progress)")
        print("  [i]      Show installation guide")
        print("  [d]      Delete report files")
        print("  [q]      Quit")

        response = prompt_choice("\nYour choice: ", cancel_note="")
        if response is None:
            response = "q"
        else:
            response = response.lower()

        while True:
            if response == "":
                # Rerun health check: run_all_checks loops on RERUN (this
                # used to recurse; see RERUN above)
                print("\n" + "=" * 63)
                print(" Rerunning health check...")
                print("=" * 63)
                return RERUN
            if response == "i":
                print()
                check.print_dynamic_install_guide()
            elif response == "d":
                delete_config(check.config_dir / AccessDiscovery.CONFIG_FILE)
                print("  Restarting health check...\n")
                # Single restart helper: temp-file cleanup (execv
                # bypasses atexit, E4) and correct -m re-entry (E8)
                from .utils import restart_process_without_flags

                restart_process_without_flags()
            elif response == "q":
                break
            else:
                print("Invalid option.")

            # Show options again
            print("\n" + "-" * 63)
            print("Options:")
            print("  [Enter]  Rerun health check")
            print("  [i]      Show installation guide")
            print("  [d]      Delete report files")
            print("  [q]      Quit")

            response = prompt_choice("\nYour choice: ", cancel_note="")
            if response is None:
                break
            response = response.lower()

        return 2


def finish_run(check, results: dict, failed_steps: list, skip_steps: list):
    """End of run_all_checks: console summary, maintenance/healthy
    banners, per-step listing, the installation prompt, and the exit
    code (0 healthy, 1 failed checks, 2 installation needed or
    incomplete) - or RERUN, when the prompt asks for a rerun and
    run_all_checks loops (no recursion). Moved verbatim from
    run_all_checks."""
    # Final summary
    _print_run_banner(check)

    # Show health check results summary - the SAME count definition as
    # the summary section and the report (M7, review round 2)
    if check.check_results:
        all_results = check.check_results
        # All FAILED results for the maintenance-mode branch below,
        # from the shared summary definition (no second ad-hoc filter)
        m_counts = summarize_check_results(all_results)
        failed_checks = m_counts["critical_failures"] + m_counts["warnings"]
        print("\nHealth Check Results:")
        print(f"  {results_count_line(check.check_results)}")

        # Show data source information
        if check.rules_engine:
            data_source_info = check.rules_engine.get_data_source_info()
            data_source = data_source_info.get("description", "")
            if data_source:
                print(f"\n  Data Source: {data_source}")

        # Show cluster configuration in verbose mode
        if check.verbose_pdf:
            config_file = check.config_dir / "cluster_access_config.yaml"
            if config_file.exists():
                # Get cluster name from access config
                cluster_to_show = None
                if check.access_config and hasattr(check.access_config, "clusters"):
                    clusters = check.access_config.clusters
                    if clusters:
                        cluster_to_show = list(clusters.keys())[0]
                print("\n" + "-" * 63)
                print(" Cluster Configuration (verbose mode)")
                print("-" * 63)
                show_config(config_file, cluster_to_show, config_only=True)

        # Check for installation issues
        # M1.4: ONE definition (helpers above) - this hand copy and
        # three siblings had drifted, and the "command '" sniff was dead
        packages_missing = False
        commands_missing = []
        for r in all_results:
            if reports_missing_packages(r):
                packages_missing = True
            for cmd in missing_essential_commands(r):
                if cmd not in commands_missing:
                    commands_missing.append(cmd)

        if packages_missing or commands_missing:
            print()
            print("=" * 63)
            print(" INSTALLATION REQUIRED")
            print("=" * 63)
            if packages_missing:
                print("  Cluster packages (pacemaker, corosync) are NOT installed!")
            if commands_missing:
                print(f"  Missing commands: {', '.join(commands_missing)}")
            print()
            print("  To see installation steps, run:")
            print("    ./sap_cluster_checks.py -i")
            print("    ./sap_cluster_checks.py --suggest install")
            print("=" * 63)

        elif failed_checks:
            # Cluster-wide maintenance mode (finding 7): the check result
            # exists now that CHK_MAINTENANCE_MODE is dispatched - show a
            # dedicated box instead of the plain failure listing. This
            # branch is the ONLY reachable place for it: the FAILED
            # maintenance result itself routes here, never to the
            # all-passed else below.
            cluster_maintenance = any(
                r.check_id == "CHK_MAINTENANCE_MODE"
                and r.status == CheckStatus.FAILED
                and r.node
                and "(cluster)" in str(r.node)
                for r in check.check_results
            )
            if cluster_maintenance:
                print()
                print("=" * 63)
                print("  ╔═══════════════════════════════════════════════════════╗")
                print("  ║                                                       ║")
                print("  ║      ⚠  CLUSTER IN MAINTENANCE MODE  ⚠               ║")
                print("  ║                                                       ║")
                print("  ║     Cluster-wide maintenance mode is ACTIVE.          ║")
                print("  ║     Automatic recovery is disabled; results may       ║")
                print("  ║     not reflect the operational state.                ║")
                print("  ║                                                       ║")
                print("  ║     To disable:                                       ║")
                print("  ║     pcs property set maintenance-mode=false           ║")
                print("  ║                                                       ║")
                print("  ╚═══════════════════════════════════════════════════════╝")
                print("=" * 63)
            else:
                # Check if the only failure is cluster-wide maintenance mode
                # (reported by CHK_SETUP_VALIDATION)
                maintenance_failures = [
                    r
                    for r in failed_checks
                    if r.check_id == "CHK_SETUP_VALIDATION"
                    and "maintenance mode" in (r.message or "").lower()
                ]
                if maintenance_failures and len(failed_checks) == len(maintenance_failures):
                    print()
                    print("=" * 63)
                    print("  ╔═══════════════════════════════════════════════════════╗")
                    print("  ║                                                       ║")
                    print("  ║      ⚠  CLUSTER IS IN MAINTENANCE MODE  ⚠             ║")
                    print("  ║                                                       ║")
                    print("  ║     Pacemaker is NOT managing any resources.          ║")
                    print("  ║     Health check results may be inaccurate.           ║")
                    print("  ║                                                       ║")
                    print("  ║     To disable:                                       ║")
                    print("  ║     pcs property set maintenance-mode=false           ║")
                    print("  ║                                                       ║")
                    print("  ╚═══════════════════════════════════════════════════════╝")
                    print("=" * 63)

        elif m_counts["errors"]:
            # F1 (external audit 2026-12-16): an ERROR-only run must not
            # reach the healthy banner - SSH access revoked mid-run made
            # every rule ERROR while the summary printed "PASSED: 0
            # FAILED: 0 ... ERROR: N", the banner said HEALTHY and the
            # exit code was 0. "Saw nothing" is not "healthy"; the
            # exit-code logic below treats errors as failures (exit 1,
            # user decision 2026-12-16: no dedicated exit code).
            print()
            print("=" * 63)
            print("  CHECK RESULTS COULD NOT BE COLLECTED")
            print("=" * 63)
            print(f"  {m_counts['errors']} result(s) returned ERROR (collection or")
            print("  transport failure). The cluster state was NOT verified -")
            print("  check access to the nodes, then rerun.")
            print("=" * 63)

        else:
            # All checks passed - show healthy banner
            resources_not_managed = check._hana_resource_state in (
                "stopped",
                "disabled",
                "unmanaged",
                "maintenance",
            )
            print()
            print("=" * 63)
            if resources_not_managed:
                state_descriptions = {
                    "maintenance": "is in maintenance mode",
                    "unmanaged": "is in unmanaged state",
                    "disabled": "is disabled (target-role=Stopped)",
                    "stopped": "is stopped",
                }
                state_msg = state_descriptions.get(
                    check._hana_resource_state,
                    f"is {check._hana_resource_state}",
                )
                print("  ╔═══════════════════════════════════════════════════════╗")
                print("  ║                                                       ║")
                print("  ║        ⚠  RESOURCE NOT MANAGED  ⚠                     ║")
                print("  ║                                                       ║")
                print("  ║     All runnable checks passed, but HANA resource     ║")
                print(f"  ║     {state_msg:<48}  ║")
                print("  ║     and NOT managed by Pacemaker.                     ║")
                print("  ║     Some checks were skipped.                         ║")
                print("  ║                                                       ║")
                print("  ╚═══════════════════════════════════════════════════════╝")
            else:
                print("  ╔═══════════════════════════════════════════════════════╗")
                print("  ║                                                       ║")
                print("  ║            ✓  CLUSTER IS HEALTHY  ✓                   ║")
                print("  ║                                                       ║")
                print("  ║     All health checks passed successfully.            ║")
                print("  ║     Your SAP HANA cluster is properly configured.     ║")
                print("  ║                                                       ║")
                print("  ╚═══════════════════════════════════════════════════════╝")
            print("=" * 63)

            # Cluster is healthy - exit early without showing extra
            # output. No second PDF render here: the report step
            # already rendered from the saved YAML (a healthy-exit
            # re-render was a duplicate assembly hidden by same-minute
            # filename collisions); auto-open uses last_pdf_file.
            return 0

    _print_steps_listing(check, results, failed_steps)

    # Check actual health check results - the SHARED count definition
    # (review B11): warning findings (FAILED + WARNING/INFO severity)
    # are warnings, not failures. The exit code agrees with the printed
    # summary; it used to count every FAILED status, so a warnings-only
    # run printed "FAILED: 0" and still exited 1.
    counts = summarize_check_results(check.check_results) if check.check_results else None
    # F1 (external audit 2026-12-16): ERROR results are failures for the
    # exit code - a run that collected nothing must not exit 0 (the cron
    # contract). User decision 2026-12-16: exit 1, no dedicated code.
    has_failures = bool(counts and (counts["failed"] > 0 or counts["errors"] > 0))
    has_warning_findings = bool(counts and counts["warning_count"] > 0)
    needs_install = False
    if check.check_results:
        # Only essential package/command issues trigger needs_install
        # (M1.4: the shared definition)
        needs_install = needs_install_trigger(check.check_results)

    if failed_steps:
        # Show hint about --suggest
        first_failed = failed_steps[0]
        print(f"\n  Get help: ./sap_cluster_checks.py --suggest {first_failed}")
        print("  Or auto:  ./sap_cluster_checks.py --suggest")

    # Show next steps
    check._print_next_steps(results, skip_steps)

    if needs_install:
        return _install_prompt_loop(check)

    # Check installation progress
    install_complete = True
    steps_done = 0
    steps_total = len(INSTALL_STEP_KEYS)
    missing_steps = []
    unknown_steps = 0
    install_status = {}
    if not needs_install:
        install_complete, steps_done, missing_steps, unknown_steps, install_status = (
            final_install_status(check)
        )

    # Determine overall status
    if failed_steps or has_failures or has_warning_findings:
        if not install_complete:
            print(
                f"\n[WARNING] Installation incomplete ({steps_done}/{steps_total} steps) and health checks FAILED."
            )
            if missing_steps:
                print(f"          Missing: {', '.join(missing_steps)}")
            if unknown_steps:
                print(f"          ({unknown_steps} step(s) could not be determined)")
            print("          Run ./sap_cluster_checks.py -i to see remaining steps.")
        elif has_failures or failed_steps:
            if counts and counts["failed"] == 0 and counts["errors"] > 0 and not failed_steps:
                # F1 (external audit 2026-12-16): ERROR-only run - the
                # message must say what happened, not "checks FAILED"
                # (the summary line right above printed FAILED: 0).
                print(
                    f"\n[ERROR] {counts['errors']} check result(s) could not be "
                    "collected - cluster state NOT verified."
                )
            else:
                print("\n[WARNING] Some health checks FAILED. Review report for details.")
        else:
            # B11: exit policy is "any finding -> 1" (pinned: maintenance
            # mode must fail scripting), but the message must not claim
            # FAILED when the summary just printed "FAILED: 0"
            print(
                f"\n[WARNING] No failed checks, but {counts['warning_count']} warning "
                "finding(s) - review the report."
            )
        return 1
    if not install_complete:
        print(
            f"\n[INCOMPLETE] Installation in progress: {steps_done}/{steps_total} steps complete."
        )
        if missing_steps:
            print(f"             Missing: {', '.join(missing_steps)}")
        if unknown_steps:
            print(f"             ({unknown_steps} step(s) could not be determined)")
        print("             Run ./sap_cluster_checks.py -i to see remaining steps.")
        return 2
    print("\n[OK] All health checks passed! Cluster is fully configured.")
    return 0
