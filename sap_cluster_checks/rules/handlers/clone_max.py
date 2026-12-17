"""Clone/promotable configuration validation (CHK_CLONE_CONFIG).

CloneMaxMixin holds the engine method; handle_clone_max is the
registry adapter. Validates clone-node-max=1, interleave=true,
promotable=true for SAPHanaController, and matching clone-max
between Controller and Topology. Fails closed when no clone data is
parsable and resource existence cannot be determined (C25).
"""

from typing import Dict

from ..models import CheckResult, CheckStatus, RuleDefinition, Severity


def handle_clone_max(engine, rule, parsed, node, output):
    """Registry adapter: clone validation works on parsed values."""
    return engine._validate_clone_max(rule, parsed, node)


class CloneMaxMixin:
    """clone-max validation for SAPHanaController/SAPHanaTopology."""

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
            # F-8 (re-review 2026-12-17): a REAL misconfiguration used the
            # hardcoded WARNING while unreadable data failed with the
            # rule's CRITICAL - inverted. A wrong clone setting breaks
            # takeover; it carries the rule's own severity.
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity[rule.severity],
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
