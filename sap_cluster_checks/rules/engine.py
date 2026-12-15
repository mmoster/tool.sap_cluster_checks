"""
Rules Engine for SAP Pacemaker Cluster Health Check

Loads and executes health check rules from YAML files.
Supports both live command execution and SOSreport parsing.

Public facade: RulesEngine plus the re-exported data model
(CheckStatus, Severity, CheckResult, RuleDefinition,
get_rhel_major) from models.py. The implementation lives in focused
mixins - loading (loader.py), sosreport machinery (sosreport.py),
per-node execution (execution.py), scope aggregation (scopes.py), and
the custom_check handlers (handlers/) - each readable on its own;
see STATUS.md's architecture map.
"""

import logging
import threading
from pathlib import Path
from typing import List, Dict, Optional, Any, Tuple, Set


from ..lib import CIBParser


# Re-exported for every existing importer: the data model moved to
# models.py (cycle-free import base for the mixin modules)
from .execution import ExecutionMixin
from .handlers.clone_max import CloneMaxMixin
from .handlers.detection import DetectionMixin
from .handlers.hadr import HadrMixin
from .loader import RulesLoadingMixin
from .scopes import ScopesMixin
from .sosreport import SosreportMixin
from .models import (  # noqa: F401  (re-export)
    CheckResult,
    CheckStatus,
    RuleDefinition,
    Severity,
    get_rhel_major,
)

logger = logging.getLogger(__name__)


class RulesEngine(
    RulesLoadingMixin,
    SosreportMixin,
    ExecutionMixin,
    ScopesMixin,
    DetectionMixin,
    CloneMaxMixin,
    HadrMixin,
):
    """Engine for loading and executing health check rules."""

    DEFAULT_RULES_PATH = str(Path(__file__).parent / "health_checks")
    CMD_TIMEOUT = 15  # Reduced from 30 to avoid long waits
    MAX_WORKERS = 5
    CIB_PATH = "/var/lib/pacemaker/cib/cib.xml"

    def __init__(
        self,
        rules_path: str = None,
        access_config: dict = None,
        strict_mode: bool = False,
    ):
        self.rules_path = Path(rules_path) if rules_path else Path(self.DEFAULT_RULES_PATH)
        self.access_config = access_config or {}
        self.rules: List[RuleDefinition] = []
        self.results: List[CheckResult] = []
        self.strict_mode = strict_mode
        # Track cluster running state and cib.xml availability per node
        self._cluster_running: Dict[str, bool] = {}
        self._cib_available: Dict[str, bool] = {}
        # Track data source information
        self._access_methods_used: Dict[
            str, str
        ] = {}  # node -> method (ssh, sosreport, local, ansible)
        self._used_cib_xml: bool = False  # True if sos_cmd with cib.xml was used
        # Nodes that mixed live and archive data for different checks
        self._mixed_fallback_nodes: set = set()
        self._methods_lock = threading.Lock()
        # Per-thread flag: the current _run_check_on_node call used the
        # live-to-archive fallback (workers run one call per thread)
        self._tl = threading.local()
        # Track HANA resource state (running/stopped/disabled/unmanaged/absent/unknown)
        self._hana_resource_state: str = "unknown"
        # Detected cluster topology (Scale-Up / Scale-Out)
        self._detected_topology: Optional[str] = None
        # Detected SAP workloads (sap_hana and/or sap_app) - a SET, not
        # an enum: cost-optimized S/4HANA clusters manage HANA system
        # replication AND ASCS/ERS in one cluster (sap_workloads module)
        self._detected_workloads: Set[str] = set()
        # Nodes confirmed to not have HANA (from CHK_HANA_INSTALLED)
        self._non_hana_nodes: set = set()
        # Nodes in standby (from CHK_NODE_STATUS)
        self._standby_nodes: set = set()
        # P3: cached CIB resource summary - none until first successful
        # parse; invalidated on rerun and on access-config changes
        self._resources_config_cache: Optional[Dict[str, Any]] = None
        # P1: cached preflight availability probes, keyed
        # (node, method, user, command); cleared on rerun (reset_run_state)
        self._command_probe_cache: Dict[Tuple, bool] = {}

    def set_access_config(self, access_config: dict):
        """Refresh the access snapshot AND invalidate the resource cache.

        Called by load_rules_engine when an interactive-menu rerun
        reuses the engine: the fresh discovery may see new sosreport
        paths, so the cached CIB summary belongs to the old world
        (review round 2, C14/P3).
        """
        self.access_config = access_config or {}
        self._resources_config_cache = None

    def reset_run_state(self):
        """Clear all per-run state for a fresh analysis on this instance.

        Called by ClusterHealthCheck.reset_run_state when the interactive
        menu reruns the checks on the same engine (review round 2, C14):
        results, node-state detections and data-source provenance from
        the previous run must not leak into the next report. Loaded
        rules and access config stay - reloading them would only
        re-read the same files.
        """
        self.results = []
        self._cluster_running = {}
        self._cib_available = {}
        self._access_methods_used = {}
        self._used_cib_xml = False
        self._mixed_fallback_nodes = set()
        self._hana_resource_state = "unknown"
        self._detected_topology = None
        self._non_hana_nodes = set()
        self._standby_nodes = set()
        self._resources_config_cache = None
        self._command_probe_cache = {}
        self._detected_workloads = set()

    def set_hana_resource_state(self, state: str):
        """Set the HANA resource state detected by CHK_RESOURCE_STATUS."""
        self._hana_resource_state = state

    # Deterministic preference for _record_method under parallel rules: the
    # most live method a node used wins, regardless of write order.
    _METHOD_PRIORITY = {"local": 3, "ssh": 2, "ansible": 1, "sosreport": 0}

    def _record_method(self, node: str, method: str) -> None:
        """Record the access method used for a node (thread-safe).

        Rules run in parallel and a node may go live for one check and fall
        back to its SOSreport for another. The recorded method is always the
        highest-priority (most live) method seen for the node, so the
        data-source summary is deterministic regardless of write order. A
        node that mixed live and archive data is tracked in
        _mixed_fallback_nodes and disclosed in the summary description.
        """
        with self._methods_lock:
            current = self._access_methods_used.get(node)
            if current is None or self._METHOD_PRIORITY.get(method, 0) >= self._METHOD_PRIORITY.get(
                current, 0
            ):
                self._access_methods_used[node] = method
            if current is not None and current != method and "sosreport" in (current, method):
                self._mixed_fallback_nodes.add(node)

    def get_hana_resource_state(self) -> str:
        """Get the detected HANA resource state."""
        return self._hana_resource_state

    def set_detected_topology(self, topology: str):
        """Set the detected cluster topology (e.g. 'Scale-Up', 'Scale-Out')."""
        self._detected_topology = topology

    def get_detected_topology(self) -> Optional[str]:
        """Get the detected cluster topology, or None if not yet determined."""
        return self._detected_topology

    def set_detected_workloads(self, workloads) -> None:
        """Set the detected SAP workloads (sap_hana and/or sap_app).

        A SET (see sap_cluster_checks.lib.sap_workloads): cost-optimized
        S/4HANA clusters carry both. Used by rules' workload_filter the
        same way topology is used by topology_filter.
        """
        self._detected_workloads = set(workloads or ())

    def get_detected_workloads(self):
        """Get the detected SAP workloads (empty set if not yet determined)."""
        return set(self._detected_workloads)

    def set_non_hana_nodes(self, nodes: set):
        """Set nodes confirmed to not have HANA (from CHK_HANA_INSTALLED)."""
        self._non_hana_nodes = nodes

    def set_standby_nodes(self, nodes: set):
        """Set nodes in standby (from CHK_NODE_STATUS)."""
        self._standby_nodes = nodes

    def get_summary(self) -> Dict[str, Any]:
        """Summarize check results into counts and failure lists.

        'failed' shares the report's ONE definition (review round 2,
        C28): a FAILED status with WARNING or INFO severity is a
        warning finding, not a failure - the executive summary used
        to count every FAILED and contradicted the report's own
        Failed Checks section.
        """
        from ..lib.cluster_report import is_warning_finding_severity

        total = len(self.results)
        passed = sum(1 for r in self.results if r.status == CheckStatus.PASSED)
        failed = sum(
            1
            for r in self.results
            if r.status == CheckStatus.FAILED and not is_warning_finding_severity(r.severity)
        )
        skipped = sum(1 for r in self.results if r.status == CheckStatus.SKIPPED)
        errors = sum(1 for r in self.results if r.status == CheckStatus.ERROR)
        critical_failures = [
            r
            for r in self.results
            if r.status == CheckStatus.FAILED and r.severity == Severity.CRITICAL
        ]
        warnings = [
            r
            for r in self.results
            if r.status == CheckStatus.FAILED and r.severity in (Severity.WARNING, Severity.INFO)
        ]
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "errors": errors,
            "critical_failures": critical_failures,
            "warnings": warnings,
        }

    def get_data_source_info(self) -> Dict[str, Any]:
        """Get summary of data sources used for checks.

        Returns dict with:
        - access_methods: dict of node -> method used
        - primary_method: most common access method
        - used_cib_xml: whether cib.xml was parsed (cluster not running)
        - description: human-readable description of data source
        """
        methods = self._access_methods_used
        if not methods:
            return {
                "access_methods": {},
                "primary_method": "unknown",
                "used_cib_xml": False,
                "description": "No data collected",
            }

        # Find most common method
        method_counts: Dict[str, int] = {}
        for method in methods.values():
            method_counts[method] = method_counts.get(method, 0) + 1
        primary_method = max(method_counts, key=method_counts.get)

        # Build description
        if primary_method == "sosreport":
            if self._used_cib_xml:
                description = "SOSreport analysis (cluster was stopped - using cib.xml)"
            else:
                description = "SOSreport analysis (offline data)"
        elif primary_method == "ssh":
            description = "Live cluster via SSH"
        elif primary_method == "local":
            description = "Local execution on cluster node"
        elif primary_method == "ansible":
            description = "Live cluster via Ansible"
        else:
            description = f"Data source: {primary_method}"

        # Disclose mixed sources: some checks on live nodes fell back to
        # SOSreport data (per-result messages say which ones).
        if self._mixed_fallback_nodes and primary_method != "sosreport":
            description += (
                f" (mixed: {len(self._mixed_fallback_nodes)} node(s) "
                "used SOSreport fallback for some checks)"
            )

        return {
            "access_methods": methods,
            "primary_method": primary_method,
            "used_cib_xml": self._used_cib_xml,
            "description": description,
        }

    def get_cluster_resources_config(self) -> Dict[str, Any]:
        """Extract cluster resource configuration for the report.

        Uses the unified CIBParser library to parse cib.xml from either:
        - SOSreport directory
        - Live system (if cluster stopped but cib.xml exists)

        P3 (review round 2): the result is cached for the run - every
        caller (report builder, steps, per-rule hana_nodes_only paths)
        used to re-run 6-7 'pcs -f cib' subprocesses for the SAME cib
        (~25 subprocesses per run). Failures ('available': False) stay
        uncached so a cib appearing later is still picked up; the cache
        is invalidated by reset_run_state (rerun) and set_access_config.
        """
        if self._resources_config_cache is not None:
            return self._resources_config_cache

        # Find cib.xml from sosreport or live system
        nodes = self.access_config.get("nodes", {})
        parser = None

        # Try SOSreport paths first
        for _node_name, node_info in nodes.items():
            sos_path = node_info.get("sosreport_path")
            if sos_path:
                parser = CIBParser.from_sosreport(sos_path)
                if parser and parser.is_available():
                    break
                parser = None

        # Fall back to live system cib.xml
        if not parser:
            parser = CIBParser.from_live_system()

        if not parser or not parser.is_available():
            return {"available": False}

        # Use unified parser to get report summary
        summary = parser.get_report_summary()
        if summary.get("available"):
            self._resources_config_cache = summary
        return summary
