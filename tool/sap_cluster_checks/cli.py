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
import itertools
import threading
from pathlib import Path
from datetime import datetime

from .lib.steps import (
    _adjust_severity_for_standby,
    _get_resource_agent_label,
    _post_phase_hook,
    _detect_phantom_stopped_resources,
    _extract_hana_resource_state,
    _gate_skip_message,
    _load_rules_engine,
    _post_config_phase1,
    _post_pacemaker_phase1,
    _post_sap_phase1,
    _post_sap_phase2,
    _run_rules_parallel,
    _run_step,
    run_all_checks,
    step_access_discovery,
    step_cluster_config_check,
    step_generate_report,
    step_pacemaker_check,
    step_sap_check,
)
from .lib.utils import Spinner
from .lib.compat import asdict
from .lib.cluster_config import extract_cluster_config
from .lib.next_steps import print_next_steps


import yaml

from .access.discover_access import AccessDiscovery
from .access.config_display import show_config, delete_config, export_ansible_vars
from .access.sosreport_ops import fetch_sosreports, create_and_fetch_sosreports
from .rules.engine import RulesEngine, CheckResult, CheckStatus, Severity, CheckDispatch, get_rhel_major
from .lib import (
    get_redhat_doc_urls,
    print_guide,
    print_steps,
    print_suggestions,
    interactive_startup,
    run_usage_scan,
    check_for_updates,
    ClusterReportData,
    REPORT_VERSION,
)
from .lib.config_extractor import ConfigExtractor
from .lib.install_status import InstallStatusMixin
from .lib.install_guide import InstallGuideMixin
from .lib.hana_status import HanaStatusMixin

SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_OUTPUT_DIR = Path.cwd() / "results"
ESSENTIAL_COMMANDS = ["pacemaker", "corosync", "pcs", "crm_mon"]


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

    def evaluate(self, name):
        """Evaluate a gate. Returns True if gate passes (check should run).

        Returns True for unknown gates (fail-open) to avoid silently skipping checks.
        """
        fn = self._gates.get(name)
        if fn is None:
            return True
        try:
            return bool(fn())
        except Exception:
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
        self.majority_makers = []  # Nodes that are majority makers (Scale-Out)
        self.last_pdf_file = None  # Track last generated PDF for auto-open
        self.last_report_yaml = None  # Track the report YAML (single render source)
        self._hana_resource_state = "unknown"  # running/partially_running/stopped/disabled/unmanaged/maintenance/absent
        self._hana_installed = False  # Whether HANA is installed on any node
        self._hana_db_status = {}  # HANA DB status and replication info
        self._detected_topology = None  # 'Scale-Up' or 'Scale-Out'
        self._detected_arch_type = None  # 'legacy' or 'angi' (from detect_arch_type)
        self._install_results = []  # CHK_HANA_INSTALLED results (for _gather_hana_db_status)
        self._hana_nodes = {}  # Nodes where HANA is installed (filtered node dict)
        self._standby_nodes = []  # Nodes in standby (from CHK_NODE_STATUS)

        # Load dispatch manifest
        self.dispatch = CheckDispatch()
        if not self.dispatch.load():
            print(
                "[ERROR] rules/check_dispatch.yaml not found. Re-clone from repository to restore."
            )
            sys.exit(1)

        # Gate registry for dispatch-driven execution.
        # Lambdas capture `self` and read fields at evaluation time (late binding),
        # so gate results reflect current state when _run_step evaluates them.
        self._gate_registry = GateRegistry()
        self._gate_registry.register(
            "hana_resource_running",
            lambda: self._hana_resource_state in ("running", "partially_running"),
        )
        self._gate_registry.register("hana_installed", lambda: self._hana_installed)
        self._gate_registry.register(
            "not_legacy_scaleup",
            lambda: not (
                self._detected_arch_type == "legacy" and self._detected_topology == "Scale-Up"
            ),
        )

    def _debug_print(self, message: str):
        """Print debug message if debug mode is enabled."""
        if self.debug:
            timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            print(f"  [DEBUG {timestamp}] {message}")

    def _get_rhel_major(self) -> int:
        """Get RHEL major version from discovered cluster config, default 9."""
        return get_rhel_major(self.access_config)

    def _extract_cluster_config(self, cluster_name: str = None) -> dict:
        """Delegates to cluster_config."""
        return extract_cluster_config(self, cluster_name)

    def _build_cluster_report_data(
        self, cluster_name: str = None, summary: dict = None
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
                for cname, cinfo in self.access_config.clusters.items():
                    nodes = cinfo.get("nodes", [])
                    if any(n in (self.access_config.nodes or {}) for n in nodes):
                        cluster_name = cname
                        break
                # Fallback: use most recently discovered cluster
                if cluster_name == "unknown":
                    latest = None
                    for cname, cinfo in self.access_config.clusters.items():
                        discovered_at = cinfo.get("discovered_at", "")
                        if latest is None or discovered_at > latest:
                            latest = discovered_at
                            cluster_name = cname

        # Get cluster configuration from access_config
        cluster_config = {}
        if self.access_config and hasattr(self.access_config, "clusters"):
            cluster_config = self.access_config.clusters.get(cluster_name, {})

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
            # Fallback if no check result - use clone-max from resource config
            clone_max = cluster_config.get("clone_max", 2)
            try:
                clone_max = int(clone_max) if clone_max else 2
            except (ValueError, TypeError):
                clone_max = 2
            if clone_max > 2:
                cluster_type = "Scale-Out"

        # Get data source info from rules engine
        data_source_info = {}
        if self.rules_engine:
            data_source_info = self.rules_engine.get_data_source_info()

        # Get resource configuration from cib.xml
        resource_config = {}
        majority_makers = list(self.majority_makers) if self.majority_makers else []
        if self.rules_engine:
            resource_config = self.rules_engine.get_cluster_resources_config()
            # Majority maker only exists in Scale-Out (clone-max >= 4)
            # Nodes with HANA exclusion constraints in Scale-Up are app servers, not majority makers
            if resource_config.get("available") and resource_config.get("majority_maker"):
                mm_node = resource_config["majority_maker"]
                if cluster_type == "Scale-Out":
                    if mm_node not in majority_makers:
                        majority_makers.append(mm_node)
                    self._debug_print(f"Scale-Out majority maker: {mm_node}")
                else:
                    self._debug_print(
                        f"Node {mm_node} has HANA exclusion constraints but cluster is {cluster_type} (app server, not majority maker)"
                    )

        # Build results list from check_results
        results_dict = [
            {
                "check_id": r.check_id,
                "node": r.node,
                "status": r.status.value,
                "severity": r.severity.value,
                "message": r.message,
                "description": r.description,
                "details": r.details if r.details else {},
            }
            for r in self.check_results
        ]

        # Compute summary if not provided
        if summary is None:
            total = len(self.check_results)
            passed = sum(1 for r in self.check_results if r.status == CheckStatus.PASSED)
            failed = sum(1 for r in self.check_results if r.status == CheckStatus.FAILED)
            skipped = sum(1 for r in self.check_results if r.status == CheckStatus.SKIPPED)
            errors = sum(1 for r in self.check_results if r.status == CheckStatus.ERROR)
            critical_failures = [
                r
                for r in self.check_results
                if r.status == CheckStatus.FAILED and r.severity == Severity.CRITICAL
            ]
            warnings = [
                r
                for r in self.check_results
                if r.status == CheckStatus.FAILED and r.severity == Severity.WARNING
            ]
            summary = {
                "total": total,
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "errors": errors,
                "critical_count": len(critical_failures),
                "warning_count": len(warnings),
            }

        # Get installation status
        install_status = None
        try:
            install_status = self.check_install_status()
        except Exception:
            pass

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
            # Metadata
            version=REPORT_VERSION,
            timestamp=datetime.now().isoformat(),
            # Data source
            data_source=data_source_info.get("description", "Unknown"),
            access_method=data_source_info.get("primary_method", "unknown"),
            used_cib_xml=data_source_info.get("used_cib_xml", False),
            cluster_running=cluster_running,
            hana_resource_state=self._hana_resource_state,
            hana_db_status=self._hana_db_status if self._hana_db_status else None,
            # Cluster info
            cluster_name=cluster_name,
            cluster_type=cluster_type,
            nodes=node_list,
            majority_makers=majority_makers,
            # OS/Software versions (from install_status or extracted config)
            rhel_version=(install_status.get("rhel_version") if install_status else None)
            or cluster_config.get("rhel_version"),
            pacemaker_version=(install_status.get("pacemaker_version") if install_status else None)
            or cluster_config.get("pacemaker_version"),
            resource_agent=self._get_resource_agent_label(),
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

    def _load_rules_engine(self):
        """Delegates to lib/steps.py."""
        return _load_rules_engine(self)

    def _run_rules_parallel(self, rules: list, nodes: dict) -> list:
        """Delegates to lib/steps.py."""
        return _run_rules_parallel(self, rules, nodes)

    # ------------------------------------------------------------------
    # Dispatch-driven step execution
    # ------------------------------------------------------------------

    def _run_step(self, step_name: str) -> bool:
        """Delegates to lib/steps.py."""
        return _run_step(self, step_name)

    def _get_resource_agent_label(self) -> str:
        """Delegates to lib/steps.py."""
        return _get_resource_agent_label(self)

    def _gate_skip_message(self, gate_name: str) -> str:
        """Delegates to lib/steps.py."""
        return _gate_skip_message(self, gate_name)

    def _post_phase_hook(self, step_name: str, phase: int, results: list, nodes: dict):
        """Delegates to lib/steps.py."""
        return _post_phase_hook(self, step_name, phase, results, nodes)

    def _post_config_phase1(self, results: list):
        """Delegates to lib/steps.py."""
        return _post_config_phase1(self, results)

    def _post_pacemaker_phase1(self, results: list):
        """Delegates to lib/steps.py."""
        return _post_pacemaker_phase1(self, results)

    def _post_sap_phase1(self, results: list, nodes: dict):
        """Delegates to lib/steps.py."""
        return _post_sap_phase1(self, results, nodes)

    def _post_sap_phase2(self, results: list):
        """Delegates to lib/steps.py."""
        return _post_sap_phase2(self, results)

    def _adjust_severity_for_standby(self):
        """Delegates to lib/steps.py."""
        return _adjust_severity_for_standby(self)

    def _detect_phantom_stopped_resources(self):
        """Delegates to lib/steps.py."""
        return _detect_phantom_stopped_resources(self)

    def _extract_hana_resource_state(self, results: list) -> str:
        """Delegates to lib/steps.py."""
        return _extract_hana_resource_state(self, results)

    # ------------------------------------------------------------------
    # Public step methods (thin wrappers around _run_step)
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

    def run_all_checks(self, force_rediscover: bool = False, skip_steps: list = None) -> int:
        """Delegates to lib/steps.py."""
        return run_all_checks(self, force_rediscover, skip_steps)

    def _print_next_steps(self, results: dict):
        """Delegates to next_steps."""
        return print_next_steps(self, results)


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
        except Exception:
            pass
    return 9


def main():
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
        "--cluster", "-C", help="Use saved cluster by name (from previous discovery)"
    )
    parser.add_argument("--config-dir", "-c", help="Directory to store configuration and reports (default: ./results)")

    # Actions
    parser.add_argument(
        "--access-only", "-a", action="store_true", help="Only run access discovery step"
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
        "--force", "-f", action="store_true", help="Force rediscovery (ignore existing config)"
    )
    parser.add_argument(
        "--reuse-config",
        action="store_true",
        help="Reuse existing cluster_access_config.yaml instead of fresh discovery "
        "(same as SAP_HA_CHECK_REUSE_CONFIG=1)",
    )

    # Performance
    parser.add_argument(
        "--workers", "-w", type=int, default=10, help="Number of parallel workers (default: 10)"
    )

    # Rules
    parser.add_argument(
        "--rules-path",
        "-r",
        help="Path to CHK_*.yaml rules directory (default: ./rules/health_checks)",
    )
    parser.add_argument(
        "--list-rules", "-L", action="store_true", help="List available health check rules and exit"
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
        "--no-update-check", action="store_true", help="Skip checking for software updates"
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
        "--list-steps", action="store_true", help="List all health check steps with descriptions"
    )

    # Usage/scan option
    parser.add_argument(
        "--usage",
        "-u",
        action="store_true",
        help="Scan current directory for sosreports, inventory files, and former results; interactive setup",
    )

    args = parser.parse_args()

    # --report: render the PDF from a saved analysis YAML and exit
    # (offline transfer - no cluster needed)
    if args.report:
        from .report_generator import generate_report_from_yaml

        try:
            out = generate_report_from_yaml(args.report)
        except (FileNotFoundError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"PDF report: {out}")
        sys.exit(0)

    # Host-key policy for every SSH/SCP the tool performs (strict by
    # default; --trust-new-hosts opts into first-contact acceptance)
    from . import executor

    executor.set_trust_new_hosts(args.trust_new_hosts)

    # Check for updates (skip only if explicitly disabled with --no-update-check)
    if sys.stdin.isatty() and not args.no_update_check:
        check_for_updates(SCRIPT_DIR)

    # Handle usage/scan action (-u)
    if args.usage:
        # Pass sosreport_dir and any CLI-provided hosts to avoid re-prompting
        result = run_usage_scan(base_dir=args.sosreport_dir, seed_hosts=args.hosts or None)
        if result is None:
            sys.exit(0)

        # Process the result and run health check
        if result["action"] == "local":
            args.local = True
        elif result["action"] == "hosts":
            # Create temp hosts file
            import tempfile

            with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as temp_file:
                for host in result["hosts"]:
                    temp_file.write(f"{host}\n")
            args.hosts_file = temp_file.name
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
                seed_node=seed_node, output_dir=output_dir, interactive=sys.stdin.isatty()
            )
            if downloaded:
                # Set sosreport_dir to where we downloaded them
                args.sosreport_dir = output_dir or str(Path.cwd() / "results" / "sosreports")
            else:
                print("  No SOSreports were collected.")
                sys.exit(1)
        # Continue to run the health check with the set arguments

    # Handle guide action
    if args.guide:
        _cfg_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR
        print_guide(_rhel_major_from_config(_cfg_dir))
        sys.exit(0)

    # Handle install guide shortcut (-i / --install)
    if args.install:
        # Try to use dynamic guide if we have access config
        config_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR
        config_path = config_dir / AccessDiscovery.CONFIG_FILE
        if config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    access_data = yaml.safe_load(f) or {}
                if access_data.get("nodes"):
                    # Create minimal health check instance for dynamic guide
                    hc = ClusterHealthCheck(config_dir=str(config_dir), local_mode=args.local)
                    hc.access_config = type("Config", (), {"nodes": access_data.get("nodes", {})})()
                    hc.print_dynamic_install_guide()
                    sys.exit(0)
            except Exception:
                pass
        # Fall back to static guide
        print_suggestions("install", _rhel_major_from_config(config_dir))
        sys.exit(0)

    # Handle suggest action
    if args.suggest:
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

            with open(status_file, "r", encoding="utf-8") as f:
                status = yaml.safe_load(f)

            # Check for package/command issues in the last report
            packages_missing = False
            # Find most recent report
            import glob

            reports = sorted(
                glob.glob(str(config_dir / "health_check_report_*.yaml")), reverse=True
            )
            if reports:
                try:
                    with open(reports[0], "r", encoding="utf-8") as f:
                        report = yaml.safe_load(f)
                    for result in report.get("results", []):
                        msg = result.get("message", "") or ""
                        if "package not found" in msg.lower() or (
                            "command '" in msg.lower() and "not found" in msg.lower()
                        ):
                            packages_missing = True
                            break
                except Exception:
                    pass

            if packages_missing and "install" not in skip_steps:
                print("Cluster packages not installed!")
                print("Showing installation guide...\n")
                step = "install"
            else:
                failed_steps = status.get("failed_steps", [])

                # Filter out skipped steps
                if skip_steps:
                    failed_steps = [s for s in failed_steps if s not in skip_steps]
                    if skip_steps:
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
            config_path = config_dir / AccessDiscovery.CONFIG_FILE
            if config_path.exists():
                try:
                    with open(config_path, "r", encoding="utf-8") as f:
                        access_data = yaml.safe_load(f) or {}
                    if access_data.get("nodes"):
                        hc = ClusterHealthCheck(config_dir=str(config_dir), local_mode=args.local)
                        hc.access_config = type(
                            "Config", (), {"nodes": access_data.get("nodes", {})}
                        )()
                        hc.print_dynamic_install_guide()
                        sys.exit(0)
                except Exception:
                    pass

        print_suggestions(step, _rhel_major_from_config(config_dir))
        sys.exit(0)

    # Handle list-steps action
    if args.list_steps:
        print_steps()
        sys.exit(0)

    # Determine config directory
    config_dir = Path(args.config_dir) if args.config_dir else DEFAULT_OUTPUT_DIR
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / AccessDiscovery.CONFIG_FILE

    # Handle export-ansible action (before interactive mode)
    if args.export_ansible:
        cluster_name = args.export_ansible[0]
        output_file = args.export_ansible[1] if len(args.export_ansible) > 1 else None
        success = export_ansible_vars(config_path, cluster_name, output_file)
        sys.exit(0 if success else 1)

    # Handle fetch-sosreports action
    if args.fetch_sosreports is not None:
        # Check what was provided: cluster name or node names
        fetch_args = args.fetch_sosreports
        auto_create = getattr(args, "create_sosreports", False)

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

    # Handle collect-sosreports action (new comprehensive workflow)
    if args.collect_sosreports:
        seed_node = args.collect_sosreports
        configure_ext = getattr(args, "configure_extensions", None)

        downloaded = create_and_fetch_sosreports(
            seed_node=seed_node,
            output_dir=args.sosreport_dir,
            configure_extensions=configure_ext,
            interactive=sys.stdin.isatty(),
        )
        sys.exit(0 if downloaded else 1)

    # Interactive mode: if no arguments provided, show intro and ask user
    local_mode = args.local
    interactive_hosts = None

    no_input_specified = (
        not args.hosts
        and not args.hosts_file
        and not args.sosreport_dir
        and not args.cluster
        and not args.local
        and not args.access_only
        and not args.show_config
        and not args.delete_reports
        and not args.list_rules
        and not args.force
        and not args.export_ansible
        and args.fetch_sosreports is None
    )

    if no_input_specified:
        # Run interactive startup
        nodes, should_continue = interactive_startup(config_path)
        if not should_continue:
            sys.exit(0)

        if nodes == ["local"]:
            local_mode = True
        elif nodes:
            interactive_hosts = nodes

    # Handle hosts provided on command line or from interactive mode
    hosts_file = args.hosts_file
    temp_hosts_file = None
    hosts_to_use = args.hosts or interactive_hosts

    if hosts_to_use and not hosts_file:
        # Create temporary hosts file from command line or interactive input
        import tempfile

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as temp_hosts_file:
            for host in hosts_to_use:
                temp_hosts_file.write(f"{host}\n")
        hosts_file = temp_hosts_file.name
        if args.debug:
            print(f"[DEBUG] Created temp hosts file: {hosts_file}")
            print(f"[DEBUG] Hosts: {', '.join(hosts_to_use)}")

    # Handle show-config action
    if args.show_config:
        # args.show_config is True (no argument) or a string (cluster/node name)
        cluster_or_node = None if args.show_config is True else args.show_config
        show_config(config_path, cluster_or_node, config_only=True)
        sys.exit(0)

    # Handle delete-config action
    if args.delete_reports:
        delete_config(config_path)
        print("  Restarting health check...\n")
        # Restart without -D flag to prevent loop
        new_argv = [arg for arg in sys.argv if arg not in ["-D", "--delete-reports"]]
        os.execv(sys.executable, [sys.executable] + new_argv)

    # Handle list-rules action
    if args.list_rules:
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
            recommended_packages = {
                "PyYAML": "yaml",  # YAML report serialization
                "paramiko": "paramiko",  # SSH access to cluster nodes
            }
            missing_required = []
            missing_recommended = []
            for pkg_name, import_name in pdf_packages.items():
                try:
                    __import__(import_name)
                except ImportError:
                    missing_required.append(pkg_name)
            for pkg_name, import_name in recommended_packages.items():
                try:
                    __import__(import_name)
                except ImportError:
                    missing_recommended.append(pkg_name)

            print("\n  [INFO] PDF report cannot be created - missing packages")
            print("  " + "-" * 50)
            if missing_required:
                print(f"    Required (for PDF):   {', '.join(missing_required)}")
            if missing_recommended:
                print(f"    Recommended:          {', '.join(missing_recommended)}")
            install_all = missing_required + missing_recommended
            if install_all:
                print(f"\n    Install with: pip install {' '.join(install_all)}")
            print("  " + "-" * 50)
            generate_pdf = False

    # --reuse-config flag sets the env var so discover_access.py picks it up
    if getattr(args, "reuse_config", False):
        os.environ["SAP_HA_CHECK_REUSE_CONFIG"] = "1"

    health_check = ClusterHealthCheck(
        config_dir=str(config_dir),
        sosreport_dir=args.sosreport_dir,
        hosts_file=hosts_file,
        workers=args.workers,
        rules_path=args.rules_path,
        verbosity=verbosity,
        ansible_group=args.group,
        cluster_name=args.cluster,
        local_mode=local_mode,
        strict_mode=args.strict,
        generate_pdf=generate_pdf,
        force_offline=args.offline,
    )

    def cleanup_temp_file():
        """Clean up temporary hosts file if created."""
        if temp_hosts_file:
            try:
                os.unlink(temp_hosts_file.name)
            except Exception:
                pass

    def show_interactive_menu():
        """Show interactive menu and return user choice."""
        print("\n" + "=" * 63)
        print(" What would you like to do next?")
        print("=" * 63)
        print("  [1] Show installation status (-i)  [default]")
        print("  [2] Rerun health check")
        print("  [3] Run on different hosts")
        print("  [4] Show configuration")
        if generate_pdf:
            print("  [5] Save PDF report (custom filename)")
        else:
            print("  (5) Save PDF report (requires fpdf2)")
        print("  [6] Show suggestions")
        print("  [7] Reset configuration (delete cached discovery)")
        if generate_pdf:
            print("  [q] Save PDF and quit")
        else:
            print("  [q] Quit")
        print("-" * 63)
        try:
            import select as _select

            sys.stdout.write("  Enter choice [1-7/q] (auto-quit in 20s): ")
            sys.stdout.flush()
            ready, _wlist, _xlist = _select.select([sys.stdin], [], [], 20)
            if ready:
                choice = sys.stdin.readline().strip().lower()
                return choice if choice else "1"  # Default to installation status
            if generate_pdf:
                print("\n  No response, saving PDF and exiting.")
            else:
                print("\n  No response, exiting.")
            return "q"
        except (EOFError, KeyboardInterrupt):
            return "q"

    try:
        if args.access_only:
            # Only run access discovery
            health_check.print_banner()
            success = health_check.step_access_discovery(force=args.force)
            cleanup_temp_file()
            sys.exit(0 if success else 1)
        else:
            # Run all checks
            exit_code = health_check.run_all_checks(
                force_rediscover=args.force, skip_steps=args.skip
            )

            # If cluster is healthy (exit_code == 0), exit directly
            if exit_code == 0:
                # Auto-open PDF if generated
                if generate_pdf and health_check.last_pdf_file:
                    import subprocess
                    import platform

                    try:
                        system = platform.system()
                        if system == "Linux":
                            subprocess.Popen(  # pylint: disable=consider-using-with
                                ["xdg-open", str(health_check.last_pdf_file)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        elif system == "Darwin":  # macOS
                            subprocess.Popen(  # pylint: disable=consider-using-with
                                ["open", str(health_check.last_pdf_file)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        elif system == "Windows":
                            os.startfile(  # pylint: disable=no-member
                                str(health_check.last_pdf_file)
                            )
                        print("  Opening PDF...")
                    except Exception:
                        pass  # Silently ignore if can't open
                print("\n  Goodbye!")
                cleanup_temp_file()
                sys.exit(0)

            # Interactive menu loop (only shown when there are issues)
            while True:
                choice = show_interactive_menu()

                if choice in ("1", "i"):
                    # Show installation status
                    health_check.print_dynamic_install_guide()
                elif choice in ("2", "r"):
                    # Rerun health check
                    print("\n" + "=" * 63)
                    print(" Rerunning health check...")
                    print("=" * 63)
                    exit_code = health_check.run_all_checks(
                        force_rediscover=False, skip_steps=args.skip
                    )
                elif choice in ("3", "h"):
                    # Run on different hosts
                    try:
                        new_hosts = input("  Enter hostnames (space-separated): ").strip()
                        if new_hosts:
                            host_list = new_hosts.split()
                            print(f"\n  Running health check on: {', '.join(host_list)}")
                            print("=" * 63)

                            # Create temporary hosts file
                            import tempfile

                            with tempfile.NamedTemporaryFile(
                                mode="w", suffix=".txt", delete=False
                            ) as tmp:
                                tmp.write("\n".join(host_list))
                                tmp_hosts_path = tmp.name

                            try:
                                # Create new health check instance with new hosts
                                new_health_check = ClusterHealthCheck(
                                    config_dir=str(config_dir),
                                    sosreport_dir=args.sosreport_dir,
                                    hosts_file=tmp_hosts_path,
                                    workers=args.workers,
                                    rules_path=args.rules_path,
                                    verbosity=verbosity,
                                    ansible_group=args.group,
                                    cluster_name=None,  # Force rediscovery
                                    local_mode=False,
                                    strict_mode=args.strict,
                                    generate_pdf=not args.no_pdf,
                                )
                                # Run health check with force rediscovery
                                exit_code = new_health_check.run_all_checks(
                                    force_rediscover=True, skip_steps=args.skip
                                )
                                # Update reference for subsequent menu options
                                health_check = new_health_check
                            finally:
                                # Clean up temp file
                                try:
                                    os.unlink(tmp_hosts_path)
                                except Exception:
                                    pass
                    except (EOFError, KeyboardInterrupt):
                        print("\n  Cancelled.")
                elif choice in ("4", "c"):
                    # Show configuration (show_config imported at module level)
                    show_config(health_check.config_dir / "cluster_access_config.yaml")
                elif choice in ("5", "p"):
                    # Save PDF report with custom filename
                    if not generate_pdf:
                        print("\n  [INFO] PDF reports not available (fpdf2 not installed)")
                        continue
                    if not health_check.check_results:
                        print(
                            "\n  [WARN] No health check results available. Run a health check first."
                        )
                        continue
                    try:
                        # Get cluster name for default filename
                        cluster_name = "(unknown)"
                        if health_check.access_config and health_check.access_config.clusters:
                            for cname in health_check.access_config.clusters.keys():
                                if cname != "(unknown)":
                                    cluster_name = cname
                                    break
                        cluster_name_safe = re.sub(r"[^\w\-]", "_", cluster_name)

                        # Default filename
                        pdf_timestamp = datetime.now().strftime("%Y%m%d")
                        pdf_time = datetime.now().strftime("%H%M")
                        default_name = f"{pdf_timestamp}_health_check_report_{cluster_name_safe}_{pdf_time}.pdf"

                        print(f"\n  Default filename: {default_name}")
                        custom_name = input(
                            "  Enter filename (or press Enter for default): "
                        ).strip()

                        if custom_name:
                            # Ensure .pdf extension
                            if not custom_name.lower().endswith(".pdf"):
                                custom_name += ".pdf"
                            pdf_file = health_check.config_dir / custom_name
                        else:
                            pdf_file = health_check.config_dir / default_name

                        # Generate PDF using unified data model
                        from .report_generator import generate_health_check_report

                        # Use unified data model for PDF generation
                        # pylint: disable-next=protected-access
                        report_data = health_check._build_cluster_report_data()

                        generate_health_check_report(
                            report_data.get_results_list(),
                            report_data.get_summary_dict(),
                            report_data.to_cluster_info(),
                            str(pdf_file),
                            report_data.get_install_status() or None,
                            verbose=verbosity >= 1,
                        )
                        print(f"\n  PDF report saved: {pdf_file}")
                        print("  Goodbye!")
                        break

                    except ImportError:
                        print("\n  [ERROR] PDF generation requires fpdf2")
                        print("         Install with: pip install fpdf2")
                        print("         Or run with --no-pdf to skip PDF generation")
                    except (EOFError, KeyboardInterrupt):
                        print("\n  Cancelled.")
                    except Exception as e:
                        print(f"\n  [ERROR] PDF generation failed: {e}")
                elif choice in ("6", "s"):
                    # Show suggestions
                    print("\n  Available suggestion topics:")
                    print("    [1] install   - Full installation guide")
                    print("    [2] access    - Access discovery help")
                    print("    [3] config    - Cluster configuration")
                    print("    [4] pacemaker - Pacemaker/Corosync")
                    print("    [5] sap       - SAP HANA configuration")
                    print("    [a] all       - Show all suggestions")
                    print("    [q] back      - Return to main menu")
                    try:
                        topic = input("\n  Select topic: ").strip().lower()
                        topic_map = {
                            "1": "install",
                            "2": "access",
                            "3": "config",
                            "4": "pacemaker",
                            "5": "sap",
                        }
                        _rhel = health_check._get_rhel_major()  # pylint: disable=protected-access
                        if topic in topic_map:
                            print_suggestions(topic_map[topic], _rhel)
                        elif topic in ["install", "access", "config", "pacemaker", "sap"]:
                            print_suggestions(topic, _rhel)
                        elif topic in ("a", "all"):
                            for t in ["install", "access", "config", "pacemaker", "sap"]:
                                print_suggestions(t, _rhel)
                        elif topic in ("q", "back", ""):
                            pass  # Return to main menu
                        else:
                            print(f"  Unknown topic: {topic}")
                    except (EOFError, KeyboardInterrupt):
                        pass
                elif choice in ("7", "d"):
                    # Reset/delete configuration
                    config_file = health_check.config_dir / "cluster_access_config.yaml"
                    if config_file.exists():
                        try:
                            confirm = (
                                input(
                                    "  Delete saved configuration? This will force fresh discovery. [y/N]: "
                                )
                                .strip()
                                .lower()
                            )
                            if confirm in ("y", "yes"):
                                config_file.unlink()
                                print("  Configuration deleted.")
                                print("\n  To rediscover, run:")
                                print("    ./sap_cluster_checks.py <hostname>")
                                print("    ./sap_cluster_checks.py -s sosreports/")
                            else:
                                print("  Cancelled.")
                        except (EOFError, KeyboardInterrupt):
                            print("\n  Cancelled.")
                    else:
                        print("  No configuration file found.")
                elif choice in ("q", "quit", "exit"):
                    # Save PDF before quitting (if available)
                    if generate_pdf and health_check.check_results:
                        try:
                            # Get cluster name for filename
                            cluster_name = "(unknown)"
                            if health_check.access_config and health_check.access_config.clusters:
                                for cname in health_check.access_config.clusters.keys():
                                    if cname != "(unknown)":
                                        cluster_name = cname
                                        break
                            cluster_name_safe = re.sub(r"[^\w\-]", "_", cluster_name)

                            # Generate filename
                            pdf_timestamp = datetime.now().strftime("%Y%m%d")
                            pdf_time = datetime.now().strftime("%H%M")
                            pdf_file = (
                                health_check.config_dir
                                / f"{pdf_timestamp}_health_check_report_{cluster_name_safe}_{pdf_time}.pdf"
                            )

                            # Generate PDF
                            from .report_generator import generate_health_check_report

                            # pylint: disable-next=protected-access
                            report_data = health_check._build_cluster_report_data()
                            generate_health_check_report(
                                report_data.get_results_list(),
                                report_data.get_summary_dict(),
                                report_data.to_cluster_info(),
                                str(pdf_file),
                                report_data.get_install_status() or None,
                                verbose=verbosity >= 1,
                            )
                            print(f"\n  PDF report saved: {pdf_file}")

                            # Open PDF with default viewer
                            import subprocess
                            import platform

                            try:
                                system = platform.system()
                                if system == "Linux":
                                    subprocess.Popen(  # pylint: disable=consider-using-with
                                        ["xdg-open", str(pdf_file)],
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                    )
                                elif system == "Darwin":  # macOS
                                    subprocess.Popen(  # pylint: disable=consider-using-with
                                        ["open", str(pdf_file)],
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                    )
                                elif system == "Windows":
                                    os.startfile(str(pdf_file))  # pylint: disable=no-member
                                print("  Opening PDF...")
                            except Exception:
                                pass  # Silently ignore if can't open
                        except Exception as e:
                            print(f"\n  [WARN] Could not save PDF: {e}")
                    print("  Goodbye!")
                    break
                else:
                    print(f"  Invalid choice: {choice}")

            cleanup_temp_file()
            sys.exit(exit_code)

    except KeyboardInterrupt:
        cleanup_temp_file()
        print("\n\n[INTERRUPTED] Health check aborted by user.")
        sys.exit(130)


if __name__ == "__main__":
    main()
