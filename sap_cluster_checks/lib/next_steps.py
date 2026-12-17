"""Next-steps advice printed after a health check run: which steps
failed, what to fix, and where to find the detailed guides."""

import logging

from ..rules.engine import CheckStatus, Severity
from .installation import get_redhat_doc_urls
from .run_summary import missing_essential_commands, reports_missing_packages

logger = logging.getLogger(__name__)


def classify_run_state(check, all_results: list) -> dict:
    """Classify what the run's results mean for the next-step advice.

    Pure classification (the installation-status probe is the only
    I/O): counts critical/warning/skipped findings, applies the shared
    missing-package/command definitions (M1.4) and determines the
    cluster state from the probe when many errors suggest it. Verbatim
    logic from print_next_steps (M2, five-pillar review) - the print
    ladder consumes the state instead of interleaving.
    """
    # F-6 (re-review 2026-12-17): warnings via THE shared rule
    # (is_warning_finding_severity, C28) - this private copy counted
    # WARNING only and dropped INFO findings, so the terminal showed
    # fewer warnings than the PDF for the same run
    from .cluster_report import is_warning_finding_severity

    state = {
        "critical": [
            r
            for r in all_results
            if hasattr(r, "status")
            and r.status == CheckStatus.FAILED
            and hasattr(r, "severity")
            and r.severity == Severity.CRITICAL
        ],
        "warnings": [
            r
            for r in all_results
            if hasattr(r, "status")
            and r.status == CheckStatus.FAILED
            and hasattr(r, "severity")
            and is_warning_finding_severity(r.severity)
        ],
        "skipped": [
            r for r in all_results if hasattr(r, "status") and r.status == CheckStatus.SKIPPED
        ],
        "packages_missing": False,
        "essential_cmd_missing": False,
        "cluster_not_created": False,
        "cluster_not_running": False,
        "cluster_state_undetermined": False,
        "install_status": None,
    }

    # Check for essential package/command not found issues
    # (M1.4: the shared definition in run_summary - this was one of
    # four drifted copies, and its "command '" sniff was dead)
    state["packages_missing"] = any(reports_missing_packages(r) for r in all_results)
    state["essential_cmd_missing"] = any(missing_essential_commands(r) for r in all_results)

    # Check for "cluster not running" scenario - many errors, packages installed
    errors = [r for r in all_results if hasattr(r, "status") and r.status == CheckStatus.ERROR]
    if len(errors) >= 3 and not state["packages_missing"] and not state["essential_cmd_missing"]:
        # Many errors with packages installed - check if cluster exists
        try:
            state["install_status"] = check.check_install_status()
            install_status = state["install_status"]
            if not install_status.get("corosync_conf_exists") and not install_status.get(
                "cib_exists"
            ):
                # Neither corosync.conf nor cib.xml exist - cluster not created
                state["cluster_not_created"] = True
            elif not install_status.get("pacemaker_running"):
                # Cluster config exists (corosync.conf or cib.xml) but not running
                state["cluster_not_running"] = True
        except Exception as e:  # noqa: BLE001 - the boundary is logged
            # E7 (review round 2): a crashed probe does not KNOW the
            # cluster is down - the old fallback claimed
            # 'cluster not running' from an exception
            logger.warning("Next steps: install status probe failed: %s", e)
            state["cluster_state_undetermined"] = True

    return state


def print_next_steps(check, results: dict, skip_steps: list = None):
    """Print suggested next steps based on results."""
    print()
    print("=" * 63)
    print(" NEXT STEPS")
    print("=" * 63)

    skipped = set(skip_steps or [])

    # Check what was done and suggest next actions. An absent 'access'
    # entry is a FAILURE only when access discovery was not skipped:
    # '--skip access' runs on a saved config on purpose and must not be
    # reported as 'Access discovery failed' (review round 2, C35).
    if "access" not in skipped and not results.get("access"):
        print("""
  Access discovery failed. Try:
    ./sap_cluster_checks.py --debug hana01    # Debug with specific node
    ./sap_cluster_checks.py -s /path/to/sos   # Use SOSreports instead
""")
        return

    # Get results from rules engine if available
    all_results = check.check_results

    all_results = check.check_results

    state = classify_run_state(check, all_results) if all_results else {}
    critical = state.get("critical", [])
    warnings = state.get("warnings", [])
    skipped = state.get("skipped", [])
    packages_missing = state.get("packages_missing", False)
    essential_cmd_missing = state.get("essential_cmd_missing", False)
    cluster_not_created = state.get("cluster_not_created", False)
    cluster_not_running = state.get("cluster_not_running", False)
    cluster_state_undetermined = state.get("cluster_state_undetermined", False)

    if all_results:
        if packages_missing or essential_cmd_missing:
            print("""
  INSTALLATION REQUIRED: Cluster packages not installed!
    Run: ./sap_cluster_checks.py --suggest install

    This will show step-by-step installation instructions for:
    - Pacemaker, Corosync, pcs
    - SAP HANA resource agents
    - Cluster setup and configuration
""")
        elif cluster_not_created:
            # Build list of missing steps only
            missing_steps = []
            if state["install_status"]:
                if not state["install_status"].get("hacluster_password"):
                    missing_steps.append("passwd hacluster")
                if not state["install_status"].get("pcsd_running"):
                    missing_steps.append("systemctl enable --now pcsd")
                if not state["install_status"].get("nodes_authenticated"):
                    missing_steps.append("pcs host auth <node1> <node2>")
            # These are always needed if cluster not created
            missing_steps.append("pcs cluster setup <name> <node1> <node2>")
            missing_steps.append("pcs cluster start --all")

            print("""
  ╔═══════════════════════════════════════════════════════════════╗
  ║  [!] CLUSTER NOT YET CREATED                                  ║
  ╠═══════════════════════════════════════════════════════════════╣
  ║                                                               ║
  ║  /etc/corosync/corosync.conf does not exist                  ║
  ║                                                               ║
  ║  ACTION REQUIRED:                                             ║
  ║  ─────────────────                                            ║""")
            for i, step in enumerate(missing_steps, 1):
                print(f"  ║  {i}. {step:<55} ║")
            print("""  ║                                                               ║
  ║  Run ./sap_cluster_checks.py -i for detailed guide          ║
  ╚═══════════════════════════════════════════════════════════════╝
""")
        elif cluster_state_undetermined:
            # E7 (review round 2): the probe crashed - the cluster state
            # is UNDETERMINABLE, so assert nothing and name the check
            print("""
  [!] CLUSTER STATE COULD NOT BE DETERMINED

  The installation status probe failed, so this report cannot tell
  whether the cluster is configured or running. Check manually:

    pcs cluster status
    systemctl status corosync pacemaker

  Many ERROR results above may simply mean the cluster is down - but
  that has not been verified.
""")
        elif cluster_not_running:
            print("""
  ╔═══════════════════════════════════════════════════════════════╗
  ║  [!] CLUSTER NOT RUNNING                                      ║
  ╠═══════════════════════════════════════════════════════════════╣
  ║                                                               ║
  ║  Cluster exists but is not started                            ║
  ║                                                               ║
  ║  ACTION REQUIRED:                                             ║
  ║  ─────────────────                                            ║
  ║  Start the cluster:   pcs cluster start --all                 ║
  ║                                                               ║
  ╚═══════════════════════════════════════════════════════════════╝
""")
        elif critical:
            # Build context-aware hints based on actual failures
            hints = ["Check the report file for details"]
            critical_ids = {r.check_id for r in critical if hasattr(r, "check_id")}
            if any("STONITH" in cid or "FENCING" in cid for cid in critical_ids):
                hints.append("Address STONITH/fencing issues")
            if any("QUORUM" in cid for cid in critical_ids):
                hints.append("Verify quorum configuration")
            if any("HADR" in cid or "HOOK" in cid for cid in critical_ids):
                hints.append("Fix HA/DR provider hook configuration in global.ini")
            if any("RESOURCE" in cid for cid in critical_ids):
                hints.append("Check Pacemaker resource configuration")
            if any("COROSYNC" in cid for cid in critical_ids):
                hints.append("Review Corosync configuration")
            hint_lines = "\n".join(f"    - {h}" for h in hints)
            print(f"""
  CRITICAL issues found ({len(critical)}). Review:
{hint_lines}
""")

        if warnings and not packages_missing:
            print(f"  Warnings found ({len(warnings)}). Review report for details.")

        if skipped and not essential_cmd_missing:
            print(f"  Skipped checks ({len(skipped)}). Some commands may not be available.")

    print("""
  Common next steps:
    ./sap_cluster_checks.py --suggest install   # Installation guide
    ./sap_cluster_checks.py --show-config       # View all clusters config
    ./sap_cluster_checks.py -S mycluster        # View specific cluster config
    ./sap_cluster_checks.py -f hana01           # Force re-discovery
    ./sap_cluster_checks.py --list-rules        # List all health checks
    ./sap_cluster_checks.py --guide             # Show detailed usage guide
""")

    doc_urls = get_redhat_doc_urls(check._get_rhel_major())
    print("  Documentation:")
    print("    SAP HANA Admin:  https://help.sap.com/docs/SAP_HANA_PLATFORM")
    print(
        "    SAP HANA SR:     https://help.sap.com/docs/SAP_HANA_PLATFORM/6b94445c94ae495c83a19646e7c3fd56"
    )
    print(f"    Red Hat HA:      {doc_urls['ha_clusters']}")
    print(f"    Scale-Up HA:     {doc_urls['sap_scale_up']}")
    print(f"    Scale-Out HA:    {doc_urls['sap_scale_out']}")
    print(f"    Multitarget DR:  {doc_urls['sap_multitarget_dr']}")
    print("    Pacemaker:       https://clusterlabs.org/pacemaker/doc/")

    print("\n" + "-" * 63)
    print(" Quick: -h help | -i install | -G guide | --suggest | --list-steps")
    print("-" * 63 + "\n")
