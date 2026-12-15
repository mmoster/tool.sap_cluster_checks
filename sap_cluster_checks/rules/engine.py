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
import re
import threading
from pathlib import Path
from typing import List, Dict, Optional, Any, Tuple, Set


from ..lib import CIBParser


# Re-exported for every existing importer: the data model moved to
# models.py (cycle-free import base for the mixin modules)
from .execution import ExecutionMixin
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

    def _handle_detection_check(self, rule: RuleDefinition, parsed: Dict, node: str) -> CheckResult:
        """Handle detection-type checks that gather information rather than validate."""
        if rule.check_id == "CHK_CLUSTER_TYPE":
            return self._detect_cluster_type(rule, parsed, node)

        # Default: return parsed data as info
        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.PASSED,
            severity=Severity.INFO,
            message="Detection completed",
            details={"parsed": parsed},
            node=node,
        )

    def _detect_cluster_type(self, rule: RuleDefinition, parsed: Dict, node: str) -> CheckResult:
        """Detect SAP HANA HA cluster configuration type.

        Configuration types:
        - Scale-Up: 2 HANA instances (1 per site), clone-max=2
        - Scale-Out: 4+ HANA instances (2+ per site), clone-max>2

        IMPORTANT: SAPHanaController can be used for BOTH Scale-Up and Scale-Out.
        The definitive indicator is clone-max value, NOT the resource agent type.
        hdbnsutil -sr_state validates actual HANA topology (2+ hosts per site = Scale-Out).

        Majority maker vs. quorum device:
        - Majority maker: extra Pacemaker node without HANA (Scale-Out only)
        - Quorum device (qdevice/qnetd): Corosync-level vote (any topology)
        Both are valid tie-breaker strategies; they are independent and can coexist.
        """
        # Extract parsed values
        node_count_str = parsed.get("node_count")
        saphana_resource = parsed.get("saphana_resource")  # SAPHana_* = older Scale-Up
        saphana_controller = parsed.get("saphana_controller")  # SAPHanaController_* = can be either
        majority_maker = parsed.get("majority_maker")
        majority_maker_node = parsed.get("majority_maker_node")  # Actual node name
        qdevice = parsed.get("qdevice")  # Quorum device (independent of MM)
        clone_max_str = parsed.get("clone_max")

        # hdbnsutil -sr_state output for Scale-Out validation
        site_hosts_count_str = parsed.get("site_hosts_count")  # Number of hosts per site
        sidadm_user = parsed.get("sidadm_user")
        hdbnsutil_failed = parsed.get("hdbnsutil_failed")

        # Count nodes
        try:
            node_count = int(node_count_str) if node_count_str else 0
        except (ValueError, TypeError):
            node_count = 0

        # Get clone-max value (number of HANA nodes)
        try:
            clone_max = int(clone_max_str) if clone_max_str else 2
        except (ValueError, TypeError):
            clone_max = 2  # Default to Scale-Up assumption

        # Detect based on resource presence
        has_saphana = saphana_resource is not None
        has_controller = saphana_controller is not None
        has_topology = parsed.get("saphana_topology") is not None
        has_hana_resource = has_saphana or has_controller or has_topology
        has_qdevice = qdevice is not None
        # Detect if location constraints exclude a node from HANA resources
        # This could indicate a majority maker (Scale-Out) OR an app server (Scale-Up)
        has_constraint_excluded_node = (
            majority_maker is not None and majority_maker != "none"
        ) or (majority_maker_node is not None and majority_maker_node != "none")

        # Validate Scale-Out using hdbnsutil -sr_state
        # True Scale-Out has multiple hosts per site (site_hosts_count > 1)
        hdbnsutil_confirms_scaleout = False
        hdbnsutil_host_count = 0
        if site_hosts_count_str:
            try:
                hdbnsutil_host_count = int(site_hosts_count_str)
                hdbnsutil_confirms_scaleout = hdbnsutil_host_count >= 2
            except (ValueError, TypeError):
                hdbnsutil_host_count = 0

        # SAP HANA Scale-Out architecture:
        #   - At least 2 HANA instances per site (minimum 4 total = clone-max >= 4)
        #   - Typically has a majority maker node (tie-breaker) OR a quorum device
        #   - Majority maker has constraints excluding SAPHanaTopology + SAPHanaController
        #
        # SAP HANA Scale-Up architecture:
        #   - Exactly 1 HANA instance per site (clone-max = 2)
        #   - May have additional app server nodes in the cluster
        #   - App servers may have HANA exclusion constraints (NOT majority makers)
        #   - May optionally use a quorum device
        #
        # Key rule: Majority maker ONLY exists in Scale-Out (clone-max >= 4)
        # Quorum device can exist in ANY topology (Scale-Up or Scale-Out)
        is_scale_out = clone_max >= 4
        has_majority_maker = is_scale_out and has_constraint_excluded_node

        cluster_type = "Unknown"
        details = {
            "node_count": node_count,
            "clone_max": clone_max,
            "has_saphana_resource": has_saphana,
            "has_saphana_controller": has_controller,
            "has_majority_maker": has_majority_maker,
            "majority_maker_node": majority_maker_node if has_majority_maker else None,
            "has_qdevice": has_qdevice,
            "hdbnsutil_host_count": hdbnsutil_host_count,
            "hdbnsutil_confirms_scaleout": hdbnsutil_confirms_scaleout,
            "sidadm_user": sidadm_user,
            "parsed": parsed,
        }

        # Decision tree:
        # 1. HANA resources + clone-max -> definitive type (clone-max >= 4 = Scale-Out, < 4 = Scale-Up)
        # 2. No HANA resources + hdbnsutil data -> inferred type from HANA topology
        # 3. No HANA resources + no hdbnsutil -> Unknown
        # 4. node_count is informational, not required for type detection
        if not has_hana_resource:
            if node_count == 0:
                cluster_type = "Not detected"
                message = "Could not detect cluster configuration (no HANA resources found)"
            elif node_count == 1:
                cluster_type = "Single Node"
                message = "Single node configuration (no HA)"
            elif hdbnsutil_host_count >= 2:
                cluster_type = "Scale-Out"
                details["inferred_from_hana_topology"] = True
                message = (
                    f"Scale-Out configuration inferred from HANA topology "
                    f"({hdbnsutil_host_count} hosts per site, {node_count} cluster nodes) "
                    f"- no SAPHana/SAPHanaController CIB resources found"
                )
            elif hdbnsutil_host_count == 1:
                # hdbnsutil from a standby secondary sees only itself; the
                # glob_topology CIB attribute corrects a false Scale-Up read
                sr_topology_attr = parsed.get("sr_topology_attr")
                if sr_topology_attr and sr_topology_attr.lower() == "scaleout":
                    cluster_type = "Scale-Out"
                    details["inferred_from_hana_topology"] = True
                    message = (
                        f"Scale-Out configuration (hana glob_topology attribute: "
                        f"{sr_topology_attr}, {node_count} cluster nodes) "
                        f"- no SAPHana/SAPHanaController CIB resources found"
                    )
                else:
                    cluster_type = "Scale-Up"
                    details["inferred_from_hana_topology"] = True
                    message = (
                        f"Scale-Up configuration inferred from HANA topology "
                        f"({node_count} cluster nodes) "
                        f"- no SAPHana/SAPHanaController CIB resources found"
                    )
            else:
                # hdbnsutil gave nothing (e.g. all secondaries in standby);
                # the SAPHanaTopology RA's glob_topology CIB attribute is
                # independent of node states and still identifies scale-out
                sr_topology_attr = parsed.get("sr_topology_attr")
                if sr_topology_attr and sr_topology_attr.lower() == "scaleout":
                    cluster_type = "Scale-Out"
                    details["inferred_from_hana_topology"] = True
                    message = (
                        f"Scale-Out configuration (hana glob_topology attribute: "
                        f"{sr_topology_attr}, {node_count} cluster nodes) "
                        f"- no SAPHana/SAPHanaController CIB resources found"
                    )
                else:
                    cluster_type = "Unknown"
                    message = (
                        f"Cluster detected ({node_count} nodes) but no SAP HANA resources found"
                    )
        elif is_scale_out:
            # Scale-Out: clone-max >= 4 (at least 2 HANA instances per site)
            cluster_type = "Scale-Out"
            hana_nodes = clone_max

            if has_majority_maker:
                mm_info = f" [{majority_maker_node}]" if majority_maker_node else ""
                base_message = (
                    f"Scale-Out configuration ({hana_nodes} HANA nodes + majority maker{mm_info})"
                )
            elif has_qdevice:
                # No majority maker but has quorum device - valid configuration
                base_message = (
                    f"Scale-Out configuration ({hana_nodes} HANA nodes, quorum device configured)"
                )
            else:
                # Neither MM nor qdevice - informational note (not necessarily an error)
                base_message = (
                    f"Scale-Out configuration ({hana_nodes} HANA nodes)"
                    " - no majority maker or quorum device detected"
                )

            # Validate with hdbnsutil -sr_state
            if hdbnsutil_failed:
                message = (
                    f"{base_message} - NOTE: could not verify with hdbnsutil ({hdbnsutil_failed})"
                )
            elif hdbnsutil_confirms_scaleout:
                message = (
                    f"{base_message} - verified: {hdbnsutil_host_count} HANA instances per site"
                )
            elif hdbnsutil_host_count == 1:
                message = f"{base_message} - WARNING: hdbnsutil shows only 1 HANA instance per site"
            else:
                message = base_message
            details["hana_nodes"] = hana_nodes
        else:
            # Scale-Up: clone-max < 4 (1 HANA instance per site, typically clone-max=2)
            cluster_type = "Scale-Up"
            extra_nodes = max(0, node_count - clone_max) if node_count > 0 else 0
            if node_count in (2, 0):
                base_msg = f"Scale-Up configuration ({clone_max} HANA nodes)"
            elif extra_nodes > 0 and has_constraint_excluded_node:
                # Extra node with HANA exclusion constraints = app server, NOT majority maker
                base_msg = f"Scale-Up configuration ({clone_max} HANA nodes, {extra_nodes} app server node(s))"
            elif extra_nodes > 0:
                base_msg = f"Scale-Up configuration ({clone_max} HANA nodes, {extra_nodes} additional node(s))"
            else:
                base_msg = f"Scale-Up configuration ({clone_max} HANA nodes)"
            if has_qdevice:
                message = f"{base_msg}, quorum device configured"
            else:
                message = base_msg
            details["hana_nodes"] = clone_max

        details["cluster_type"] = cluster_type

        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.PASSED,
            severity=Severity.INFO,
            message=message,
            details=details,
            node=node,
        )

    def _validate_clone_max(self, rule: RuleDefinition, parsed: Dict, node: str) -> CheckResult:
        """Validate clone-max setting for SAPHanaController and SAPHanaTopology.

        For Scale-Out clusters:
        - clone-max should equal the number of HANA nodes (total nodes - majority makers)
        - clone-node-max should be 1
        - interleave should be true
        """
        issues = []
        info = []

        # Get clone-max values
        controller_clone_max = parsed.get("controller_clone_max")
        topology_clone_max = parsed.get("topology_clone_max")
        controller_clone_node_max = parsed.get("controller_clone_node_max")
        topology_clone_node_max = parsed.get("topology_clone_node_max")
        controller_interleave = parsed.get("controller_interleave")
        topology_interleave = parsed.get("topology_interleave")
        controller_promotable = parsed.get("controller_promotable")

        # Check if we have any data
        if not controller_clone_max and not topology_clone_max:
            # Fail-closed trichotomy (review round 2, C25): this is a
            # CRITICAL validation and must not pass silently when its
            # data is missing. Whether SAPHana resources exist comes
            # from the CIB-based resource config, independent of check
            # order.
            saphana_exists = None
            resource_config = self.get_cluster_resources_config()
            if resource_config.get("available"):
                saphana_exists = bool(resource_config.get("sap_hana"))
            if saphana_exists is False:
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity.INFO,
                    message="No SAPHana resources configured - clone validation not applicable",
                    details={"parsed": parsed},
                    node=node,
                )
            if saphana_exists:
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.FAILED,
                    severity=Severity[rule.severity],
                    message=(
                        "SAPHana resources exist but their clone configuration "
                        "is unreadable (pcs/cib.xml source unavailable)"
                    ),
                    details={"parsed": parsed},
                    node=node,
                )
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity[rule.severity],
                message=(
                    "Clone configuration undeterminable: no clone data parsed and "
                    "resource existence could not be determined (no usable cib.xml)"
                ),
                details={"parsed": parsed},
                node=node,
            )

        # Validate clone-node-max = 1
        if controller_clone_node_max and controller_clone_node_max != "1":
            issues.append(
                f"SAPHanaController clone-node-max={controller_clone_node_max} (should be 1)"
            )
        if topology_clone_node_max and topology_clone_node_max != "1":
            issues.append(f"SAPHanaTopology clone-node-max={topology_clone_node_max} (should be 1)")

        # Validate interleave = true
        if controller_interleave and controller_interleave != "true":
            issues.append(f"SAPHanaController interleave={controller_interleave} (should be true)")
        if topology_interleave and topology_interleave != "true":
            issues.append(f"SAPHanaTopology interleave={topology_interleave} (should be true)")

        # Validate promotable = true for controller
        if controller_promotable and controller_promotable != "true":
            issues.append(f"SAPHanaController promotable={controller_promotable} (should be true)")

        # Report clone-max values (informational - we can't validate without knowing HANA node count)
        if controller_clone_max:
            info.append(f"SAPHanaController clone-max={controller_clone_max}")
        if topology_clone_max:
            info.append(f"SAPHanaTopology clone-max={topology_clone_max}")

        # Check if controller and topology have matching clone-max
        if (
            controller_clone_max
            and topology_clone_max
            and controller_clone_max != topology_clone_max
        ):
            issues.append(
                f"clone-max mismatch: Controller={controller_clone_max}, Topology={topology_clone_max}"
            )

        if issues:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity.WARNING,
                message="; ".join(issues),
                details={"parsed": parsed, "issues": issues},
                node=node,
            )

        # All checks passed
        message = "Clone configuration valid"
        if info:
            message += f" ({'; '.join(info)})"

        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.PASSED,
            severity=Severity.INFO,
            message=message,
            details={"parsed": parsed, "info": info},
            node=node,
        )

    # ------------------------------------------------------------------
    # HA/DR provider hook validation (CHK_HADR_HOOKS v2.0)
    # ------------------------------------------------------------------

    def _validate_hadr_hooks(
        self, rule: RuleDefinition, _parsed: Dict, node: str, raw_output: str
    ) -> CheckResult:
        """Architecture-aware HA/DR provider hook validation.

        Uses context from prior checks (CHK_CLUSTER_TYPE, CHK_PACKAGE_CONSISTENCY,
        CHK_HANA_INSTALLED) plus the collected raw_output (global.ini, sudoers,
        provider files, packages, RHEL version).

        Skips when running from SOSreport (insufficient data).
        """
        try:
            from ..lib.hadr_provider import (
                has_required_data,
                parse_collected_output,
                get_expected_config,
                validate_rhel_arch_compatibility,
                HadrValidator,
            )
        except ImportError:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="hadr_provider module not available (check HA_DR_PROVIDER installation)",
                node=node,
            )

        # Skip if data is insufficient (SOSreport mode or empty output)
        if not has_required_data(raw_output):
            # Try reconstructing from individual sos_extras files (new-style, no script)
            reconstructed = self._reconstruct_hadr_from_extras(node)
            if reconstructed and has_required_data(reconstructed):
                raw_output = reconstructed
            else:
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity[rule.severity],
                    message="Skipped: requires SSH/local access (SOSreport data insufficient)",
                    node=node,
                )

        # Gather context from prior check results
        rhel_major = self._get_rhel_major()
        topology = self._get_hadr_topology()
        sid = self._get_hadr_sid()
        arch_type = self._detect_hadr_arch_type()

        if not sid:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="Skipped: SID not detected (CHK_HANA_INSTALLED may have failed)",
                node=node,
            )

        if arch_type is None:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="Skipped: resource agent package not detected (sap-hana-ha / resource-agents-sap-hana)",
                node=node,
            )

        # Validate RHEL/arch compatibility
        compatible, compat_msg = validate_rhel_arch_compatibility(rhel_major, arch_type)
        if not compatible:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity.CRITICAL,
                message=compat_msg,
                details={"rhel_major": rhel_major, "arch_type": arch_type.value},
                node=node,
            )

        # Get expected config and parse actual config
        expected = get_expected_config(rhel_major, topology, arch_type, sid)
        actual = parse_collected_output(raw_output, node, sid)

        # Validate
        findings = HadrValidator().validate(actual, expected)

        if not findings:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.PASSED,
                severity=Severity.INFO,
                message=(
                    f"HA/DR hooks correctly configured "
                    f"({arch_type.value}, {topology.value}, RHEL {rhel_major})"
                ),
                details={
                    "arch_type": arch_type.value,
                    "topology": topology.value,
                    "rhel_major": rhel_major,
                    "hooks": [h.section_name for h in expected.hooks if not h.is_optional],
                },
                node=node,
            )

        # Build result with findings
        critical_findings = [f for f in findings if f.severity == "CRITICAL"]
        warning_findings = [f for f in findings if f.severity == "WARNING"]
        info_findings = [f for f in findings if f.severity == "INFO"]

        max_severity = (
            "CRITICAL" if critical_findings else ("WARNING" if warning_findings else "INFO")
        )

        messages = [f"[{f.severity}] {f.what_is_wrong}" for f in findings if f.severity != "INFO"]
        summary = "\n           ".join(messages)
        if len(messages) > 5:
            summary = "\n           ".join(messages[:5])
            summary += f"\n           (+{len(messages) - 5} more)"

        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.FAILED if max_severity != "INFO" else CheckStatus.PASSED,
            severity=Severity[max_severity],
            message=summary or f"HA/DR hooks: {len(info_findings)} info note(s)",
            details={
                "arch_type": arch_type.value,
                "topology": topology.value,
                "rhel_major": rhel_major,
                "findings": [
                    {
                        "category": f.category,
                        "severity": f.severity,
                        "what_is_wrong": f.what_is_wrong,
                        "expected": f.expected_value,
                        "actual": f.actual_value,
                        "fix": f.fix_description,
                        "fix_command": f.fix_command,
                    }
                    for f in findings
                ],
                "total_findings": len(findings),
                "critical_count": len(critical_findings),
                "warning_count": len(warning_findings),
                "info_count": len(info_findings),
            },
            node=node,
        )

    def _reconstruct_hadr_from_extras(self, node: str) -> Optional[str]:
        """Reconstruct combined HADR output from individual sos_extras files.

        New-style SOSreports (without the sap-ha-collect-hadr script) store
        each command's output as a separate file in sos_commands/sos_extras/sap_hana_ha/.
        This method reads those files and reassembles them with section markers
        so the existing parser pipeline works unchanged.

        File naming convention: sos_extras replaces '/' with '.' and spaces with '_'.
        """
        import glob as glob_module

        node_sos = self._resolve_node_sosreport_dir(node)
        if not node_sos:
            return None

        extras_dir = node_sos / "sos_commands" / "sos_extras" / "sap_hana_ha"
        if not extras_dir.is_dir():
            return None

        sections = []

        # === GLOBAL_INI ===
        # cat /hana/shared/*/global/hdb/custom/config/global.ini
        # cat /usr/sap/*/SYS/global/hdb/custom/config/global.ini
        global_ini_content = ""
        for pattern in ["cat_*global.ini*"]:
            matches = glob_module.glob(str(extras_dir / pattern))
            for m in sorted(matches):
                try:
                    global_ini_content += Path(m).read_text(encoding="utf-8")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("global.ini reconstruction read failed: %s", e)
        sections.append("=== GLOBAL_INI ===")
        sections.append(global_ini_content)

        # === SUDOERS ===
        # cat /etc/sudoers.d/20-saphana /etc/sudoers.d/*sap* /etc/sudoers.d/*hana*
        sudoers_content = ""
        for pattern in ["cat_*sudoers*"]:
            matches = glob_module.glob(str(extras_dir / pattern))
            for m in sorted(matches):
                try:
                    sudoers_content += Path(m).read_text(encoding="utf-8")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("sudoers reconstruction read failed: %s", e)
        sections.append("=== SUDOERS ===")
        sections.append(sudoers_content)

        # === PROVIDER_FILES ===
        # ls /usr/share/sap-hana-ha/HanaSR.py /usr/share/SAPHanaSR/SAPHanaSR.py
        provider_content = ""
        for pattern in ["ls_*sap-hana-ha*", "ls_*SAPHanaSR*"]:
            matches = glob_module.glob(str(extras_dir / pattern))
            for m in sorted(matches):
                try:
                    provider_content += Path(m).read_text(encoding="utf-8")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("provider file reconstruction read failed: %s", e)
        sections.append("=== PROVIDER_FILES ===")
        sections.append(provider_content)

        # === PACKAGES ===
        # rpm -q sap-hana-ha resource-agents-sap-hana ...
        packages_content = ""
        for pattern in ["rpm_*sap-hana*", "rpm_*resource-agents-sap-hana*"]:
            matches = glob_module.glob(str(extras_dir / pattern))
            for m in sorted(matches):
                try:
                    packages_content += Path(m).read_text(encoding="utf-8")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("packages reconstruction read failed: %s", e)
        sections.append("=== PACKAGES ===")
        sections.append(packages_content)

        # === RHEL ===
        # cat /etc/redhat-release
        rhel_content = ""
        for pattern in ["cat_*redhat-release*"]:
            matches = glob_module.glob(str(extras_dir / pattern))
            for m in sorted(matches):
                try:
                    rhel_content += Path(m).read_text(encoding="utf-8")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("redhat-release reconstruction read failed: %s", e)
        sections.append("=== RHEL ===")
        sections.append(rhel_content)

        result = "\n".join(sections)

        # Only return if we found at least global.ini data (minimum for useful analysis)
        if not global_ini_content.strip():
            return None

        return result

    def _get_rhel_major(self) -> int:
        """Get RHEL major version from access config or prior results."""
        result = get_rhel_major(self.access_config)
        if result != 9:
            return result
        # Fallback: check CHK_PACKAGE_CONSISTENCY results for el<N> in package names
        for r in self.results:
            if r.check_id == "CHK_PACKAGE_CONSISTENCY" and r.details:
                parsed = r.details.get("parsed", {})
                for _key, val in parsed.items():
                    if val:
                        el_match = re.search(r"\.el(\d+)", str(val))
                        if el_match:
                            return int(el_match.group(1))
        return 9  # Safe default (RHEL 9 supports both ANGI and Legacy)

    def _get_hadr_topology(self):
        """Get cluster topology from CHK_CLUSTER_TYPE result."""
        from ..lib.hadr_provider.models import Topology

        for result in self.results:
            if result.check_id == "CHK_CLUSTER_TYPE" and result.details:
                ct = result.details.get("cluster_type", "Scale-Up")
                if ct == "Scale-Out":
                    return Topology.SCALE_OUT
        return Topology.SCALE_UP

    def _get_hadr_sid(self) -> str:
        """Get SID from CHK_HANA_INSTALLED result."""
        for result in self.results:
            if result.check_id == "CHK_HANA_INSTALLED" and result.details:
                parsed = result.details.get("parsed", {})
                sid = parsed.get("sid")
                if sid:
                    return sid
        # Fallback: try the cluster config
        resource_config = self.get_cluster_resources_config()
        return resource_config.get("sid", "")

    def _detect_hadr_arch_type(self):
        """Detect resource agent arch type from CHK_PACKAGE_CONSISTENCY results."""
        from ..lib.hadr_provider.config_matrix import detect_arch_type

        for result in self.results:
            if result.check_id == "CHK_PACKAGE_CONSISTENCY" and result.details:
                parsed = result.details.get("parsed", {})
                packages = []
                for key in (
                    "sap_hana_ha_version",
                    "resource_agents_sap_hana",
                    "resource_agents_sap_hana_scaleout",
                ):
                    val = parsed.get(key)
                    if val:
                        packages.append(val)
                arch = detect_arch_type(packages)
                if arch is not None:
                    return arch
        return None
