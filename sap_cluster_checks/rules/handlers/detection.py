"""Detection handler: information-gathering checks (CHK_CLUSTER_TYPE).

DetectionMixin holds the engine methods; handle_detection is the
registry adapter. Detection checks gather information instead of
validating expectations and always return PASSED with the parsed
payload - the cluster_type classification lives in the details.
"""

import logging
from typing import Dict

from ..models import CheckResult, CheckStatus, RuleDefinition, Severity

logger = logging.getLogger(__name__)

# THE canonical Scale-Out threshold (review B2/M1.2): the report
# fallback in cli.py used to keep its own copy with > 2, so clone_max
# 3 was Scale-Up in the check and Scale-Out in the report.
IS_SCALE_OUT_MIN_CLONE_MAX = 4


def parse_clone_max(raw, default: int = 2) -> int:
    """clone-max as int; unreadable values default visibly (review R2)."""
    try:
        return int(raw) if raw else default
    except (ValueError, TypeError):
        logger.debug(
            "CHK_CLUSTER_TYPE: unreadable clone-max %r, assuming %d (Scale-Up)", raw, default
        )
        return default


def cluster_type_from_clone_max(raw) -> str:
    """THE cluster-type rule from a raw clone-max value: Scale-Out from
    IS_SCALE_OUT_MIN_CLONE_MAX, otherwise Scale-Up (cli.py fallback and
    the detection handler share it - review B2)."""
    clone_max = parse_clone_max(raw)
    return "Scale-Out" if clone_max >= IS_SCALE_OUT_MIN_CLONE_MAX else "Scale-Up"


def handle_detection(engine, rule, parsed, node, output):
    """Registry adapter: detection ignores the raw output."""
    return engine._handle_detection_check(rule, parsed, node)


class DetectionMixin:
    """CHK_CLUSTER_TYPE and the detection default handler."""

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

    def _glob_topology_scaleout(self, parsed: Dict, node_count: int):
        """THE glob_topology scale-out read (M1.12, five-pillar review):
        two hand-synced copies of this branch existed - the standby-
        secondary path (hdbnsutil sees only itself) and the hdbnsutil-
        gave-nothing path. Returns (is_scaleout, message)."""
        sr_topology_attr = parsed.get("sr_topology_attr")
        if sr_topology_attr and sr_topology_attr.lower() == "scaleout":
            return True, (
                f"Scale-Out configuration (hana glob_topology attribute: "
                f"{sr_topology_attr}, {node_count} cluster nodes) "
                f"- no SAPHana/SAPHanaController CIB resources found"
            )
        return False, None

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
            logger.debug("CHK_CLUSTER_TYPE: unreadable node count %r, assuming 0", node_count_str)
            node_count = 0

        # Get clone-max value (number of HANA nodes) - THE shared parse
        clone_max = parse_clone_max(clone_max_str)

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
                # S-9: named, not silently "not scale-out"
                logger.debug("detection: implausible site_hosts_count %r", site_hosts_count_str)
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
        is_scale_out = clone_max >= IS_SCALE_OUT_MIN_CLONE_MAX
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
                is_glob_scaleout, glob_message = self._glob_topology_scaleout(parsed, node_count)
                if is_glob_scaleout:
                    cluster_type = "Scale-Out"
                    details["inferred_from_hana_topology"] = True
                    message = glob_message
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
                is_glob_scaleout, glob_message = self._glob_topology_scaleout(parsed, node_count)
                if is_glob_scaleout:
                    cluster_type = "Scale-Out"
                    details["inferred_from_hana_topology"] = True
                    message = glob_message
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
