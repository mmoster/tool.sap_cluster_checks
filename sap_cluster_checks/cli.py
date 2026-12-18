"""
SAP Pacemaker Cluster Health Check - Main Wrapper

This is the main entry point for the cluster health check tool.
It orchestrates all checks starting with access discovery.

Workflow:
1. Discover access methods to cluster nodes
2. Run cluster configuration checks (CHK_* rules)
3. Run Pacemaker/Corosync checks
4. Run SAP-specific checks
5. Generate report
"""

import os
import sys
import re
import argparse
import logging
from pathlib import Path
from datetime import datetime

from .lib.run_summary import missing_essential_commands, reports_missing_packages
from .lib.steps import (
    adjust_severity_for_standby,
    get_resource_agent_label,
    post_phase_hook,
    detect_phantom_stopped_resources,
    extract_hana_resource_state,
    gate_skip_message,
    load_rules_engine,
    post_config_phase1,
    post_pacemaker_phase1,
    post_sap_phase1,
    post_sap_phase2,
    run_rules_parallel,
    run_step,
    run_all_checks,
    step_access_discovery,
    step_cluster_config_check,
    step_generate_report,
    step_pacemaker_check,
    step_sap_check,
)
from .lib.cluster_config import extract_cluster_config
from .lib.config_extractor import (
    ConfigExtractor as ConfigExtractor,
)  # re-export (tests patch cli.ConfigExtractor)
from .lib.menu import MenuContext, run_menu_loop
from .version import __version__
from .lib.next_steps import print_next_steps


import yaml

from .access.discover_access import AccessDiscovery
from .access.config_display import show_config, delete_config, export_ansible_vars
from .access.models import resolve_cluster_key
from .access.sosreport_ops import fetch_sosreports, create_and_fetch_sosreports
from .rules.dispatch import CheckDispatch
from .rules.handlers.detection import cluster_type_from_clone_max
from .rules.engine import RulesEngine, get_rhel_major
from .lib import (
    print_guide,
    print_steps,
    print_suggestions,
    interactive_startup,
    run_usage_scan,
    check_for_updates,
    ClusterReportData,
    REPORT_VERSION,
)
from .lib.install_status import InstallStatusMixin
from .lib.install_guide import InstallGuideMixin
from .lib.hana_status import HanaStatusMixin

logger = logging.getLogger(__name__)

SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_OUTPUT_DIR = Path.cwd() / "results"


class GateRegistry:
    """Registry of named gate functions for dispatch-driven check execution.

    Gates are boolean predicates that control whether a check or phase runs.
    They represent runtime cluster state (e.g. HANA resource running, HANA installed).
    """

    def __init__(self):
        self._gates = {}

    def register(self, name, fn):
        """Register a gate function by name."""
        self._gates[name] = fn

    def names(self):
        """Names of all registered gates (for manifest validation)."""
        return set(self._gates)

    def evaluate(self, name):
        """Evaluate a gate. Returns True if gate passes (check should run).

        Returns True for unknown gates (fail-open) to avoid silently
        skipping checks - but never SILENTLY: an unknown gate name is a
        manifest/registration drift bug and a crashing gate function is
        a tool bug; both log a warning so gating remains diagnosable
        (review round 2, E1). The manifest loader additionally validates
        gate names against this registry (validate_against_rules).
        """
        fn = self._gates.get(name)
        if fn is None:
            logger.warning(
                "Gate '%s' is not registered - failing open. Fix the gate "
                "name in check_dispatch.yaml or register the gate.",
                name,
            )
            return True
        try:
            return bool(fn())
        except Exception as e:  # noqa: BLE001 - the boundary is logged
            logger.warning("Gate '%s' raised - failing open: %s: %s", name, type(e).__name__, e)
            return True


class ClusterHealthCheck(InstallStatusMixin, InstallGuideMixin, HanaStatusMixin):
    """Main orchestrator for SAP Pacemaker cluster health checks."""

    # Default rules path relative to script directory
    DEFAULT_RULES_PATH = str(SCRIPT_DIR / "rules" / "health_checks")
    MAX_PARALLEL_RULES = 4

    def __init__(
        self,
        config_dir: str = None,
        sosreport_dir: str = None,
        hosts_file: str = None,
        workers: int = 10,
        rules_path: str = None,
        verbosity: int = 0,
        ansible_group: str = None,
        skip_ansible: bool = False,
        cluster_name: str = None,
        local_mode: bool = False,
        strict_mode: bool = False,
        generate_pdf: bool = False,
        force_offline: bool = False,
        noninteractive: bool = False,
        dispatch_path: str = None,
    ):
        self.config_dir = Path(config_dir) if config_dir else DEFAULT_OUTPUT_DIR
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.sosreport_dir = sosreport_dir
        self.hosts_file = hosts_file
        self.workers = workers
        self.rules_path = rules_path or self.DEFAULT_RULES_PATH
        self.access_config = None
        self.rules_engine = None
        self.check_results = []
        self.verbosity = verbosity
        self.debug = verbosity >= 3  # backward compat for _debug_print()
        self.verbose_pdf = verbosity >= 1  # backward compat for PDF verbose
        self.ansible_group = ansible_group
        self.skip_ansible = skip_ansible
        self.cluster_name = cluster_name
        self.local_mode = local_mode
        self.strict_mode = strict_mode
        self.generate_pdf = generate_pdf
        self.force_offline = force_offline  # Prefer SOSreport data even when SSH works
        # F2 (external audit 2026-12-16): --cron and other non-interactive
        # entry points must never block on a prompt (the end-of-run
        # install prompt consults this).
        self.noninteractive = noninteractive
        self.majority_makers = []  # Nodes that are majority makers (Scale-Out)
        self.last_pdf_file = None  # Track last generated PDF for auto-open
        self.last_report_yaml = None  # Track the report YAML (single render source)
        self._hana_resource_state = (
            "unknown"  # running/partially_running/stopped/disabled/unmanaged/maintenance/absent
        )
        self._hana_installed = False  # Whether HANA is installed on any node
        # Detected SAP workloads (sap_hana / sap_app) - set by
        # post_config_phase1 from the resource configuration
        # (lib/sap_workloads.py: the ASCS/ERS extension seam)
        self._detected_workloads = set()
        self._hana_db_status = {}  # HANA DB status and replication info
        self._detected_topology = None  # 'Scale-Up' or 'Scale-Out'
        self._detected_arch_type = None  # 'legacy' or 'angi' (from detect_arch_type)
        self._install_results = []  # CHK_HANA_INSTALLED results (for _gather_hana_db_status)
        self._hana_nodes = {}  # Nodes where HANA is installed (filtered node dict)
        self._standby_nodes = []  # Nodes in standby (from CHK_NODE_STATUS)

        # Load dispatch manifest
        self.dispatch = CheckDispatch(dispatch_path)
        if not self.dispatch.load():
            reason = getattr(self.dispatch, "load_error", None) or "not found or invalid"
            if dispatch_path:
                print(f"[ERROR] dispatch manifest: {reason}")
            else:
                print(f"[ERROR] rules/check_dispatch.yaml: {reason}")
                print("        Re-clone from repository (or sap-hc --update) to restore.")
            sys.exit(1)

        # Gate registry for dispatch-driven execution.
        # Lambdas capture `self` and read fields at evaluation time (late binding),
        # so gate results reflect current state when run_step evaluates them.
        self._gate_registry = GateRegistry()
        self._gate_registry.register(
            "hana_resource_running",
            lambda: self._hana_resource_state in ("running", "partially_running"),
        )
        self._gate_registry.register("hana_installed", lambda: self._hana_installed)
        # SAP workload gates (the SAP application cluster extension seam):
        # open when the corresponding workload is detected - future
        # ASCS/ERS rules gate on sap_app_workload the way HANA rules
        # gate on hana_installed
        self._gate_registry.register("sap_hana_workload", lambda: self._has_workload("sap_hana"))
        self._gate_registry.register("sap_app_workload", lambda: self._has_workload("sap_app"))
        self._gate_registry.register(
            "not_legacy_scaleup",
            lambda: (
                not (self._detected_arch_type == "legacy" and self._detected_topology == "Scale-Up")
            ),
        )
        self._gate_registry.register("sbd_fencing_in_use", self._detect_sbd_fencing_in_use)

    def _detect_sbd_fencing_in_use(self) -> bool:
        """Gate for CHK_SBD_WATCHDOG: is SBD-based fencing actually used?

        Without this gate the check would warn about missing SBD on
        clusters that fence via cloud/other agents (fence_aws, fence_xvm).
        SBD is in use when a fence_sbd (or external/sbd) stonith device
        appears in the collected cluster resources, an SBD config file
        exists in a sosreport archive, or the local node has one.
        """
        if self.rules_engine:
            try:
                rc = self.rules_engine.get_cluster_resources_config()
                stonith_raw = str((rc or {}).get("stonith", {}).get("raw", ""))
                if "fence_sbd" in stonith_raw or "external/sbd" in stonith_raw:
                    return True
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("SBD fencing detection probe (E1-T7 family) failed: %s", e)
        if self.access_config:
            for info in self.access_config.nodes.values():
                sos_path = info.get("sosreport_path")
                if sos_path and (Path(sos_path) / "etc" / "sysconfig" / "sbd").exists():
                    return True
        # F-13 (re-review 2026-12-17): the local /etc/sysconfig/sbd is
        # cluster data only when a node is local. In SSH mode this
        # workstation is not a cluster node - its own SBD config (a dev
        # install, say) must not open the gate and run
        # CHK_SBD_WATCHDOG against wrong-host data.
        local_node = any(
            info.get("preferred_method") == "local"
            for info in (self.access_config.nodes.values() if self.access_config else [])
        )
        return local_node and Path("/etc/sysconfig/sbd").exists()

    def _report_hana_db_status(self, cluster_config: dict):
        """hana_db_status for the report YAML, with the replication status.

        The YAML is the single source of the PDF, so everything the PDF
        shows about System Replication is stored here: the live DB/SR
        probe (when it ran) plus the status the SR checks verified
        (replication_status_from_results). For a HANA cluster whose DB
        probe did not run (sosreport analysis, probe failure) the entry
        still exists - keys nobody determined stay absent/None and the
        PDF renders them as 'not determinable' instead of hiding the
        section or claiming 'not running'.
        """
        from .lib.hana_status import (
            cib_sr_hook_summary,
            cib_sr_topology,
            parse_cib_sr_hooks,
            replication_status_from_results,
        )

        status = dict(self._hana_db_status or {})
        is_hana = bool(status) or bool((cluster_config or {}).get("sid"))
        if not is_hana:
            return None
        replication = replication_status_from_results(self.check_results)
        if not replication.get("overall_status") or not status.get("sr_topology"):
            # Fallback (user decision 2026-12-17): the database itself
            # did not answer (typical for sosreport analysis). The
            # HA/DR hook's srHook attributes in the CIB are the
            # cluster's view of the replication - they can lag the real
            # database state, but without a DB answer they are the only
            # source. Stored with its own source label so the report
            # can never pass it off as the database's status.
            text, source = self._collect_cib_text()
            hooks = parse_cib_sr_hooks(text)
            if hooks:
                replication["cib_sr_hook"] = hooks
                replication["cib_status"] = cib_sr_hook_summary(hooks)
                replication["cib_source"] = source
            if not status.get("sr_topology"):
                topology = cib_sr_topology(text, hooks)
                if topology:
                    replication["cib_topology"] = topology
                    replication["cib_source"] = source
        status["replication_status"] = replication
        return status

    def _collect_cib_text(self) -> tuple:
        """(text, source) of CIB-shaped data for the srHook fallback.

        Sosreport nodes: the captured cib.xml (crm_report) and the
        crm_mon / pcs property outputs. Live nodes: 'cibadmin -Q'
        through the executor (read-only). First node with data wins.
        """
        nodes = (self.access_config.nodes if self.access_config else {}) or {}
        for node, info in nodes.items():
            sos_path = info.get("sosreport_path")
            method = info.get("preferred_method")
            if sos_path and (method == "sosreport" or getattr(self, "force_offline", False)):
                base = Path(sos_path)
                chunks = []
                for pattern in (
                    "sos_commands/pacemaker/crm_report*/*/cib.xml",
                    "sos_commands/pacemaker/crm_mon*",
                    "sos_commands/pacemaker/pcs_property*",
                    "sos_commands/pacemaker/pcs_config",
                ):
                    for f in sorted(base.glob(pattern)):
                        try:
                            if f.is_file() and f.stat().st_size < 20 * 1024 * 1024:
                                chunks.append(f.read_text(encoding="utf-8", errors="replace"))
                        except OSError as e:
                            logger.debug("CIB fallback read failed for %s: %s", f, e)
                if chunks:
                    return "\n".join(chunks), f"CIB srHook attributes (sosreport {node})"
            elif method in ("ssh", "local") and self.rules_engine:
                try:
                    ok, out = self.rules_engine._execute_command_raw(  # pylint: disable=protected-access
                        "cibadmin -Q 2>/dev/null", node, method, info.get("ssh_user")
                    )
                except Exception as e:  # noqa: BLE001 - fallback probe, logged
                    logger.debug("cibadmin fallback probe failed on %s: %s", node, e)
                    continue
                if ok and out:
                    return out, f"CIB srHook attributes (cibadmin -Q on {node})"
        return "", None

    def _debug_print(self, message: str):
        """Log a debug message (shown with -vv/--debug; legacy name kept).

        Routes through the logging module so debug output lands on
        stderr with timestamps and never pollutes the stdout report
        flow. The 51 call sites across cli/cluster_config/hana_status/
        steps need no changes.
        """
        logger.debug(message)

    def _get_rhel_major(self) -> int:
        """Get RHEL major version from discovered cluster config, default 9."""
        return get_rhel_major(self.access_config)

    def _extract_cluster_config(self, cluster_name: str = None) -> dict:
        """Delegates to cluster_config."""
        return extract_cluster_config(self, cluster_name)

    def _build_cluster_report_data(
        self, cluster_name: str = None, summary: dict = None, analysis_timestamp: str = None
    ) -> ClusterReportData:
        """
        Build unified ClusterReportData from current state.

        This is the single source of truth for all report data, consolidating
        information from:
        - AccessConfig (cluster configuration)
        - RulesEngine (data source info, resource config from cib.xml)
        - check_results (health check results)
        - check_install_status (installation status)

        Args:
            cluster_name: Override cluster name (auto-detected if None)
            summary: Pre-computed summary dict (computed if None)

        Returns:
            ClusterReportData instance with all fields populated
        """
        # Auto-detect cluster name if not provided
        if cluster_name is None:
            cluster_name = "unknown"
            if self.access_config and hasattr(self.access_config, "clusters"):
                # Find cluster name from nodes
                for ckey, cinfo in self.access_config.clusters.items():
                    nodes = cinfo.get("nodes", [])
                    if any(n in (self.access_config.nodes or {}) for n in nodes):
                        cluster_name = cinfo.get("cluster_name", ckey)
                        break
                # Fallback: use most recently discovered cluster
                if cluster_name == "unknown":
                    latest = None
                    for ckey, cinfo in self.access_config.clusters.items():
                        discovered_at = cinfo.get("discovered_at", "")
                        if latest is None or discovered_at > latest:
                            latest = discovered_at
                            cluster_name = cinfo.get("cluster_name", ckey)

        # Get cluster configuration from access_config. -C accepts the
        # cluster_id or the cluster_name (multi-cluster work instruction
        # 2026-12-17); resolve to the entry key, then read the display
        # name from the entry.
        cluster_config = {}
        cluster_key = None
        if self.access_config and hasattr(self.access_config, "clusters"):
            cluster_key = resolve_cluster_key(self.access_config.clusters, cluster_name)
            if cluster_key and cluster_key != "ambiguous":
                entry = self.access_config.clusters[cluster_key]
                cluster_name = entry.get("cluster_name", cluster_key)
                cluster_config = dict(entry)

        # Extract detailed config from pcs config output
        # This fills in SAP HANA parameters, VIPs, STONITH, etc.
        extracted_config = self._extract_cluster_config(cluster_name)
        if extracted_config:
            # Merge extracted config - extracted values take precedence for None/empty values
            for key, value in extracted_config.items():
                if value is not None and (
                    cluster_config.get(key) is None or cluster_config.get(key) == ""
                ):
                    cluster_config[key] = value

        # Get node list
        node_list = list(self.access_config.nodes.keys()) if self.access_config else []

        # Determine cluster type from CHK_CLUSTER_TYPE result (uses clone-max)
        cluster_type = "Scale-Up"  # Default
        cluster_type_result = next(
            (r for r in self.check_results if r.check_id == "CHK_CLUSTER_TYPE"), None
        )
        if cluster_type_result and cluster_type_result.details:
            cluster_type = cluster_type_result.details.get("cluster_type", "Scale-Up")
        else:
            # Fallback if no check result - THE same rule as the
            # CHK_CLUSTER_TYPE handler (review B2: this copy had drifted
            # to > 2, so clone_max 3 was Scale-Up here and Scale-Out in
            # the check, and majority-maker gating silently changed).
            cluster_type = cluster_type_from_clone_max(cluster_config.get("clone_max", 2))

        # Get data source info from rules engine
        data_source_info = {}
        if self.rules_engine:
            data_source_info = self.rules_engine.get_data_source_info()

        # Get resource configuration from cib.xml
        resource_config = {}
        majority_makers = list(self.majority_makers) if self.majority_makers else []
        if self.rules_engine:
            resource_config = self.rules_engine.get_cluster_resources_config()
            # Majority makers only exist in Scale-Out (clone-max >= 4);
            # Scale-Up nodes with HANA exclusion constraints are app
            # servers. Plural + cluster-membership filtered (C13).
            if resource_config.get("available"):
                for mm_node in self._majority_makers_from_resource_config(
                    resource_config, cluster_type, node_list
                ):
                    if mm_node not in majority_makers:
                        majority_makers.append(mm_node)
                    self._debug_print(f"Scale-Out majority maker: {mm_node}")

        # Build results list from check_results. Every result carries
        # its own remediation hint (from the rule YAML) so the analysis
        # YAML is self-contained: the PDF renders purely from this
        # file and never looks rules up (architecture review 2026-12-18
        # follow-up - new checks must appear in the report without the
        # render path knowing them).
        remediation_by_check = {}
        if self.rules_engine:
            for rule in getattr(self.rules_engine, "rules", None) or []:
                if getattr(rule, "remediation", None):
                    remediation_by_check[rule.check_id] = rule.remediation
        results_dict = [
            {
                "check_id": r.check_id,
                "node": r.node,
                "status": r.status.value,
                "severity": r.severity.value,
                "message": r.message,
                "description": r.description,
                "remediation": remediation_by_check.get(r.check_id),
                "details": r.details if r.details else {},
            }
            for r in self.check_results
        ]

        # Compute summary if not provided - THE shared definition
        # (five-pillar M1.1): this inline copy counted raw FAILED (so a
        # warning finding was both a failure here and a warning in the
        # console summary) and missed FAILED+INFO warnings.
        if summary is None:
            from .lib.run_summary import summarize_check_results

            summary = summarize_check_results(self.check_results)

        # Get installation status
        install_status = None
        try:
            install_status = self.check_install_status()
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("report install-status probe failed: %s", e)
        # Determine if cluster is running
        # First check discovery-time status (from access discovery)
        cluster_running = cluster_config.get("cluster_running", True)

        # Also check install status (runtime check)
        if install_status:
            has_config = install_status.get("corosync_conf_exists") or install_status.get(
                "cib_exists"
            )
            pacemaker_running = install_status.get("pacemaker_running")
            if has_config and not pacemaker_running:
                cluster_running = False

        # Build the unified report data
        report_data = ClusterReportData(
            # Metadata - one timestamp per run: the caller (the report
            # step) passes its captured datetime so the YAML filename,
            # the PDF filename and the data timestamp cannot straddle a
            # minute boundary (review round 2, C32)
            version=REPORT_VERSION,
            timestamp=analysis_timestamp or datetime.now().isoformat(),
            # Data source
            data_source=data_source_info.get("description", "Unknown"),
            access_method=data_source_info.get("primary_method", "unknown"),
            used_cib_xml=data_source_info.get("used_cib_xml", False),
            cluster_running=cluster_running,
            hana_resource_state=self._hana_resource_state,
            hana_db_status=self._report_hana_db_status(cluster_config),
            # Cluster info
            cluster_name=cluster_name,
            cluster_id=cluster_key,
            cluster_type=cluster_type,
            nodes=node_list,
            majority_makers=majority_makers,
            # OS/Software versions (from install_status or extracted config)
            rhel_version=(install_status.get("rhel_version") if install_status else None)
            or cluster_config.get("rhel_version"),
            pacemaker_version=(install_status.get("pacemaker_version") if install_status else None)
            or cluster_config.get("pacemaker_version"),
            resource_agent=self.get_resource_agent_label(),
            # SAP HANA config
            sid=cluster_config.get("sid"),
            instance_number=cluster_config.get("instance_number"),
            virtual_ip=cluster_config.get("virtual_ip"),
            secondary_vip=cluster_config.get("secondary_vip"),
            replication_mode=cluster_config.get("replication_mode"),
            operation_mode=cluster_config.get("operation_mode"),
            secondary_read=cluster_config.get("secondary_read"),
            # Node config
            node1_hostname=cluster_config.get("node1_hostname"),
            node1_ip=cluster_config.get("node1_ip"),
            node2_hostname=cluster_config.get("node2_hostname"),
            node2_ip=cluster_config.get("node2_ip"),
            sites=cluster_config.get("sites"),
            node_hardware=cluster_config.get("node_hardware"),
            # HA parameters
            prefer_site_takeover=cluster_config.get("prefer_site_takeover"),
            automated_register=cluster_config.get("automated_register"),
            duplicate_primary_timeout=cluster_config.get("duplicate_primary_timeout"),
            migration_threshold=cluster_config.get("migration_threshold"),
            # Resource config
            resource_type=cluster_config.get("resource_type"),
            resource_name=cluster_config.get("resource_name"),
            topology_resource=cluster_config.get("topology_resource"),
            vip_resource=cluster_config.get("vip_resource"),
            secondary_vip_resource=cluster_config.get("secondary_vip_resource"),
            # STONITH
            stonith_device=cluster_config.get("stonith_device"),
            stonith_params=cluster_config.get("stonith_params"),
            # CIB resource config
            resource_config=resource_config if resource_config.get("available") else {},
            # Installation status
            install_status=install_status or {},
            # Results
            results=results_dict,
            summary=summary,
        )

        return report_data

    def print_banner(self):
        """Print the tool banner."""
        print("""
╔═══════════════════════════════════════════════════════════════╗
║       SAP Pacemaker Cluster Health Check Tool                 ║
║       Red Hat Enterprise Linux (RHEL 8/9/10)                  ║
╠───────────────────────────────────────────────────────────────╣
║  -h help | -i install guide | -G usage guide | --suggest tips ║
╚═══════════════════════════════════════════════════════════════╝
""")
        if self.debug:
            print("=" * 63)
            print(" DEBUG MODE ENABLED - Configuration Files")
            print("=" * 63)
            print(f"  Config directory:    {self.config_dir}")
            print(f"  Access config file:  {self.config_dir / AccessDiscovery.CONFIG_FILE}")
            print(f"  Rules path:          {self.rules_path}")
            print(f"  Strict mode:         {self.strict_mode}")
            print(f"  Local mode:          {self.local_mode}")
            print(f"  Hosts file:          {self.hosts_file or '(auto-discover from Ansible)'}")
            print(f"  SOSreport dir:       {self.sosreport_dir or '(not set)'}")
            print(f"  Workers:             {self.workers}")
            print()

    def step_access_discovery(self, force: bool = False) -> bool:
        """Delegates to lib/steps.py."""
        return step_access_discovery(self, force)

    def load_rules_engine(self):
        """Delegates to lib/steps.py."""
        return load_rules_engine(self)

    def run_rules_parallel(self, rules: list, nodes: dict) -> list:
        """Delegates to lib/steps.py."""
        return run_rules_parallel(self, rules, nodes)

    # ------------------------------------------------------------------
    # Dispatch-driven step execution
    # ------------------------------------------------------------------

    def run_step(self, step_name: str) -> bool:
        """Delegates to lib/steps.py."""
        return run_step(self, step_name)

    def get_resource_agent_label(self) -> str:
        """Delegates to lib/steps.py."""
        return get_resource_agent_label(self)

    def gate_skip_message(self, gate_name: str) -> str:
        """Delegates to lib/steps.py."""
        return gate_skip_message(self, gate_name)

    def post_phase_hook(self, step_name: str, phase: int, results: list, nodes: dict):
        """Delegates to lib/steps.py."""
        return post_phase_hook(self, step_name, phase, results, nodes)

    def post_config_phase1(self, results: list):
        """Delegates to lib/steps.py."""
        return post_config_phase1(self, results)

    def post_pacemaker_phase1(self, results: list):
        """Delegates to lib/steps.py."""
        return post_pacemaker_phase1(self, results)

    def post_sap_phase1(self, results: list, nodes: dict):
        """Delegates to lib/steps.py."""
        return post_sap_phase1(self, results, nodes)

    def post_sap_phase2(self, results: list):
        """Delegates to lib/steps.py."""
        return post_sap_phase2(self, results)

    def adjust_severity_for_standby(self):
        """Delegates to lib/steps.py."""
        return adjust_severity_for_standby(self)

    def detect_phantom_stopped_resources(self):
        """Delegates to lib/steps.py."""
        return detect_phantom_stopped_resources(self)

    def extract_hana_resource_state(self, results: list) -> str:
        """Delegates to lib/steps.py."""
        return extract_hana_resource_state(self, results)

    # ------------------------------------------------------------------
    # Public step methods (thin wrappers around run_step)
    # ------------------------------------------------------------------

    def step_cluster_config_check(self) -> bool:
        """Delegates to lib/steps.py."""
        return step_cluster_config_check(self)

    def step_pacemaker_check(self) -> bool:
        """Delegates to lib/steps.py."""
        return step_pacemaker_check(self)

    def step_sap_check(self) -> bool:
        """Delegates to lib/steps.py."""
        return step_sap_check(self)

    def step_generate_report(self) -> bool:
        """Delegates to lib/steps.py."""
        return step_generate_report(self)

    def reset_run_state(self):
        """Clear all state that belongs to a single analysis run.

        The interactive menu reruns run_all_checks on the same instance;
        without this reset the rerun inherits the previous run's
        detection state (review round 2, C14): standby nodes and
        majority makers from run 1 leak into run 2's report even when
        the cluster changed in between, and rules-engine results and
        data-source provenance accumulate twice.
        """
        self.check_results = []
        self.majority_makers = []
        self._standby_nodes = []
        self._detected_topology = None
        self._detected_arch_type = None
        self._hana_resource_state = "unknown"
        self._hana_installed = False
        self._hana_db_status = {}
        self._install_results = []
        self._hana_nodes = {}
        # F16 (external audit 2026-12-16): the report paths belong to
        # the run too - a rerun that aborts before the report step left
        # run 1's paths in place, and the menu rendered stale data as
        # current
        self.last_pdf_file = None
        self.last_report_yaml = None
        # P2: the run-scoped install-status probe cache
        self._install_status_cache = {}
        # SAP workload detection belongs to the run (reruns detect afresh)
        self._detected_workloads = set()
        if self.rules_engine is not None:
            self.rules_engine.reset_run_state()

    @staticmethod
    def _majority_makers_from_resource_config(
        resource_config: dict, cluster_type: str, node_list: list
    ) -> list:
        """Cluster-member majority makers from the resource summary.

        C13 (Review Round 2): the parsers expose plural fields because
        more than one node can be excluded from HANA (2+ tie-breakers).
        Filtering by cluster membership matters: restructures leave
        stale avoidance constraints behind for removed nodes (the ndc
        capture still avoids the removed ndc2hana03), and those must
        not surface as phantom majority makers. An empty node list
        (no access config) keeps the unfiltered plural. Scale-Up
        excluded nodes are app servers, not majority makers.
        """
        candidates = list(resource_config.get("majority_makers") or [])
        legacy = resource_config.get("majority_maker")
        if legacy and legacy not in candidates:
            candidates.insert(0, legacy)
        if cluster_type != "Scale-Out":
            return []
        return [mm for mm in candidates if not node_list or mm in node_list]

    def _has_workload(self, workload: str) -> bool:
        """Gate helper: is this SAP workload detected on the cluster?

        Late-binding like the other gate lambdas - reads the run's
        detection state at evaluation time (lib/sap_workloads.py, the
        SAP application cluster extension seam: sap_hana / sap_app).
        """
        return workload in self._detected_workloads

    def gate_names(self) -> set:
        """Names of the registered dispatch gates (for manifest validation)."""
        return self._gate_registry.names()

    def run_all_checks(self, force_rediscover: bool = False, skip_steps: list = None) -> int:
        """Delegates to lib/steps.py."""
        return run_all_checks(self, force_rediscover, skip_steps)

    def _print_next_steps(self, results: dict, skip_steps: list = None):
        """Delegates to next_steps."""
        return print_next_steps(self, results, skip_steps=skip_steps)


# Note: print_guide(), print_steps(), print_suggestions(), interactive_startup(),
# run_usage_scan(), print_usage_help(), scan_for_resources(), extract_sosreports_parallel()
# are now imported from lib module


# Functions moved to lib/ modules:
# - print_guide, print_steps, print_suggestions (lib/installation.py)
# - interactive_startup, run_usage_scan, print_usage_help (lib/interactive.py)
# - scan_for_resources, extract_sosreports_parallel, check_for_updates (lib/utils.py)


# [Content removed - see lib/ modules]


def _rhel_major_from_config(config_dir: Path) -> int:
    """Extract RHEL major version from saved access config, default 9."""
    config_path = config_dir / AccessDiscovery.CONFIG_FILE
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for cinfo in data.get("clusters", {}).values():
                rv = cinfo.get("rhel_version", "")
                m = re.search(r"(\d+)", str(rv))
                if m:
                    return int(m.group(1))
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("parsing RHEL major version failed: %s", e)
    return 9


def _open_pdf_if_possible(pdf_file) -> None:
    """Open a PDF with the system viewer; best effort, never raises."""
    import platform

    # S-5 (re-review 2026-12-17): documented exception to the executor
    # rule - a detached GUI opener (xdg-open), never check data, never
    # corpus-relevant
    import subprocess

    try:
        system = platform.system()
        if system == "Linux":
            subprocess.Popen(
                ["xdg-open", str(pdf_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif system == "Darwin":  # macOS
            subprocess.Popen(
                ["open", str(pdf_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif system == "Windows":
            os.startfile(str(pdf_file))  # pylint: disable=no-member
    except Exception as e:  # noqa: BLE001 - E1-Rest: visible below
        logger.debug("opening PDF viewer failed: %s", e)
        print(f"  [INFO] Could not open the PDF automatically ({e}) - {pdf_file}")
        return
    print("  Opening PDF...")


def _build_parser() -> argparse.ArgumentParser:
    """The CLI parser (M2, five-pillar review: verbatim out of main -
    main is action orchestration only).

    Adding an action means: one add_argument here plus its handler in
    main(). The no-input fallback lists its actions explicitly, so a
    new action MUST be added there too (test_cli_coverage pins the
    ones that matter)."""
    parser = argparse.ArgumentParser(
        description="SAP Pacemaker Cluster Health Check Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                          Run on cluster node (auto-detects local mode)
  %(prog)s --local                  Explicit local mode (on cluster node)
  %(prog)s hana03                   Auto-discover cluster from hana03 and check all members
  %(prog)s -C mycluster             Use previously discovered cluster 'mycluster'
  %(prog)s -d hana03                Same with debug output
  %(prog)s --access-only hana03     Only test access (discover cluster members)
  %(prog)s -g sap_cluster           Only check hosts in Ansible group 'sap_cluster'
  %(prog)s --show-config            Show all discovered clusters and nodes
  %(prog)s --show-config mycluster  Show config for specific cluster
  %(prog)s -S hana03                Show config for cluster containing hana03
  %(prog)s -H hosts.txt             Use custom hosts file
  %(prog)s -s /path/to/sosreports   Use SOSreport directory
  %(prog)s -v hana03                Verbose PDF - show all checks in detail (for audits)
  %(prog)s -i                        Show installation guide (shortcut)
  %(prog)s --suggest                Show suggestions for first failing step
  %(prog)s --suggest install        Show full installation guide
  %(prog)s --list-steps             List all steps with suggestion commands
        """,
    )

    # Input sources
    parser.add_argument("hosts", nargs="*", help="Hostname(s) to check (e.g., hana01 hana02)")
    parser.add_argument("--hosts-file", "-H", help="File containing list of hosts (one per line)")
    parser.add_argument(
        "--version",
        action="version",
        version=f"sap-cluster-checks {__version__}",
        help="Show version and exit",
    )
    parser.add_argument(
        "--trust-new-hosts",
        action="store_true",
        help="Accept unknown SSH host keys on first contact (trust on first use; "
        "changed keys always fail). Default: strict host key checking",
    )
    parser.add_argument(
        "--report",
        metavar="YAML",
        help="Render the PDF report from a saved analysis YAML "
        "(works on any system with the package + fpdf2 - no cluster needed)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Force SOSreport-only analysis even when SSH access is possible "
        "(for historical archives; default prefers live SSH when reachable)",
    )
    parser.add_argument(
        "--sosreport-dir",
        "-s",
        help="Directory containing SOSreport archives/directories (default: ./sosreports)",
    )
    parser.add_argument("--group", "-g", help="Only check hosts from this Ansible inventory group")
    parser.add_argument(
        "--cluster",
        "-C",
        help="Cluster to analyze: the unique cluster_id, or the cluster_name "
        "when unique (from previous discovery or a -s directory with several clusters)",
    )
    parser.add_argument(
        "--config-dir",
        "-c",
        help="Directory to store configuration and reports (default: ./results)",
    )

    # Actions
    parser.add_argument(
        "--access-only",
        "-a",
        action="store_true",
        help="Only run access discovery step",
    )
    parser.add_argument(
        "--show-config",
        "-S",
        nargs="?",
        const=True,
        default=False,
        metavar="CLUSTER|NODE",
        help="Display configuration and exit. Optionally specify cluster name or hostname to show only that cluster.",
    )
    parser.add_argument(
        "--delete-reports",
        "-D",
        action="store_true",
        help="Delete report files (keeps node access config)",
    )
    parser.add_argument(
        "--export-ansible",
        "-E",
        nargs="+",
        metavar=("CLUSTER", "OUTPUT_FILE"),
        help="Export cluster config as Ansible group_vars YAML. Usage: --export-ansible CLUSTER [output.yml]",
    )
    parser.add_argument(
        "--fetch-sosreports",
        "-F",
        nargs="*",
        metavar="CLUSTER_OR_NODE",
        help="Fetch SOSreports from cluster nodes via SCP. Prompts to create if missing. Usage: -F [CLUSTER|node1 node2...]",
    )
    parser.add_argument(
        "--create-sosreports",
        action="store_true",
        help="Auto-create SOSreports on nodes where missing (use with -F). Skips confirmation prompt.",
    )
    parser.add_argument(
        "--collect-sosreports",
        "-R",
        metavar="NODE",
        help="Collect SOSreports from cluster: discover nodes from NODE, configure SAP extensions, create and fetch SOSreports",
    )
    parser.add_argument(
        "--configure-extensions",
        action="store_true",
        default=None,
        help="Auto-configure SAP SOSreport extensions without prompting (use with -R)",
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Force rediscovery (ignore existing config)",
    )
    parser.add_argument(
        "--reuse-config",
        action="store_true",
        help="Reuse existing cluster_access_config.yaml instead of fresh discovery "
        "(same as SAP_HA_CHECK_REUSE_CONFIG=1)",
    )

    # Performance
    parser.add_argument(
        "--workers",
        "-w",
        type=int,
        default=10,
        help="Number of parallel workers (default: 10)",
    )

    # Rules
    parser.add_argument(
        "--rules-path",
        "-r",
        help="Path to CHK_*.yaml rules directory (default: ./rules/health_checks)",
    )
    parser.add_argument(
        "--dispatch-path",
        metavar="YAML",
        help=(
            "Use this check dispatch manifest instead of the installed "
            "rules/check_dispatch.yaml (review and rule development: which "
            "check runs in which step, phase and gate)"
        ),
    )
    parser.add_argument(
        "--try-rule",
        metavar="RULE_YAML",
        help=(
            "Run ONE rule YAML (may be an edited copy anywhere) through the real "
            "engine offline: its acceptance cases, or --rule-input; contacts no host"
        ),
    )
    parser.add_argument(
        "--rule-input",
        metavar="FILE",
        help="With --try-rule: captured command output to evaluate ('-' = stdin)",
    )
    parser.add_argument(
        "--list-rules",
        "-L",
        action="store_true",
        help="List available health check rules and exit",
    )

    # In-tool documentation (pacemaker-style 'describe'): no argument
    # lists all checks, CHK_<ID> documents one check, topics are
    # 'cron' and 'sosreports'.
    parser.add_argument(
        "--describe",
        nargs="*",
        metavar="CHECK_OR_TOPIC",
        help=(
            "Show documentation: no argument lists all checks; CHK_<ID> documents "
            "one check in detail (commands, validation, remediation); topics: "
            + ", ".join(["cron", "sosreports", "update"])
        ),
    )

    # Explicitly admin-invoked upgrade (never automatic, never during a
    # health check run). The manual git/pip procedure documented in
    # docs/advanced_usage.md is only the fallback for deployments whose
    # version predates this flag (e.g. v2).
    parser.add_argument(
        "--update",
        nargs="?",
        const="release",
        choices=["release", "main"],
        help=(
            "Upgrade this git deployment: 'release' (default) fast-forwards to "
            "the newest release tag, 'main' to the newest main-branch state. "
            "Asks for confirmation unless --yes. Updates are never automatic."
        ),
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Assume yes for the --update confirmation (scripted upgrades)",
    )

    # Skip options
    parser.add_argument(
        "--skip",
        nargs="+",
        choices=["access", "config", "pacemaker", "sap", "report"],
        help="Skip specific steps",
    )

    # Debug option (backward compatibility alias for -vvv)
    parser.add_argument(
        "--debug",
        "-d",
        action="store_true",
        help="Enable debug mode (equivalent to -vvv)",
    )

    # Strict mode option
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Strict mode: all checks required (fencing, alerts). Default: optional checks are warnings only",
    )

    # No-PDF option to skip PDF generation
    parser.add_argument(
        "--no-pdf",
        action="store_true",
        help="Skip PDF report generation (useful if fpdf2 is not installed)",
    )

    # Verbosity levels: -v (passed checks + verbose PDF), -vv (+ parsed values), -vvv (+ debug)
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help="Increase verbosity (-v: show passed checks, -vv: + parsed values, -vvv: + debug)",
    )

    # No-update-check option
    parser.add_argument(
        "--no-update-check",
        action="store_true",
        help="Skip checking for software updates",
    )

    # Scheduled non-interactive mode (cron): no menu, no PDF viewer, no
    # update check, never prompts - and the tool NEVER updates itself.
    # Applying a new version is an explicit manual admin action by
    # design (see README 'Scheduled daily runs').
    parser.add_argument(
        "--cron",
        action="store_true",
        help=(
            "Non-interactive scheduled run: no menu, no PDF viewer, no update "
            "check, prints a changes-since-last-run report. Nodes must be given "
            "on the command line (never prompts). Updates are always manual."
        ),
    )

    # Local mode option
    parser.add_argument(
        "--local",
        "-l",
        action="store_true",
        help="Run on cluster node itself (execute commands locally instead of via SSH)",
    )

    # Guide option
    parser.add_argument(
        "--guide",
        "-G",
        action="store_true",
        help="Show detailed usage guide with examples and next steps",
    )

    # Install guide shortcut
    parser.add_argument(
        "--install",
        "-i",
        action="store_true",
        help="Show installation guide (shortcut for --suggest install)",
    )

    # Suggest option
    parser.add_argument(
        "--suggest",
        nargs="?",
        const="auto",
        choices=["access", "config", "pacemaker", "sap", "install", "all", "auto"],
        help="Show suggestions for a step (default: first failing step from last run)",
    )
    parser.add_argument(
        "--suggest-skip",
        nargs="+",
        choices=["access", "config", "pacemaker", "sap", "install"],
        help="Skip these steps when auto-suggesting (use with --suggest)",
    )

    # List steps option
    parser.add_argument(
        "--list-steps",
        action="store_true",
        help="List all health check steps with descriptions",
    )

    # Usage/scan option
    parser.add_argument(
        "--usage",
        "-u",
        action="store_true",
        help="Scan current directory for sosreports, inventory files, and former results; interactive setup",
    )

    return parser


class _MainCtx:
    """Lazy per-run context for the action handlers: config_dir is
    created on first access (the read-only actions --update, --report,
    --describe, --suggest, --list-steps must not leave an empty output
    directory behind, so creation stays with the paths that need it)."""

    def __init__(self, args):
        self.args = args
        self._config_dir = None

    @property
    def config_dir(self) -> Path:
        if self._config_dir is None:
            self._config_dir = (
                Path(self.args.config_dir) if self.args.config_dir else DEFAULT_OUTPUT_DIR
            )
            self._config_dir.mkdir(parents=True, exist_ok=True)
        return self._config_dir

    @property
    def config_path(self) -> Path:
        return self.config_dir / AccessDiscovery.CONFIG_FILE


def _action_update(args, ctx):
    """The explicitly admin-invoked upgrade. This is the ONLY code path
    that changes the deployment - it never runs implicitly, never during
    a health check run."""
    from .lib.update import run_update

    sys.exit(run_update(args.update, assume_yes=args.yes))


def _action_report(args, ctx):
    """--report: render the PDF from a saved analysis YAML and exit
    (offline transfer - no cluster needed)."""
    from .report_generator import generate_report_from_yaml

    try:
        out = generate_report_from_yaml(args.report)
    except ImportError as e:
        # follow-up review (2026-12-17): without fpdf2 the action
        # crashed with a traceback - the action table runs outside the
        # run's error boundary. A missing optional package is an
        # install hint, not a crash.
        print(f"error: {e}", file=sys.stderr)
        print("       Install the PDF extra: pip install fpdf2", file=sys.stderr)
        sys.exit(2)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"PDF report: {out}")
    sys.exit(0)


def _action_usage(args, ctx):
    """Usage scan (-u): prepares args for the run and CONTINUES (returns
    without exiting) - the run follows with the chosen input source."""
    result = run_usage_scan(base_dir=args.sosreport_dir, seed_hosts=args.hosts or None)
    if result is None:
        sys.exit(0)

    # Process the result and run health check
    if result["action"] == "local":
        args.local = True
    elif result["action"] == "hosts":
        # Create temp hosts file (registered for cleanup, E4)
        from .lib.utils import write_temp_hosts_file

        args.hosts_file = write_temp_hosts_file(result["hosts"])
    elif result["action"] == "hosts_file":
        args.hosts_file = result["hosts_file"]
    elif result["action"] == "sosreport":
        args.sosreport_dir = result["sosreport_dir"]
    elif result["action"] == "continue":
        args.config_dir = result.get("config_dir")
    elif result["action"] == "fetch_sosreports":
        # Fetch SOSreports from cluster and then analyze them
        seed_node = result["seed_node"]
        output_dir = result.get("output_dir") or args.sosreport_dir
        downloaded = create_and_fetch_sosreports(
            seed_node=seed_node,
            output_dir=output_dir,
            interactive=sys.stdin.isatty(),
        )
        if downloaded:
            # Set sosreport_dir to where we downloaded them
            args.sosreport_dir = output_dir or str(Path.cwd() / "results" / "sosreports")
        else:
            print("  No SOSreports were collected.")
            sys.exit(1)
    # Continue to run the health check with the set arguments


def _action_guide(args, ctx):
    _cfg_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR
    print_guide(_rhel_major_from_config(_cfg_dir))
    sys.exit(0)


def _print_dynamic_install_guide_from_config(config_dir: Path, local_mode: bool) -> bool:
    """Print the dynamic install guide if a saved access config has
    nodes; returns whether it printed. Shared by -i and --suggest
    install."""
    config_path = config_dir / AccessDiscovery.CONFIG_FILE
    if not config_path.exists():
        return False
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            access_data = yaml.safe_load(f) or {}
        if access_data.get("nodes"):
            hc = ClusterHealthCheck(config_dir=str(config_dir), local_mode=local_mode)
            hc.access_config = type("Config", (), {"nodes": access_data.get("nodes", {})})()
            hc.print_dynamic_install_guide()
            return True
    except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
        logger.debug("dynamic install guide print failed: %s", e)
    return False


def _action_install(args, ctx):
    config_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR
    if _print_dynamic_install_guide_from_config(config_dir, args.local):
        sys.exit(0)
    # Fall back to static guide
    print_suggestions("install", _rhel_major_from_config(config_dir))
    sys.exit(0)


def _action_suggest(args, ctx):
    step = args.suggest
    skip_steps = args.suggest_skip or []
    config_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR

    if step == "auto":
        # Read last run status to find first failing step
        status_file = config_dir / "last_run_status.yaml"

        if not status_file.exists():
            print("No previous run found. Run a health check first:")
            print("  ./sap_cluster_checks.py hana01")
            print("\nOr specify a step directly:")
            print("  ./sap_cluster_checks.py --suggest config")
            sys.exit(1)

        try:
            with open(status_file, "r", encoding="utf-8") as f:
                status = yaml.safe_load(f)
        except yaml.YAMLError as e:
            print(
                f"error: last run status file {status_file} is corrupt ({e})",
                file=sys.stderr,
            )
            sys.exit(1)
        # E3 (review round 2): safe_load returns None for an empty
        # file - the old status.get() crashed with an AttributeError
        if not isinstance(status, dict) or not status:
            print(
                f"error: last run status file {status_file} is empty or "
                "unreadable - rerun a health check first",
                file=sys.stderr,
            )
            sys.exit(1)

        # Check for package/command issues in the last report
        packages_missing = False
        # Find most recent report - via the shared naming scheme
        # (review round 2, C34: the old glob matched nothing the
        # writer ever wrote)
        from .report_generator import find_analysis_yamls

        reports = find_analysis_yamls(config_dir)
        if reports:
            try:
                with open(reports[0], "r", encoding="utf-8") as f:
                    report = yaml.safe_load(f)
                for result in report.get("results", []):
                    # M1.4: shared definition, works on saved dicts
                    if reports_missing_packages(result) or missing_essential_commands(result):
                        packages_missing = True
                        break
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("reading last report for packages-missing failed: %s", e)
        if packages_missing and "install" not in skip_steps:
            print("Cluster packages not installed!")
            print("Showing installation guide...\n")
            step = "install"
        else:
            failed_steps = status.get("failed_steps", [])

            # Filter out skipped steps
            if skip_steps:
                failed_steps = [s for s in failed_steps if s not in skip_steps]
                print(f"Skipping: {', '.join(skip_steps)}\n")

            if not failed_steps:
                print("No failing steps found!")
                if skip_steps:
                    print(f"(after skipping: {', '.join(skip_steps)})")
                print("\nAll steps passed in the last run.")
                sys.exit(0)

            step = failed_steps[0]
            print(f"First failing step: {step}")
            if len(failed_steps) > 1:
                others = ", ".join(failed_steps[1:])
                print(f"Other failing steps: {others}")
                print(f"\nTo skip this and see next: --suggest --suggest-skip {step}")
            print()

    # Use dynamic guide for install step
    if step == "install":
        if _print_dynamic_install_guide_from_config(config_dir, args.local):
            sys.exit(0)
    print_suggestions(step, _rhel_major_from_config(config_dir))
    sys.exit(0)


def _action_list_steps(args, ctx):
    print_steps()
    sys.exit(0)


def _action_export_ansible(args, ctx):
    cluster_name = args.export_ansible[0]
    output_file = args.export_ansible[1] if len(args.export_ansible) > 1 else None
    success = export_ansible_vars(ctx.config_path, cluster_name, output_file)
    sys.exit(0 if success else 1)


def _action_fetch_sosreports(args, ctx):
    # Check what was provided: cluster name or node names
    fetch_args = args.fetch_sosreports
    auto_create = args.create_sosreports
    config_path = ctx.config_path

    if not fetch_args:
        # No arguments - use cluster from -C if provided
        if args.cluster:
            downloaded = fetch_sosreports(
                config_path, cluster_name=args.cluster, auto_create=auto_create
            )
        else:
            print("[ERROR] Please specify a cluster name or node names.")
            print("Usage: --fetch-sosreports CLUSTER")
            print("       --fetch-sosreports node1 node2 ...")
            print("       -C CLUSTER --fetch-sosreports")
            sys.exit(1)
    elif len(fetch_args) == 1:
        # Single argument - check if it's a cluster name or a node
        arg = fetch_args[0]
        # Load config to check if it's a cluster name
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
            # F14 (external audit 2026-12-16): None for an empty file -
            # degrade to 'not a cluster name', never an AttributeError
            if not isinstance(config, dict):
                config = {}
            clusters = config.get("clusters", {})
            if arg in clusters:
                downloaded = fetch_sosreports(
                    config_path, cluster_name=arg, auto_create=auto_create
                )
            else:
                # Treat as node name
                downloaded = fetch_sosreports(config_path, nodes=[arg], auto_create=auto_create)
        else:
            # No config, treat as node name
            downloaded = fetch_sosreports(config_path, nodes=[arg], auto_create=auto_create)
    else:
        # Multiple arguments - treat as node names
        downloaded = fetch_sosreports(config_path, nodes=fetch_args, auto_create=auto_create)

    sys.exit(0 if downloaded else 1)


def _action_collect_sosreports(args, ctx):
    seed_node = args.collect_sosreports

    downloaded = create_and_fetch_sosreports(
        seed_node=seed_node,
        output_dir=args.sosreport_dir,
        configure_extensions=args.configure_extensions,
        interactive=sys.stdin.isatty(),
    )
    sys.exit(0 if downloaded else 1)


def _action_show_config(args, ctx):
    # args.show_config is True (no argument) or a string (cluster/node name)
    cluster_or_node = None if args.show_config is True else args.show_config
    show_config(ctx.config_path, cluster_or_node, config_only=True)
    sys.exit(0)


def _action_delete_reports(args, ctx):
    delete_config(ctx.config_path)
    print("  Restarting health check...\n")
    # Single restart helper: temp-file cleanup (execv bypasses
    # atexit, E4) and correct -m re-entry (E8)
    from .lib.utils import restart_process_without_flags

    restart_process_without_flags()


def _action_try_rule(args, ctx):
    from .lib.try_rule import run_try_rule

    sys.exit(run_try_rule(args.try_rule, args.rule_input))


def _action_list_rules(args, ctx):
    rules_path = args.rules_path or ClusterHealthCheck.DEFAULT_RULES_PATH
    engine = RulesEngine(rules_path=rules_path)
    engine.load_rules()
    print("\n" + "=" * 63)
    print(" Available Health Check Rules")
    print("=" * 63)
    print(f"\nRules path: {rules_path}\n")
    print(f"{'Check ID':<30} {'Severity':<10} Description")
    print("-" * 63)
    for rule in engine.rules:
        print(f"{rule.check_id:<30} {rule.severity:<10} {rule.description[:40]}")
    print(f"\nTotal: {len(engine.rules)} rules")
    sys.exit(0)


def _action_describe(args, ctx):
    # In-tool documentation, pacemaker-style. Renders from the installed
    # rule YAMLs at runtime - the docs can never drift from the
    # installed version, and no network is used.
    from .lib.describe import run_describe

    rules_path = args.rules_path or ClusterHealthCheck.DEFAULT_RULES_PATH
    sys.exit(run_describe(args.describe, rules_path, args.dispatch_path))


# THE action table (M2-3, five-pillar review): first matching predicate
# runs its handler, in this order. Handlers exit themselves; the only
# continuing handler is the usage scan (it prepares the run). A new
# action added here is automatically exempt from the interactive
# startup - the fragile 14-clause whitelist is gone.
_ACTIONS = (
    (lambda a: a.update is not None, _action_update),
    (lambda a: a.report, _action_report),
    (lambda a: a.usage, _action_usage),
    (lambda a: a.guide, _action_guide),
    (lambda a: a.install, _action_install),
    (lambda a: a.suggest, _action_suggest),
    (lambda a: a.list_steps, _action_list_steps),
    (lambda a: a.export_ansible, _action_export_ansible),
    (lambda a: a.fetch_sosreports is not None, _action_fetch_sosreports),
    (lambda a: a.collect_sosreports, _action_collect_sosreports),
    (lambda a: a.show_config, _action_show_config),
    (lambda a: a.delete_reports, _action_delete_reports),
    (lambda a: a.try_rule, _action_try_rule),
    (lambda a: a.list_rules, _action_list_rules),
    (lambda a: a.describe is not None, _action_describe),
)


def _run_input(args) -> bool:
    """Any run-source argument: the run path is entered directly and the
    interactive startup is skipped."""
    return bool(
        args.hosts
        or args.hosts_file
        or args.sosreport_dir
        or args.cluster
        or args.local
        or args.access_only
        or args.force
    )


def main():
    parser = _build_parser()
    args = parser.parse_args()
    if args.rule_input and not args.try_rule:
        parser.error("--rule-input requires --try-rule")

    # Logging: diagnostics (rule loading, engine internals) go to stderr;
    # the pretty terminal output (banners, boxes, results) stays on
    # stdout. -v shows INFO diagnostics, -vv/-d/--debug shows DEBUG.
    if args.debug or args.verbose >= 2:
        log_level = logging.DEBUG
    elif args.verbose >= 1:
        log_level = logging.INFO
    else:
        log_level = logging.WARNING
    logging.basicConfig(
        level=log_level,
        stream=sys.stderr,
        format="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # Tolerate the common '--describe --update' typo: --describe is
    # read-only, so it wins - the --update flag is folded in as the
    # 'update' topic instead of silently running the upgrade action.
    if args.describe is not None and args.update is not None:
        if "update" not in args.describe:
            args.describe.append("update")
        args.update = None
        print("note: --describe documents - showing the update topic.")
        print("      To run the upgrade action: sap-hc --update\n")

    # Host-key policy for every SSH/SCP the tool performs (strict by
    # default; --trust-new-hosts opts into first-contact acceptance)
    from . import executor

    executor.set_trust_new_hosts(args.trust_new_hosts)

    # Dispatch the actions (order = the table)
    ctx = _MainCtx(args)
    for matches, handler in _ACTIONS:
        if matches(args):
            handler(args, ctx)

    # Passive update check - on the RUN path only (M5: doc-only actions
    # like --describe used to reach for the network on a TTY). Scheduled
    # mode never networks at all: deploying a version is a manual step.
    if args.cron:
        args.no_update_check = True
    if sys.stdin.isatty() and not args.no_update_check:
        check_for_updates(SCRIPT_DIR)

    # Interactive mode: no action matched and no run input - ask the user
    local_mode = args.local
    interactive_hosts = None

    if not _run_input(args):
        if args.cron:
            # A cron job must never hang on a prompt - refuse instead.
            print(
                "error: --cron is non-interactive - pass nodes, --hosts-file, "
                "--sosreport-dir, -C or -l on the command line",
                file=sys.stderr,
            )
            sys.exit(2)
        # Run interactive startup
        nodes, should_continue = interactive_startup(ctx.config_path)
        if not should_continue:
            sys.exit(0)

        if nodes == ["local"]:
            local_mode = True
        elif nodes:
            interactive_hosts = nodes

    # Handle hosts provided on command line or from interactive mode
    hosts_file = args.hosts_file
    hosts_to_use = args.hosts or interactive_hosts

    if hosts_to_use and not hosts_file:
        # Create temporary hosts file from command line or interactive
        # input (registered for cleanup, E4)
        from .lib.utils import write_temp_hosts_file

        hosts_file = write_temp_hosts_file(hosts_to_use)
        logger.debug("Created temp hosts file: %s", hosts_file)
        logger.debug("Hosts: %s", ", ".join(hosts_to_use))

    config_dir = ctx.config_dir

    # Create health check instance
    # PDF generation is enabled by default, can be disabled with --no-pdf
    generate_pdf = not args.no_pdf
    verbosity = args.verbose or 0
    if args.debug:
        verbosity = max(verbosity, 3)

    # Check upfront if PDF dependencies are available - inform user of missing packages
    if generate_pdf:
        from .report_generator import is_pdf_available

        if not is_pdf_available():
            # Check which PDF-related packages are missing
            pdf_packages = {
                "fpdf2": "fpdf",  # PDF generation library (import name differs)
            }
            # M2 (five-pillar review): the 'recommended' probe listed
            # PyYAML (a hard dependency, imported at module level -
            # cannot fail) and paramiko (never imported by the tool).
            # Only fpdf2 is genuinely optional-and-required-for-PDF, so
            # the always-empty missing_recommended branch is gone (S-10).
            missing_required = []
            for pkg_name, import_name in pdf_packages.items():
                try:
                    __import__(import_name)
                except ImportError:
                    missing_required.append(pkg_name)

            print("\n  [INFO] PDF report cannot be created - missing packages")
            print("  " + "-" * 50)
            if missing_required:
                print(f"    Required (for PDF):   {', '.join(missing_required)}")
            if missing_required:
                print(f"\n    Install with: pip install {' '.join(missing_required)}")
            print("  " + "-" * 50)
            generate_pdf = False

    # --reuse-config flag sets the env var so discover_access.py picks it up
    if args.reuse_config:
        os.environ["SAP_HA_CHECK_REUSE_CONFIG"] = "1"

    health_check = ClusterHealthCheck(
        config_dir=str(config_dir),
        sosreport_dir=args.sosreport_dir,
        hosts_file=hosts_file,
        workers=args.workers,
        rules_path=args.rules_path,
        dispatch_path=args.dispatch_path,
        verbosity=verbosity,
        ansible_group=args.group,
        cluster_name=args.cluster,
        local_mode=local_mode,
        strict_mode=args.strict,
        generate_pdf=generate_pdf,
        force_offline=args.offline,
        # F2 (external audit): no prompt may block --cron. The
        # multi-cluster instruction (2026-12-17) extends this: any
        # non-TTY run (CI/CD) is non-interactive - several clusters
        # without -C abort with exit 2 instead of a prompt.
        noninteractive=args.cron or not sys.stdin.isatty(),
    )

    # Temp-file cleanup (E4): write_temp_hosts_file registers every temp
    # hosts file; this deletes the registered files at the exit points
    # that return normally (atexit covers the rest).
    from .lib.utils import cleanup_temp_files

    try:
        if args.access_only:
            # Only run access discovery
            health_check.print_banner()
            success = health_check.step_access_discovery(force=args.force)
            cleanup_temp_files()
            sys.exit(0 if success else 1)

        # Run all checks
        exit_code = health_check.run_all_checks(force_rediscover=args.force, skip_steps=args.skip)

        if args.cron:
            # Scheduled mode: print the drift report and exit with the
            # run's code - no menu, no PDF viewer. The stdout above plus
            # this report is the complete cron output.
            from .lib.drift_report import print_changes_since_last_run

            print_changes_since_last_run(config_dir, health_check.last_report_yaml)
            cleanup_temp_files()
            sys.exit(exit_code)

        # If cluster is healthy (exit_code == 0), exit directly
        if exit_code == 0:
            # Auto-open PDF if generated
            if generate_pdf and health_check.last_pdf_file:
                _open_pdf_if_possible(health_check.last_pdf_file)
            print("\n  Goodbye!")
            cleanup_temp_files()
            sys.exit(0)

    except KeyboardInterrupt:
        cleanup_temp_files()
        print("\n\n[INTERRUPTED] Health check aborted by user.")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 - B3: keep the run's output readable
        cleanup_temp_files()
        print(f"\n[ERROR] Unexpected error during the run: {type(e).__name__}: {e}")
        print("  This is a bug in the tool - please report it with the output above.")
        sys.exit(1)

    # Interactive menu loop (only shown when there are issues)
    ctx = MenuContext()
    ctx.health_check = health_check
    ctx.config_dir = config_dir
    ctx.generate_pdf = generate_pdf
    ctx.verbose_pdf = verbosity >= 1
    ctx.skip_steps = args.skip
    ctx.exit_code = exit_code

    def _new_check(hosts_file):
        return ClusterHealthCheck(
            config_dir=str(config_dir),
            sosreport_dir=args.sosreport_dir,
            hosts_file=hosts_file,
            workers=args.workers,
            rules_path=args.rules_path,
            dispatch_path=args.dispatch_path,
            verbosity=verbosity,
            ansible_group=args.group,
            cluster_name=None,  # Force rediscovery
            local_mode=False,
            strict_mode=args.strict,
            generate_pdf=not args.no_pdf,
            force_offline=args.offline,
        )

    ctx.new_check = _new_check
    ctx.cleanup = cleanup_temp_files
    ctx.open_pdf = _open_pdf_if_possible

    try:
        exit_code = run_menu_loop(ctx)
        cleanup_temp_files()
        sys.exit(exit_code)
    except KeyboardInterrupt:
        cleanup_temp_files()
        print("\n\n[INTERRUPTED] Health check aborted by user.")
        sys.exit(130)


if __name__ == "__main__":
    main()
