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

import yaml

from .. import executor
from ..access.discover_access import AccessDiscovery
from ..rules.engine import (
    CheckResult,
    CheckStatus,
    RulesEngine,
    Severity,
)
from .compat import asdict
from .utils import Spinner, write_protected

# Split modules (review plan V2); names re-exported so the pipeline API
# below stays importable from lib.steps
from .phase_hooks import (  # noqa: F401,E402
    adjust_severity_for_standby,
    detect_phantom_stopped_resources,
    extract_hana_resource_state,
    gate_skip_message,
    get_resource_agent_label,
    post_config_phase1,
    post_pacemaker_phase1,
    post_phase_hook,
    post_sap_phase1,
    post_sap_phase2,
)
from .run_summary import (  # noqa: F401,E402
    ESSENTIAL_COMMANDS,
    RERUN,
    INSTALL_STEP_KEYS,
    final_install_status,
    finish_run,
    results_count_line,
    summarize_check_results,
)
from .step_report import step_generate_report  # noqa: F401,E402

logger = logging.getLogger(__name__)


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
                        message=f"{type(e).__name__}: {e}",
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

    # For the SAP step, use filtered hana_nodes if available; the loop
    # below re-evaluates this per phase (SAP phase 1 fills _hana_nodes)
    effective_nodes = nodes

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


def step_cluster_config_check(check) -> bool:
    """Step 2: Check cluster configuration."""
    return check.run_step("config")


def step_pacemaker_check(check) -> bool:
    """Step 3: Check Pacemaker/Corosync status."""
    return check.run_step("pacemaker")


def step_sap_check(check) -> bool:
    """Step 4: SAP-specific checks."""
    return check.run_step("sap")


def run_all_checks(check, force_rediscover: bool = False, skip_steps: list = None) -> int:
    """
    Run all health checks in sequence.
    Returns exit code (0 = success, non-zero = failure).

    The install prompt's rerun LOOPS here (five-pillar M2 nit): the old
    run_all_checks -> finish_run -> run_all_checks recursion burned a
    stack frame per monitor-loop rerun. A RERUN return from finish_run
    restarts the body with force_rediscover=False and skip_steps=[] -
    exactly the arguments the recursion used.
    """
    while True:
        # Clear all state from any previous run (review round 2, C14):
        # results, detections, engine run state - also per rerun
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

        code = finish_run(check, results, failed_steps, skip_steps)
        if code is not RERUN:
            return code
        # the prompt's rerun: the arguments the recursion used
        force_rediscover, skip_steps = False, []
