"""Phase hooks and result post-processing for the pipeline steps.

Split out of lib/steps.py (review plan V2). Runs after a dispatch
phase or step: re-evaluates phase-1 results (config, pacemaker, SAP),
adjusts severities explained by standby nodes, detects phantom
stopped resources, and extracts the HANA resource state. Functions
take the ClusterHealthCheck instance (check); they never execute
commands themselves.
"""

import logging
import re

from ..rules.engine import (
    CheckResult,
    CheckStatus,
    Severity,
)

logger = logging.getLogger(__name__)


def get_resource_agent_label(check) -> str:
    """Return a human-readable label for the installed resource agent package."""
    ra_package = None
    for r in check.check_results:
        if r.check_id == "CHK_PACKAGE_CONSISTENCY" and r.details:
            parsed = r.details.get("parsed", {})
            if parsed.get("sap_hana_ha_version"):
                ra_package = parsed["sap_hana_ha_version"]
                break
            if parsed.get("resource_agents_sap_hana_scaleout"):
                ra_package = parsed["resource_agents_sap_hana_scaleout"]
                break
            if parsed.get("resource_agents_sap_hana"):
                ra_package = parsed["resource_agents_sap_hana"]
                break
    arch_suffix = {"angi": "sap-hana-ha (ANGI)", "legacy": "legacy"}.get(
        check._detected_arch_type, ""
    )
    if ra_package:
        return f"{ra_package} ({arch_suffix})" if arch_suffix else ra_package
    return {
        "angi": "sap-hana-ha (ANGI)",
        "legacy": "resource-agents-sap-hana (legacy)",
    }.get(check._detected_arch_type, check._detected_arch_type or "unknown")


def gate_skip_message(check, gate_name: str) -> str:
    """Return a human-readable skip message for a gate."""
    if gate_name == "hana_resource_running":
        return f"Skipped: HANA resource is {check._hana_resource_state} (not managed by Pacemaker)"
    if gate_name == "hana_installed":
        return "SAP HANA not installed"
    if gate_name == "not_legacy_scaleup":
        return "Skipped: not applicable for legacy scale-up (resource-agents-sap-hana)"
    return f"Skipped: gate '{gate_name}' is closed"


def post_phase_hook(check, step_name: str, phase: int, results: list, nodes: dict):
    """Execute post-phase hooks to extract state from results.

    These hooks extract runtime state needed by subsequent phases or steps.
    """
    if step_name == "config" and phase == 1:
        check.post_config_phase1(results)
    elif step_name == "pacemaker" and phase == 1:
        check.post_pacemaker_phase1(results)
    elif step_name == "sap" and phase == 1:
        check.post_sap_phase1(results, nodes)
    elif step_name == "sap" and phase == 2:
        check.post_sap_phase2(results)


def post_config_phase1(check, results: list):
    """After config phase 1: extract topology and SAP workloads."""
    # Extract topology from CHK_CLUSTER_TYPE result
    cluster_type_result = next((r for r in results if r.check_id == "CHK_CLUSTER_TYPE"), None)
    if cluster_type_result and cluster_type_result.details:
        topology = cluster_type_result.details.get("cluster_type")
        if topology in ("Scale-Up", "Scale-Out"):
            check._detected_topology = topology
            if check.rules_engine:
                check.rules_engine.set_detected_topology(topology)
            check._debug_print(f"Detected topology: {topology}")

    # Extract SAP workloads (sap_hana / sap_app) from the cluster's
    # resource configuration - the ASCS/ERS extension seam
    # (lib/sap_workloads.py). The resource summary is P3-cached, so this
    # adds no subprocess. No workloads detected = no SAP resources (or
    # detection not possible): rules with a workload_filter then simply
    # all run, exactly like before the seam existed.
    if getattr(check, "rules_engine", None) is not None:
        try:
            resource_config = check.rules_engine.get_cluster_resources_config()
            resource_text = resource_config.get("raw_output") or ""
            from .sap_workloads import detect_workloads

            workloads = detect_workloads(resource_text)
        except Exception as e:  # noqa: BLE001 - boundary is logged
            logger.debug("SAP workload detection from resource config failed: %s", e)
            workloads = set()
        check._detected_workloads = workloads
        if check.rules_engine is not None:
            check.rules_engine.set_detected_workloads(workloads)
        if workloads:
            check._debug_print(f"Detected SAP workloads: {', '.join(sorted(workloads))}")

    # Extract architecture type from CHK_PACKAGE_CONSISTENCY result
    pkg_result = next((r for r in results if r.check_id == "CHK_PACKAGE_CONSISTENCY"), None)
    if pkg_result and pkg_result.details:
        parsed = pkg_result.details.get("parsed", {})
        packages = []
        for key in (
            "sap_hana_ha_version",
            "resource_agents_sap_hana",
            "resource_agents_sap_hana_scaleout",
        ):
            val = parsed.get(key)
            if val:
                packages.append(val)
        from .hadr_provider.config_matrix import detect_arch_type

        arch = detect_arch_type(packages)
        if arch is not None:
            check._detected_arch_type = arch.value  # 'legacy' or 'angi'
            check._debug_print(f"Detected architecture: {check._detected_arch_type}")

    # Retroactive topology filtering: downgrade results for checks that
    # don't match the detected topology (they ran in the same phase because
    # topology wasn't known yet)
    if check._detected_topology:
        phases = check.dispatch.get_phases("config")  # Unfiltered
        if phases:
            for chk_entry in phases[0].checks:
                if (
                    chk_entry.topology != "all"
                    and check._detected_topology not in chk_entry.topology
                ):
                    # Find and downgrade results for this check
                    for result in check.check_results:
                        if result.check_id == chk_entry.check_id:
                            result.status = CheckStatus.SKIPPED
                            result.severity = Severity.INFO
                            result.message = (
                                f"Not applicable for {check._detected_topology} topology"
                            )
                            check._debug_print(
                                f"Retroactive skip: {chk_entry.check_id} "
                                f"(topology {chk_entry.topology} vs {check._detected_topology})"
                            )

    # Extract standby node names from CHK_NODE_STATUS
    node_status_result = next((r for r in results if r.check_id == "CHK_NODE_STATUS"), None)
    if node_status_result and node_status_result.details:
        parsed = node_status_result.details.get("parsed", {})
        # Primary: structured standby_node_list from live_cmd
        standby_list = parsed.get("standby_node_list")
        if standby_list:
            check._standby_nodes = [n.strip() for n in standby_list.split(",") if n.strip()]
        elif parsed.get("standby_nodes"):
            # SOSreport fallback: parse bracket format "Standby: [ node1 node2 ]"
            match = re.search(r"Standby:\s*\[\s*(.*?)\s*\]", parsed["standby_nodes"])
            if match:
                check._standby_nodes = match.group(1).split()
            else:
                # Node-centric format: "Node dc2hana2: standby"
                match = re.search(
                    r"Node\s+(\S+):\s*standby",
                    parsed["standby_nodes"],
                    re.IGNORECASE,
                )
                if match:
                    check._standby_nodes = [match.group(1)]
        if check._standby_nodes:
            check._debug_print(f"Standby nodes detected: {', '.join(check._standby_nodes)}")
            if check.rules_engine:
                check.rules_engine.set_standby_nodes(set(check._standby_nodes))


def post_pacemaker_phase1(check, results: list):
    """After pacemaker phase 1: extract HANA resource state and majority maker."""
    check._hana_resource_state = check.extract_hana_resource_state(results)
    check._debug_print(f"HANA resource state: {check._hana_resource_state}")
    if check.rules_engine:
        check.rules_engine.set_hana_resource_state(check._hana_resource_state)

    # Extract majority maker from check results. CHK_MAJORITY_MAKER is
    # the primary source; CHK_CLUSTER_TYPE also reliably detects it on
    # both RHEL 9 and RHEL 10 (its pcs constraint script may miss
    # RHEL 10 pattern-based constraints, but CHK_CLUSTER_TYPE detects
    # through clone-max, name patterns, and hdbnsutil). The CIB parser
    # in _build_cluster_report_data() serves as an additional source.
    for r in results:
        if r.check_id in ("CHK_MAJORITY_MAKER", "CHK_CLUSTER_TYPE") and r.details:
            parsed = r.details.get("parsed", {})
            # Live runs carry the explicit marker; SOSreport analysis
            # falls back to the first SAPHana avoid constraint
            mm_node = parsed.get("majority_maker_node") or parsed.get(
                "majority_maker_constraint_node"
            )
            if mm_node and mm_node not in check.majority_makers:
                check.majority_makers.append(mm_node)
                check._debug_print(f"Majority maker detected ({r.check_id}): {mm_node}")
            if r.check_id == "CHK_MAJORITY_MAKER":
                break  # primary source found, stop looking


def post_sap_phase1(check, results: list, nodes: dict):
    """After SAP phase 1: determine HANA install status, handle majority maker nodes."""
    install_results = [r for r in results if r.check_id == "CHK_HANA_INSTALLED"]
    check._install_results = install_results

    # Distinguish actual HANA nodes from non-HANA nodes (app servers, majority makers)
    # Check parsed 'hana_installed' value: only "HANA_INSTALLED" means HANA is present
    # "NOT_HANA_NODE" passes the check but is NOT a HANA node
    # For SOSreport alternates (saphana/ dir): hdb_process match also confirms HANA
    nodes_with_hana = []
    nodes_without_hana = []
    for r in install_results:
        parsed = r.details.get("parsed", {}) if r.details else {}
        if parsed.get("hana_installed") == "HANA_INSTALLED":
            nodes_with_hana.append(r.node)
        elif parsed.get("hdb_process"):
            # SOSreport alternate: HANA detected from saphana process data
            nodes_with_hana.append(r.node)
            # Promote SID/instance from alternate fields if primary not set
            if not parsed.get("sid") and parsed.get("profile_sid"):
                parsed["sid"] = parsed["profile_sid"]
            if not parsed.get("instance") and parsed.get("profile_instance"):
                parsed["instance"] = parsed["profile_instance"]
            if not parsed.get("sidadm") and parsed.get("profile_sidadm"):
                parsed["sidadm"] = parsed["profile_sidadm"]
            # Mark as HANA_INSTALLED for downstream consistency
            parsed["hana_installed"] = "HANA_INSTALLED"
            if r.details:
                r.details["parsed"] = parsed
            # Fix check status (was ERROR because primary sos_path failed)
            if r.status == CheckStatus.ERROR:
                r.status = CheckStatus.PASSED
                r.message = f"HANA detected from SOSreport (SID: {parsed.get('sid', '?')}, Instance: {parsed.get('instance', '?')})"
        else:
            nodes_without_hana.append(r.node)

        # SOSreport: infer hana_running from detected HANA processes
        # (live_cmd sets HANA_RUNNING explicitly, but SOSreport data doesn't)
        if parsed.get("hana_running") is None and r.details:
            if parsed.get("hana_process") or parsed.get("hdb_process"):
                parsed["hana_running"] = "yes"
                r.details["parsed"] = parsed

    check._debug_print(
        f"HANA install check (raw): nodes_with={nodes_with_hana}, nodes_without={nodes_without_hana}"
    )

    # Nodes excluded from HANA: majority makers (Scale-Out only, from post_pacemaker_phase1)
    # and any additional CIB constraint-based exclusions
    is_scale_out = check._detected_topology == "Scale-Out"
    hana_excluded_nodes = set(check.majority_makers)
    if check.rules_engine:
        resource_config = check.rules_engine.get_cluster_resources_config()
        if resource_config.get("available"):
            excluded = resource_config.get("hana_excluded_node")
            if excluded:
                hana_excluded_nodes.add(excluded)

    # Move false-positive HANA detections for excluded nodes
    # (Scale-Out majority makers mount /usr/sap via NFS, triggering false HANA_INSTALLED)
    if hana_excluded_nodes:
        false_positives = [n for n in nodes_with_hana if n in hana_excluded_nodes]
        for node_name in false_positives:
            nodes_with_hana.remove(node_name)
            nodes_without_hana.append(node_name)
            check._debug_print(
                f"Overriding HANA detection for {node_name} (excluded by constraints)"
            )

    check._hana_installed = len(nodes_with_hana) > 0

    check._debug_print(
        f"HANA install check: nodes_with={nodes_with_hana}, nodes_without={nodes_without_hana}"
    )
    check._debug_print(f"HANA installed: {check._hana_installed}")

    # Update CHK_HANA_INSTALLED results for excluded nodes
    excluded_nodes_updated = []
    for node_name in nodes_without_hana:
        if node_name in hana_excluded_nodes:
            for result in check.check_results:
                if result.check_id == "CHK_HANA_INSTALLED" and result.node == node_name:
                    result.status = CheckStatus.SKIPPED
                    if is_scale_out and node_name in check.majority_makers:
                        result.message = (
                            "Node excluded from HANA resources by constraints (majority maker)"
                        )
                    else:
                        result.message = "Node excluded from HANA resources by constraints"
                    break
            excluded_nodes_updated.append(node_name)

    other_without_hana = [n for n in nodes_without_hana if n not in hana_excluded_nodes]

    if excluded_nodes_updated:
        print(
            f"  [OK] Nodes excluded from HANA by constraints: {', '.join(excluded_nodes_updated)}"
        )
    if other_without_hana:
        print(f"  [INFO] Nodes without HANA: {', '.join(other_without_hana)}")

    # Filter nodes to only those with HANA installed (for subsequent phases)
    if nodes_with_hana:
        check._hana_nodes = {k: v for k, v in nodes.items() if k in nodes_with_hana}
    else:
        check._hana_nodes = nodes

    # Tell the engine which nodes don't have HANA (fallback for hana_nodes_only)
    if nodes_without_hana and check.rules_engine:
        check.rules_engine.set_non_hana_nodes(set(nodes_without_hana))

    # Gather HANA database status and replication info
    if check._hana_installed:
        check._gather_hana_db_status(install_results, check._hana_nodes)


def post_sap_phase2(check, results: list):
    """After SAP phase 2: extract HANA version, warn about missing saphana data."""
    if not check._hana_db_status:
        return

    for r in results:
        if r.check_id == "CHK_HANA_VERSION" and r.status == CheckStatus.PASSED and r.details:
            parsed = r.details.get("parsed", {})
            version = parsed.get("hana_version")
            if version:
                sp = parsed.get("hana_sp", "")
                check._hana_db_status["hana_version"] = version
                if sp:
                    check._hana_db_status["hana_sp"] = sp
                version_display = version
                if sp:
                    version_display += f" (SPS{sp})"
                print(f"  [INFO] HANA version: {version_display}")
                break

    # Warn about nodes missing saphana sos plugin data
    hana_info_checks = {
        "CHK_HANA_VERSION",
        "CHK_HANA_PROCESS_STATUS",
        "CHK_HANA_SR_DETAIL",
        "CHK_HANA_LANDSCAPE",
    }
    nodes_missing = set()
    nodes_ok = set()
    for r in results:
        if r.check_id in hana_info_checks and r.node:
            if r.status == CheckStatus.ERROR:
                nodes_missing.add(r.node)
            elif r.status == CheckStatus.PASSED:
                nodes_ok.add(r.node)
    # Only warn for HANA nodes that failed all info checks (not just one)
    nodes_missing -= nodes_ok
    if nodes_missing:
        print(
            f"  [WARN] SAP HANA sos plugin data (sos_commands/saphana/) missing on: "
            f"{', '.join(sorted(nodes_missing))}"
        )
        print("         To include it: sos report -o saphana")

    # Cross-check: detect HANA still running on standby nodes
    check.detect_phantom_stopped_resources()


def adjust_severity_for_standby(check):
    """Downgrade CRITICAL to WARNING when standby nodes explain the failure.

    When a node is in standby, the missing unpromoted/secondary instance is
    an expected consequence - not an unexplained critical condition.  The
    check results stay FAILED (the HA degradation is real) but the severity
    is lowered to WARNING so it doesn't overshadow truly critical findings.
    """
    if not check._standby_nodes:
        return

    standby_info = ", ".join(check._standby_nodes)
    downgrade_checks = {"CHK_PROMOTED_ROLES", "CHK_SITE_ROLES"}
    # Keywords that indicate the failure is about a missing secondary/unpromoted
    standby_keywords = {"unpromoted", "failover", "secondary", "no primary"}

    for result in check.check_results:
        if result.check_id not in downgrade_checks:
            continue
        if result.status != CheckStatus.FAILED:
            continue
        if result.severity != Severity.CRITICAL:
            continue

        msg_lower = (result.message or "").lower()
        if any(kw in msg_lower for kw in standby_keywords):
            result.severity = Severity.WARNING
            result.message += f" (expected: node {standby_info} is in standby)"
            check._debug_print(
                f"Downgraded {result.check_id} from CRITICAL to WARNING "
                f"(standby nodes: {standby_info})"
            )


def detect_phantom_stopped_resources(check):
    """Detect HANA processes still running on standby nodes.

    When a node is put in standby, Pacemaker reports HANA as Stopped
    but SAPHanaController does not actually stop the HANA instance.
    This creates a phantom-stopped state where HANA runs unmanaged.
    """
    if not check._standby_nodes:
        return
    if check._hana_resource_state not in ("running", "partially_running"):
        return

    # Collect nodes where HANA processes are running
    hana_running_nodes = set()
    for r in check._install_results:
        if r.details:
            parsed = r.details.get("parsed", {})
            if parsed.get("hana_running") == "yes" and r.node:
                hana_running_nodes.add(r.node)

    # Intersect: standby nodes where HANA is still running
    phantom_nodes = [n for n in check._standby_nodes if n in hana_running_nodes]
    if not phantom_nodes:
        return

    node_list = ", ".join(phantom_nodes)
    message = (
        f"HANA resource reported as Stopped on {node_list} but HANA processes "
        f"are still running - node is in standby and SAPHanaController does not "
        f"stop HANA on standby"
    )
    print(f"  [WARN] {message}")

    # Inject synthetic WARNING result on CHK_RESOURCE_STATUS
    phantom_result = CheckResult(
        check_id="CHK_RESOURCE_STATUS",
        description="HANA running unmanaged on standby node",
        status=CheckStatus.FAILED,
        severity=Severity.WARNING,
        message=message,
        node=node_list,
    )
    check.check_results.append(phantom_result)


def extract_hana_resource_state(check, results: list) -> str:
    """Extract HANA resource state from CHK_RESOURCE_STATUS results.

    Checks parsed 'hana_resource_state' first (live_cmd emits this),
    then falls back to inferring from individual regex matches (SOSreport).
    """
    resource_status_result = next((r for r in results if r.check_id == "CHK_RESOURCE_STATUS"), None)
    if not resource_status_result or not resource_status_result.details:
        return "unknown"

    parsed = resource_status_result.details.get("parsed", {})

    # Primary: use the explicit state summary (from live_cmd)
    state = parsed.get("hana_resource_state")
    if state and state != "unknown":
        return state

    # Fallback: infer from individual regex matches (SOSreport data)
    # NOTE: These regexes match the ENTIRE crm_mon output (not just HANA
    # lines), so order matters.  If resource_started is present (Master/
    # Slave/Promoted), the HANA resource is running - even if non-HANA
    # resources happen to be disabled (e.g. S4H_ERS29_group (disabled)).
    has_resource = parsed.get("sap_hana_resource") is not None
    if not has_resource:
        return "absent"
    if parsed.get("resource_maintenance") is not None:
        return "maintenance"
    if parsed.get("resource_unmanaged") is not None:
        return "unmanaged"
    if parsed.get("resource_started") is not None:
        # Check if some HANA clone instances are also stopped
        if parsed.get("resource_stopped") is not None:
            # Exclude intentionally disabled resources
            if parsed.get("resource_disabled") is None:
                return "partially_running"
        return "running"
    if parsed.get("resource_disabled") is not None:
        return "disabled"
    if parsed.get("resource_stopped") is not None:
        return "stopped"
    return "unknown"
