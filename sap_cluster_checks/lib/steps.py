"""Health-check pipeline steps (Stage 5b of the consolidation).

The dispatch-driven step execution: access discovery, the config/
pacemaker/sap steps through the check-dispatch manifest, phase hooks,
standby handling, report generation, and the run_all_checks
orchestration. Module functions take the ClusterHealthCheck instance
(check); the class methods delegate here.

Pipeline API (imported by cli.py and the unit tests):

- run_all_checks, step_access_discovery, step_cluster_config_check,
  step_pacemaker_check, step_sap_check, step_generate_report - the
  top-level steps
- run_step, run_rules_parallel - step/phase execution
- load_rules_engine - engine construction
- post_config_phase1, post_pacemaker_phase1, post_sap_phase1,
  post_sap_phase2, post_phase_hook - phase hooks
- adjust_severity_for_standby, extract_hana_resource_state,
  detect_phantom_stopped_resources, get_resource_agent_label,
  gate_skip_message - result post-processing helpers

These names are public and stable; keep them underscore-free.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import logging
import os
import re

import yaml

from .. import executor
from ..access.config_display import delete_config, show_config
from ..access.discover_access import AccessDiscovery
from ..rules.engine import (
    CheckResult,
    CheckStatus,
    RulesEngine,
    Severity,
)
from .compat import asdict
from .utils import Spinner, write_protected

logger = logging.getLogger(__name__)

# Essential cluster commands - if these are missing, installation is needed
ESSENTIAL_COMMANDS = ["pacemaker", "corosync", "pcs", "crm_mon"]


def step_access_discovery(check, force: bool = False) -> bool:
    """
    Step 1: Discover and validate access to cluster nodes.
    Returns True if at least one node is accessible.
    """
    print("\n" + "=" * 63)
    print(" STEP 1: Access Discovery")
    print("=" * 63)

    check._debug_print("Starting access discovery...")
    check._debug_print(f"Config file: {check.config_dir / AccessDiscovery.CONFIG_FILE}")
    check._debug_print(f"Force rediscover: {force}")

    discovery = AccessDiscovery(
        config_dir=str(check.config_dir),
        sosreport_dir=check.sosreport_dir,
        hosts_file=check.hosts_file,
        force_rediscover=force,
        debug=check.debug,
        ansible_group=check.ansible_group,
        skip_ansible=check.skip_ansible,
        cluster_name=check.cluster_name,
        local_mode=check.local_mode,
        force_offline=check.force_offline,
    )
    discovery.MAX_WORKERS = check.workers

    check._debug_print(f"Hosts file: {check.hosts_file or 'auto-discover'}")
    check._debug_print(f"SOSreport dir: {check.sosreport_dir or 'not set'}")

    check.access_config = discovery.discover_all()

    check._debug_print(f"Discovery complete, found {len(check.access_config.nodes)} node(s)")

    # Check if we have any accessible nodes
    accessible_nodes = [
        node for node in check.access_config.nodes.values() if node.get("preferred_method")
    ]

    if not accessible_nodes:
        print("\n[ERROR] No accessible nodes found!")
        print("Please ensure at least one of the following:")
        print("  - SSH access to cluster nodes")
        print("  - Valid Ansible inventory with reachable hosts")
        print("  - SOSreport directory with extracted reports")
        return False

    # Show cluster and nodes summary
    node_names = list(check.access_config.nodes.keys())
    cluster_name = None
    for cname, cinfo in check.access_config.clusters.items():
        if any(n in node_names for n in cinfo.get("nodes", [])):
            cluster_name = cname
            break

    print("\n" + "-" * 63)
    if cluster_name:
        print(f"  Cluster:  {cluster_name}")
    print(f"  Nodes:    {', '.join(sorted(node_names))}")
    print("-" * 63)
    print(f"\n[OK] {len(accessible_nodes)} node(s) accessible for health checks")
    return True


def load_rules_engine(check):
    """Initialize and load the rules engine."""
    if check.rules_engine is None:
        check._debug_print(f"Loading rules engine from: {check.rules_path}")
        access_dict = asdict(check.access_config) if check.access_config else {}
        check.rules_engine = RulesEngine(
            rules_path=check.rules_path,
            access_config=access_dict,
            strict_mode=check.strict_mode,
        )
        check.rules_engine.load_rules()
        check._debug_print(f"Loaded {len(check.rules_engine.rules)} rules")
        if not check.strict_mode:
            optional_count = sum(1 for r in check.rules_engine.rules if r.optional)
            if optional_count > 0:
                check._debug_print(
                    f"Non-strict mode: {optional_count} optional checks will be warnings"
                )

        # Validate dispatch manifest against loaded rules
        valid_gates = check.gate_names() if hasattr(check, "gate_names") else None
        warnings = check.dispatch.validate_against_rules(
            check.rules_engine.rules, known_gates=valid_gates
        )
        for w in warnings:
            print(f"  [WARN] {w}")
    else:
        # Reused engine (interactive menu rerun): refresh the access
        # snapshot - a rerun's discovery may have found new sosreport
        # paths, so the cached CIB resource summary is invalidated too.
        # Run state is cleared separately by check.reset_run_state()
        # (review round 2, C14/P3).
        if check.access_config is not None:
            check.rules_engine.set_access_config(asdict(check.access_config))


def run_rules_parallel(check, rules: list, nodes: dict) -> list:
    """Run multiple rules in parallel using thread pool."""

    all_results = []
    max_parallel_rules = min(len(rules), check.MAX_PARALLEL_RULES)

    with ThreadPoolExecutor(max_workers=max_parallel_rules) as executor:
        futures = {}
        for rule in rules:
            future = executor.submit(check.rules_engine.run_check, rule, nodes)
            futures[future] = rule.check_id

        for future in as_completed(futures):
            check_id = futures[future]
            try:
                results = future.result()
                all_results.extend(results)
                check._debug_print(f"Completed: {check_id} ({len(results)} results)")
            except Exception as e:
                check._debug_print(f"Error in {check_id}: {e}")
                all_results.append(
                    CheckResult(
                        check_id=check_id,
                        description="Check failed with exception",
                        status=CheckStatus.ERROR,
                        severity=Severity.WARNING,
                        message=str(e),
                        node=None,
                    )
                )

    # Sync results to the engine so requires/context lookups work
    # (e.g., _get_hadr_sid, _get_rhel_major, requires gate)
    # NOTE: Within a single phase, checks run in parallel and cannot see
    # each other's results via check.results. This is intentional -- checks
    # in the same phase should not depend on each other.
    check.rules_engine.results.extend(all_results)

    return all_results


def run_step(check, step_name: str) -> bool:
    """Generic dispatch-driven step execution.

    Reads phases and checks from the dispatch manifest, evaluates gates,
    filters by topology, runs checks in parallel within each phase,
    and calls post-phase hooks for state extraction.
    """
    step = check.dispatch.get_step(step_name)
    if not step:
        logger.info("No dispatch entry for step '%s' - step skipped", step_name)
        return True

    step_number = step.step_number
    step_display = step.name

    print("\n" + "=" * 63)
    print(f" STEP {step_number}: {step_display}")
    print("=" * 63)

    check._debug_print(f"Starting {step_display}...")
    check.load_rules_engine()

    nodes = check.access_config.nodes if check.access_config else {}
    check._debug_print(f"Target nodes: {list(nodes.keys())}")

    # For the SAP step, use filtered hana_nodes if available
    effective_nodes = nodes
    if step_name == "sap" and check._hana_nodes:
        effective_nodes = check._hana_nodes

    # Get phases with topology filtering (if topology is known)
    phases = check.dispatch.get_phases(step_name, check._detected_topology)

    all_check_ids = check.dispatch.get_all_check_ids(step_name)
    all_step_results = []

    for phase in phases:
        # Re-evaluate effective nodes each phase (SAP phase 1 sets _hana_nodes
        # which must be picked up by phase 2+ to exclude non-HANA nodes)
        if step_name == "sap" and check._hana_nodes:
            effective_nodes = check._hana_nodes

        # Evaluate phase-level gate
        if phase.gate and not check._gate_registry.evaluate(phase.gate):
            check._debug_print(f"Phase {phase.phase} skipped: gate '{phase.gate}' is closed")
            # Add SKIPPED results for all checks in this phase
            for chk_entry in phase.checks:
                rule = next(
                    (r for r in check.rules_engine.rules if r.check_id == chk_entry.check_id),
                    None,
                )
                if rule:
                    skip_msg = check.gate_skip_message(phase.gate)
                    # hana_installed skip is INFO (not applicable), others are WARNING
                    skip_sev = Severity.INFO if phase.gate == "hana_installed" else Severity.WARNING
                    check.check_results.append(
                        CheckResult(
                            check_id=chk_entry.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=skip_sev,
                            message=skip_msg,
                            node="all",
                        )
                    )
            if phase.gate == "hana_installed":
                print("[SKIP] SAP HANA not installed - skipping HANA-specific checks")
            elif phase.gate == "hana_resource_running":
                print(
                    f"  [WARN] HANA resource is {check._hana_resource_state}"
                    " - skipping resource-dependent checks"
                )
            continue

        # Collect rules to run in this phase, evaluating per-check gates
        rules_to_run = []
        for chk_entry in phase.checks:
            # Check per-check gate
            if chk_entry.gate and not check._gate_registry.evaluate(chk_entry.gate):
                rule = next(
                    (r for r in check.rules_engine.rules if r.check_id == chk_entry.check_id),
                    None,
                )
                if rule:
                    skip_msg = check.gate_skip_message(chk_entry.gate)
                    check.check_results.append(
                        CheckResult(
                            check_id=chk_entry.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=Severity.WARNING,
                            message=skip_msg,
                            node="all",
                        )
                    )
                continue

            rule = next(
                (r for r in check.rules_engine.rules if r.check_id == chk_entry.check_id),
                None,
            )
            if rule:
                rules_to_run.append(rule)

        if not rules_to_run:
            check._debug_print(f"Phase {phase.phase}: no checks to run")
            continue

        check._debug_print(f"Phase {phase.phase} checks: {[r.check_id for r in rules_to_run]}")

        # Run checks through the thread-pool executor (M6, review
        # round 2: the old comment claimed a sequential fallback mode
        # that never existed in the code)
        spinner_msg = f"Running {len(rules_to_run)} {step_display.lower()} checks"
        if step_name == "sap" and phase.phase == 1:
            spinner_msg = "Checking if SAP HANA is installed"

        with Spinner(spinner_msg):
            results = check.run_rules_parallel(rules_to_run, effective_nodes)
        check.check_results.extend(results)
        all_step_results.extend(results)

        # Post-phase hook: extract state needed by subsequent phases/steps
        check.post_phase_hook(step_name, phase.phase, results, nodes)

    # Print completion
    total_run = len(all_step_results)
    if total_run > 0:
        print(f"  Completed {step_display.lower()} checks")

    # Determine success (no CRITICAL failures in this step)
    failed = [
        r
        for r in check.check_results
        if r.status == CheckStatus.FAILED and r.check_id in all_check_ids
    ]
    return len([f for f in failed if f.severity == Severity.CRITICAL]) == 0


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


def step_cluster_config_check(check) -> bool:
    """Step 2: Check cluster configuration."""
    return check.run_step("config")


def step_pacemaker_check(check) -> bool:
    """Step 3: Check Pacemaker/Corosync status."""
    return check.run_step("pacemaker")


def step_sap_check(check) -> bool:
    """Step 4: SAP-specific checks."""
    return check.run_step("sap")


def step_generate_report(check) -> bool:
    """
    Step 5: Generate final report.
    Summarizes all check results and optionally saves to file.
    """
    print("\n" + "=" * 63)
    print(" STEP 5: Health Check Report")
    print("=" * 63)

    check._debug_print("Generating report...")
    check._debug_print(f"Total results collected: {len(check.check_results)}")

    if not check.check_results:
        print("[INFO] No check results to report")
        return True

    # Summary statistics - single definition shared with the report
    # (review round 2, C28)
    counts = summarize_check_results(check.check_results)
    total = counts["total"]
    passed = counts["passed"]
    failed = counts["failed"]
    skipped = counts["skipped"]
    errors = counts["errors"]
    critical_failures = counts["critical_failures"]
    warnings = counts["warnings"]

    # Cluster info summary
    if check._detected_topology or check._detected_arch_type:
        topo = check._detected_topology or "unknown"
        print(f"\n  HANA Landscape:      {topo}")
        print(f"  Resource Agent:      {check.get_resource_agent_label()}")

    print(f"\n  Total Checks Run:    {total}")
    print(f"  Passed:              {passed}")
    print(f"  Failed:              {failed}")
    print(f"    - Critical:        {len(critical_failures)}")
    print(f"    - Warning:         {len(warnings)}")
    print(f"  Skipped:             {skipped}")
    print(f"  Errors:              {errors}")

    if skipped:
        skipped_results = [r for r in check.check_results if r.status == CheckStatus.SKIPPED]
        print("\n  SKIPPED CHECKS:")
        for r in skipped_results:
            reason = r.message or "no reason given"
            node_str = f" ({r.node})" if r.node and r.node != "all" else ""
            print(f"    [SKIP] {r.check_id}{node_str}: {reason}")

    if critical_failures:
        print("\n  CRITICAL FAILURES:")
        for r in critical_failures:
            node_str = f" ({r.node})" if r.node else ""
            print(f"    [CRIT] {r.check_id}{node_str}")
            print(f"           {r.message}")
            if check.verbosity >= 2 and r.details:
                parsed = r.details.get("parsed", {})
                for k, v in parsed.items():
                    print(f"           {k}: {v}")

    if warnings:
        print("\n  WARNINGS:")
        for r in warnings[:10]:
            node_str = f" ({r.node})" if r.node else ""
            print(f"    [WARN] {r.check_id}{node_str}: {r.message}")
            if check.verbosity >= 2 and r.details:
                parsed = r.details.get("parsed", {})
                for k, v in parsed.items():
                    print(f"           {k}: {v}")
        if len(warnings) > 10:
            print(f"    ... and {len(warnings) - 10} more warnings")

    if check.verbosity >= 1:
        passed_results = [r for r in check.check_results if r.status == CheckStatus.PASSED]
        if passed_results:
            print("\n  PASSED CHECKS:")
            for r in passed_results:
                node_str = f" ({r.node})" if r.node and r.node != "all" else ""
                print(f"    [OK]   {r.check_id}{node_str}: {r.message}")
                if check.verbosity >= 2 and r.details:
                    parsed = r.details.get("parsed", {})
                    for k, v in parsed.items():
                        print(f"           {k}: {v}")

    # Build unified report data using single source of truth
    # Use pre-computed summary to avoid recalculating
    summary = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "errors": errors,
        "critical_count": len(critical_failures),
        "warning_count": len(warnings),
    }

    # Use cluster_name override if explicitly set
    cluster_name_override = check.cluster_name if check.cluster_name else None
    # ONE timestamp for the whole run (review round 2, C32): the YAML
    # filename, the PDF filename and the data's timestamp field all
    # come from this single datetime.now() - the previous three
    # independent calls could straddle a minute boundary
    run_dt = datetime.now()
    report_data = check._build_cluster_report_data(
        cluster_name=cluster_name_override,
        summary=summary,
        analysis_timestamp=run_dt.isoformat(),
    )

    # Sanitize cluster name for filename
    cluster_name = report_data.cluster_name
    cluster_name_safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in cluster_name)

    # Save unified report to YAML with format: YYYYMMDD_HHMMSS_clustername.yaml
    timestamp = run_dt.strftime("%Y%m%d_%H%M%S")
    report_file = check.config_dir / f"{timestamp}_{cluster_name_safe}.yaml"

    # Serialize unified data to YAML (secrets redacted: sosreports can
    # carry fence credentials in collected stonith config output).
    # Deep-redact BEFORE serializing: redacting the serialized text
    # would also rewrite YAML keys (hacluster_password: x ->
    # hacluster_password=x) and corrupt the document.
    yaml_data = executor.redact_secrets_deep(report_data.to_dict())
    write_protected(report_file, yaml.dump(yaml_data, default_flow_style=False, sort_keys=False))

    print(f"\n  Report saved: {report_file}")

    # Remember the report file - the healthy-exit render and the
    # interactive menu render FROM this YAML (single source of truth)
    check.last_report_yaml = report_file

    # Generate PDF report if requested (fpdf2 availability checked at startup).
    # ONE way only: render from the YAML file just written - the
    # on-disk analysis and the PDF can never diverge, and offline
    # rendering uses the identical path.
    if check.generate_pdf:
        try:
            from ..report_generator import generate_report_from_yaml

            # PDF filename format: YYYYMMDD_health_check_report_clustername_HHMM.pdf
            # Same run timestamp as the data and the YAML filename (C32)
            pdf_timestamp = run_dt.strftime("%Y%m%d")
            pdf_time = run_dt.strftime("%H%M")
            pdf_file = (
                check.config_dir
                / f"{pdf_timestamp}_health_check_report_{cluster_name_safe}_{pdf_time}.pdf"
            )

            # Use spinner for PDF generation (can take a while in verbose mode)
            with Spinner("Generating PDF report"):
                generate_report_from_yaml(
                    str(report_file),
                    output_path=str(pdf_file),
                    verbose=check.verbose_pdf,
                )
            check.last_pdf_file = pdf_file  # tracked for auto-open
            print(f"  PDF report: {pdf_file}")
        except Exception as e:
            print(f"  [WARN] PDF generation failed: {e}")

    # Report generation always succeeds if we get here - the report was
    # written.  Health-check *content* (pass/fail) is conveyed via the
    # per-step summaries, not via this return value.
    return True


INSTALL_STEP_KEYS = [
    ("subscription", "subscription_registered"),
    ("repos", "repos_enabled"),
    ("packages", "packages_installed"),
    ("pcsd", "pcsd_running"),
    ("cluster", "cluster_configured"),
    ("stonith", "stonith_configured"),
    ("hana_resources", "hana_resources"),
]

# The install-step evaluation lives in lib/install_checks.py (owner of
# the status-dict schema) so the terminal AND the PDF renderer share
# ONE implementation (review round 2, M4). Re-exported here for the
# established import path (tests, step callers).
from .install_checks import evaluate_install_steps  # noqa: E402  # pylint: disable=wrong-import-position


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


def run_all_checks(check, force_rediscover: bool = False, skip_steps: list = None) -> int:
    """
    Run all health checks in sequence.
    Returns exit code (0 = success, non-zero = failure).
    """
    # Clear all state from any previous run (review round 2, C14):
    # results, detections, engine run state - see the method docstring
    check.reset_run_state()

    check.print_banner()
    print(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Config directory: {check.config_dir}")

    # Show what source is being used
    config_file = check.config_dir / AccessDiscovery.CONFIG_FILE
    if check.local_mode:
        print("Mode: LOCAL (running on cluster node)")
    elif check.sosreport_dir:
        print(f"Source: SOSreports from {check.sosreport_dir}")
    elif check.hosts_file:
        print(f"Source: Hosts file {check.hosts_file}")
    elif check.cluster_name:
        print(f"Source: Saved cluster '{check.cluster_name}'")
    elif config_file.exists() and os.environ.get("SAP_HA_CHECK_REUSE_CONFIG", "").strip() in (
        "1",
        "true",
        "yes",
    ):
        print("Source: Existing config (SAP_HA_CHECK_REUSE_CONFIG is set)")
    elif config_file.exists():
        print("Source: Fresh discovery (set SAP_HA_CHECK_REUSE_CONFIG=1 to reuse config)")
    else:
        print("Source: Ansible inventory (auto-discovery)")

    print("-" * 63)
    print("To use different nodes:  ./sap_cluster_checks.py <node1> <node2>")
    print("To reset local tool config: ./sap_cluster_checks.py -D")
    print("-" * 63)

    skip_steps = skip_steps or []
    results = {}

    # Step 1: Access Discovery (required)
    if "access" not in skip_steps:
        results["access"] = check.step_access_discovery(force=force_rediscover)
        if not results["access"]:
            print("\n[ABORT] Cannot proceed without accessible nodes.")
            return 1

    # Step 2: Cluster Config Check
    if "config" not in skip_steps:
        results["config"] = check.step_cluster_config_check()

    # Step 3: Pacemaker Check
    if "pacemaker" not in skip_steps:
        results["pacemaker"] = check.step_pacemaker_check()

    # Step 4: SAP Check
    if "sap" not in skip_steps:
        results["sap"] = check.step_sap_check()

    # Adjust severity for checks whose failures are explained by standby nodes
    check.adjust_severity_for_standby()

    # Step 5: Generate Report
    if "report" not in skip_steps:
        results["report"] = check.step_generate_report()

    failed_steps = [step for step, success in results.items() if not success]

    # Save step results for --suggest to use. This must happen BEFORE the
    # healthy early-exit below: a healthy run also completed, and --suggest
    # auto (plus cron/CI readers) expect a status record after every run -
    # previously the write lived in the issues-only tail, so a healthy run
    # left no status file and --suggest auto claimed "No previous run
    # found".
    status_file = check.config_dir / "last_run_status.yaml"
    status_data = {
        "timestamp": datetime.now().isoformat(),
        "steps": {step: "passed" if success else "failed" for step, success in results.items()},
        "failed_steps": failed_steps,
    }
    write_protected(
        status_file,
        yaml.dump(executor.redact_secrets_deep(status_data), default_flow_style=False),
    )

    # Final summary
    print("\n" + "=" * 63)
    print(" Health Check Complete")
    print("=" * 63)
    print(f"Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # Show cluster and nodes info
    if check.access_config:
        nodes = list(check.access_config.nodes.keys())
        # Find cluster name from config
        cluster_name = None
        for cname, cinfo in check.access_config.clusters.items():
            if set(cinfo.get("nodes", [])) == set(nodes) or any(
                n in nodes for n in cinfo.get("nodes", [])
            ):
                cluster_name = cname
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
        essential_commands = ESSENTIAL_COMMANDS
        packages_missing = False
        commands_missing = []
        for r in all_results:
            msg = getattr(r, "message", "") or ""
            if (
                "pacemaker package not found" in msg.lower()
                or "corosync package not found" in msg.lower()
            ):
                packages_missing = True
            if "command '" in msg.lower() and "not found" in msg.lower():
                # Extract command name
                match = re.search(r"command '(\w+)'", msg.lower())
                if match:
                    cmd = match.group(1)
                    # Only track essential commands as missing
                    if cmd in essential_commands and cmd not in commands_missing:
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
            passed = sum(1 for r in step_results if r.status == CheckStatus.PASSED)
            failed = sum(1 for r in step_results if r.status == CheckStatus.FAILED)
            skipped = sum(1 for r in step_results if r.status == CheckStatus.SKIPPED)
            errors = sum(1 for r in step_results if r.status == CheckStatus.ERROR)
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

    # Check actual health check results
    has_failures = False
    needs_install = False
    essential_commands = ESSENTIAL_COMMANDS
    if check.check_results:
        for r in check.check_results:
            status = str(getattr(r, "status", ""))
            msg = getattr(r, "message", "") or ""
            if status == "CheckStatus.FAILED":
                has_failures = True
            # Only trigger needs_install for essential package/command issues
            if (
                "pacemaker package not found" in msg.lower()
                or "corosync package not found" in msg.lower()
            ):
                needs_install = True
            elif "command '" in msg.lower() and "not found" in msg.lower():
                match = re.search(r"command '(\w+)'", msg.lower())
                if match and match.group(1) in essential_commands:
                    needs_install = True

    if failed_steps:
        # Show hint about --suggest
        first_failed = failed_steps[0]
        print(f"\n  Get help: ./sap_cluster_checks.py --suggest {first_failed}")
        print("  Or auto:  ./sap_cluster_checks.py --suggest")

    # Show next steps
    check._print_next_steps(results, skip_steps)

    # Final status and prompt
    if needs_install:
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

        print("\nOptions:")
        print("  [Enter]  Rerun health check (monitor installation progress)")
        print("  [i]      Show installation guide")
        print("  [d]      Delete report files")
        print("  [q]      Quit")

        try:
            response = input("\nYour choice: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            response = "q"
            print()

        while True:
            if response == "":
                # Rerun health check
                print("\n" + "=" * 63)
                print(" Rerunning health check...")
                print("=" * 63)
                return check.run_all_checks(force_rediscover=False, skip_steps=[])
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

            try:
                response = input("\nYour choice: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                break

        return 2

    # Check installation progress
    install_complete = True
    steps_done = 0
    steps_total = 7
    missing_steps = []
    unknown_steps = 0
    install_status = {}
    if not needs_install:
        install_complete, steps_done, missing_steps, unknown_steps, install_status = (
            final_install_status(check)
        )

    # Determine overall status
    if failed_steps or has_failures:
        if not install_complete:
            print(
                f"\n[WARNING] Installation incomplete ({steps_done}/{steps_total} steps) and health checks FAILED."
            )
            if missing_steps:
                print(f"          Missing: {', '.join(missing_steps)}")
            if unknown_steps:
                print(f"          ({unknown_steps} step(s) could not be determined)")
            print("          Run ./sap_cluster_checks.py -i to see remaining steps.")
        else:
            print("\n[WARNING] Some health checks FAILED. Review report for details.")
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
