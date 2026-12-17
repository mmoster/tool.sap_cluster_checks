"""Scope aggregation: how one rule's per-node results become one verdict.

ScopesMixin (run_check): per_node/node, cluster (first healthy node
represents the cluster, with the cluster_retry_if failover and the
degraded-result fallback - review round 2 C8), any_node, and
all_nodes_equal (cross-node comparison with the majority-maker
expected-difference logic). Topology and workload filters skip
before any node is touched.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List

from .models import CheckResult, CheckStatus, RuleDefinition, Severity

logger = logging.getLogger(__name__)


class ScopesMixin:
    """Aggregates per-node results per the rule's validation scope."""

    def _scope_filter_skip(self, rule: RuleDefinition):
        """Topology and workload filters (engine-level safety nets):
        returns a one-SKIPPED-result list when the rule does not apply
        to this cluster, None to run it. Verbatim from run_check."""
        # Check topology_filter - skip if rule specifies a topology that
        # doesn't match the detected topology (engine-level safety net)
        if rule.topology_filter and self._detected_topology:
            allowed = rule.topology_filter
            if isinstance(allowed, str):
                allowed = [allowed]
            if self._detected_topology not in allowed:
                return [
                    CheckResult(
                        check_id=rule.check_id,
                        description=rule.description,
                        status=CheckStatus.SKIPPED,
                        severity=Severity.INFO,
                        message=f"Not applicable for {self._detected_topology} topology",
                        node=None,
                    )
                ]

        # Check workload_filter (sap_hana / sap_app) the same way: a rule
        # for one SAP workload kind skips clusters that carry others.
        # None (unset, all existing rules) never filters - the extension
        # seam for SAP application server (ASCS/ERS) clusters.
        if rule.workload_filter:
            wanted = rule.workload_filter
            if isinstance(wanted, str):
                wanted = [wanted]
            detected = set(self._detected_workloads or ())
            if detected and not (set(wanted) & detected):
                return [
                    CheckResult(
                        check_id=rule.check_id,
                        description=rule.description,
                        status=CheckStatus.SKIPPED,
                        severity=Severity.INFO,
                        message="Not applicable for this SAP workload "
                        f"(detected: {', '.join(sorted(detected))})",
                        node=None,
                    )
                ]
        return None

    def _run_cluster_scope(self, rule: RuleDefinition, nodes: Dict[str, dict]) -> List[CheckResult]:
        """cluster scope: one node represents the cluster.

        cluster_retry_if tries the next node when the parsed field has
        a value (e.g. hdbnsutil_failed on a majority maker); a SKIPPED
        or ERROR node fails over (review round 2, C8) - if every node
        is degraded, the first degraded result reports. Verbatim from
        run_check."""
        retry_key = rule.validation_logic.get("cluster_retry_if")
        fallback_result = None
        first_degraded = None
        for node_name, node_info in nodes.items():
            method = node_info.get("preferred_method")
            if method:
                user = node_info.get("ssh_user") or node_info.get("ansible_user")
                # Use node's specific sosreport_path if available, otherwise fall back to sosreport_directory
                sos_base = node_info.get("sosreport_path") or self.access_config.get(
                    "sosreport_directory"
                )
                result = self._run_check_on_node(rule, node_name, method, user, sos_base)
                result.node = f"{node_name} (cluster)"
                # Check if result is incomplete and we should try next node
                if retry_key and fallback_result is None:
                    parsed = result.details.get("parsed", {}) if result.details else {}
                    # F13 (external audit 2026-12-16): a FAILED verdict must
                    # never be parked as a fallback that a later node's
                    # PASSED silently replaces - only non-FAILED results
                    # may defer to the next node. Latent today (only
                    # CHK_CLUSTER_TYPE uses the key, always PASSED), a
                    # loaded gun for the next rule author.
                    if parsed.get(retry_key) and result.status != CheckStatus.FAILED:
                        fallback_result = result
                        continue  # Try next node
                # A SKIPPED/ERROR on this node is not a cluster
                # verdict (review round 2, C8): sosreport nodes can
                # individually lack the archive, and live collection
                # can fail on one host while a peer answers fine.
                # Fail over to the next node; if every node is
                # degraded, the first degraded result reports below -
                # never a misleading 'no accessible node' skip.
                if result.status in (CheckStatus.SKIPPED, CheckStatus.ERROR):
                    if first_degraded is None:
                        first_degraded = result
                    continue
                return [result]
        if fallback_result:
            return [fallback_result]
        if first_degraded:
            return [first_degraded]
        # No accessible node
        return [
            CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="No accessible node for cluster check",
                node=None,
            )
        ]

    def _fan_out_nodes(self, rule: RuleDefinition, nodes: Dict[str, dict]) -> List[CheckResult]:
        """Run the rule on every node (thread pool), honoring
        hana_nodes_only exclusions, skip_standby and access-method
        skips. Verbatim from run_check."""
        results = []
        # Get nodes excluded from HANA by constraints (app servers or majority makers)
        hana_excluded_nodes = set()
        if rule.hana_nodes_only:
            resource_config = self.get_cluster_resources_config()
            if resource_config.get("available"):
                # hana_excluded_node: node with SAPHanaTopology + SAPHanaController exclusion constraints
                # hana_excluded_node(s): nodes with SAPHanaTopology AND
                # SAPHanaController exclusion constraints. Plural first -
                # more than one node can be excluded (review round 2,
                # C13) - with the legacy singulars as fallbacks. No
                # membership filter needed here: checks only iterate
                # current nodes, so stale entries match nothing.
                for excluded in resource_config.get("hana_excluded_nodes") or []:
                    if excluded:
                        hana_excluded_nodes.add(excluded)
                excluded = resource_config.get("hana_excluded_node")
                if excluded:
                    hana_excluded_nodes.add(excluded)
                # Also check legacy majority_maker fields
                for mm_node in resource_config.get("majority_makers") or []:
                    if mm_node:
                        hana_excluded_nodes.add(mm_node)
                mm_node = resource_config.get("majority_maker")
                if mm_node:
                    hana_excluded_nodes.add(mm_node)
            # Fallback: nodes confirmed to not have HANA (from CHK_HANA_INSTALLED)
            if self._non_hana_nodes:
                hana_excluded_nodes |= self._non_hana_nodes

        # Run on all nodes (multithreaded)
        with ThreadPoolExecutor(max_workers=self.MAX_WORKERS) as executor:
            futures = {}

            for node_name, node_info in nodes.items():
                # Skip nodes excluded from HANA resources by constraints
                if rule.hana_nodes_only and node_name in hana_excluded_nodes:
                    results.append(
                        CheckResult(
                            check_id=rule.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=Severity[rule.severity],
                            message="Node excluded from HANA resources by constraints",
                            node=node_name,
                        )
                    )
                    continue

                # Skip standby nodes for checks that require managed HANA resources
                if rule.skip_standby and node_name in self._standby_nodes:
                    results.append(
                        CheckResult(
                            check_id=rule.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=Severity.INFO,
                            message="Node is in standby - HANA resource not managed by Pacemaker",
                            node=node_name,
                        )
                    )
                    continue

                method = node_info.get("preferred_method")
                if not method:
                    results.append(
                        CheckResult(
                            check_id=rule.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=Severity[rule.severity],
                            message="No access method available",
                            node=node_name,
                        )
                    )
                    continue

                user = node_info.get("ssh_user") or node_info.get("ansible_user")
                # Use node's specific sosreport_path if available, otherwise fall back to sosreport_directory
                sos_path = node_info.get("sosreport_path") or self.access_config.get(
                    "sosreport_directory"
                )

                future = executor.submit(
                    self._run_check_on_node, rule, node_name, method, user, sos_path
                )
                futures[future] = node_name

            for future in as_completed(futures):
                try:
                    result = future.result()
                    results.append(result)
                except Exception as e:
                    results.append(
                        CheckResult(
                            check_id=rule.check_id,
                            description=rule.description,
                            status=CheckStatus.ERROR,
                            severity=Severity[rule.severity],
                            message=str(e),
                            node=futures[future],
                        )
                    )

        return results

    def _aggregate_any_node(self, rule: RuleDefinition, results: list) -> List[CheckResult]:
        """any_node scope: pass when at least one node passed.

        F-20 (re-review 2026-12-17): nothing PASSED and nothing FAILED
        (all SKIPPED/ERROR) used to read 'Failed on all nodes' - a
        verdict about checks that never evaluated. That case is now an
        honest 'could not check' result; only real FAILED results are
        a failure. Latent today (no shipped rule uses any_node), but
        the schema allows the scope.
        """
        passed = [r for r in results if r.status == CheckStatus.PASSED]
        if passed:
            return [
                CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.PASSED,
                    severity=Severity[rule.severity],
                    message=f"Passed on {len(passed)}/{len(results)} node(s)",
                    details={"passed_nodes": [r.node for r in passed]},
                    node=None,
                )
            ]
        real_failed = [r for r in results if r.status == CheckStatus.FAILED]
        if not real_failed:
            return [
                CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.ERROR,
                    severity=Severity[rule.severity],
                    message=(
                        f"Could not check on any node ({len(results)} node(s) skipped or errored)"
                    ),
                    details={"results": [{"node": r.node, "message": r.message} for r in results]},
                    node=None,
                )
            ]
        return [
            CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity[rule.severity],
                message="Failed on all nodes",
                details={"results": [{"node": r.node, "message": r.message} for r in results]},
                node=None,
            )
        ]

    def _compare_all_nodes(
        self, rule: RuleDefinition, results: list, compare_keys: list
    ) -> List[CheckResult]:
        """all_nodes_equal scope: compare parsed values across nodes.

        SAP HANA package differences on majority makers are expected
        (INFO); everything else is a mismatch. Appends the comparison
        verdict to the per-node results. Verbatim from run_check."""
        # All nodes must have the same values for compare_keys
        passed_results = [r for r in results if r.status == CheckStatus.PASSED]
        if len(passed_results) < 2:
            return results  # Not enough nodes to compare

        # Get values to compare
        if not compare_keys:
            # Use all parsed keys
            compare_keys = list(passed_results[0].details.get("parsed", {}).keys())

        # Compare values across nodes
        mismatches = []
        reference_node = passed_results[0].node
        reference_values = passed_results[0].details.get("parsed", {})

        for result in passed_results[1:]:
            node_values = result.details.get("parsed", {})
            for key in compare_keys:
                ref_val = reference_values.get(key)
                node_val = node_values.get(key)
                if ref_val != node_val:
                    mismatches.append(
                        {
                            "key": key,
                            "node": result.node,
                            "expected": ref_val,
                            "actual": node_val,
                        }
                    )

        if mismatches:
            # SAP HANA package keys - differences in these on majority maker nodes are expected
            sap_hana_package_keys = {
                "sap_hana_ha_version",
                "resource_agents_sap_hana",
                "resource_agents_sap_hana_scaleout",
                "saphanasr_version",
            }

            # Build detailed message about differences
            # Nice-to-have (external audit 2026-12-16): the missing_packages
            # and version_diffs accumulators were never read - dead weight;
            # the mismatch classification below carries all the data.
            critical_mismatches = []  # Non-SAP-HANA package mismatches (always report)
            sap_hana_mismatches = []  # SAP HANA package mismatches (may be expected on majority maker)

            for m in mismatches:
                key = m["key"]
                expected = m.get("expected")
                actual = m.get("actual")
                is_sap_hana_pkg = key in sap_hana_package_keys

                if expected is None and actual is not None:
                    # Package only on this node (extra package)
                    if is_sap_hana_pkg:
                        sap_hana_mismatches.append(m)
                    else:
                        critical_mismatches.append(m)
                elif expected is not None and actual is None:
                    # Package missing on this node
                    if is_sap_hana_pkg:
                        sap_hana_mismatches.append(m)
                    else:
                        critical_mismatches.append(m)
                elif expected != actual:
                    # Different versions
                    if is_sap_hana_pkg:
                        sap_hana_mismatches.append(m)
                    else:
                        critical_mismatches.append(m)

            # Build version_table for structured rendering (e.g., PDF comparison table)
            # Maps each mismatched key to {node: version_string}
            version_table = {}
            for m in mismatches:
                key = m["key"]
                if key not in version_table:
                    ref_val = reference_values.get(key)
                    version_table[key] = {reference_node: ref_val if ref_val else "not installed"}
                actual = m.get("actual")
                version_table[key][m["node"]] = actual if actual else "not installed"

            # Determine status: if only SAP HANA package differences, it's INFO (expected for majority maker)
            only_sap_hana_diffs = len(critical_mismatches) == 0 and len(sap_hana_mismatches) > 0

            # Build concise message listing only which packages differ
            diff_keys = sorted(set(m["key"] for m in mismatches))
            pkg_short_names = {
                "pacemaker_version": "pacemaker",
                "corosync_version": "corosync",
                "sap_hana_ha_version": "sap-hana-ha",
                "resource_agents_sap_hana": "resource-agents-sap-hana",
                "resource_agents_sap_hana_scaleout": "res-agents-sap-hana-scaleout",
                "saphanasr_version": "SAPHanaSR",
            }
            diff_names = [pkg_short_names.get(k, k) for k in diff_keys]

            if only_sap_hana_diffs:
                message = f"Differs: {', '.join(diff_names)} (expected for MajorityMaker)"
                results.append(
                    CheckResult(
                        check_id=rule.check_id,
                        description=rule.description,
                        status=CheckStatus.PASSED,
                        severity=Severity.INFO,
                        message=message,
                        details={
                            "mismatches": mismatches,
                            "reference_node": reference_node,
                            "majority_maker_expected": True,
                            "version_table": version_table,
                        },
                        node="(comparison)",
                    )
                )
            else:
                message = f"Differs across nodes: {', '.join(diff_names)}"
                # Add a comparison failure result
                results.append(
                    CheckResult(
                        check_id=rule.check_id,
                        description=rule.description,
                        status=CheckStatus.FAILED,
                        severity=Severity[rule.severity],
                        message=message,
                        details={
                            "mismatches": mismatches,
                            "reference_node": reference_node,
                            "version_table": version_table,
                        },
                        node="(comparison)",
                    )
                )

        return results

    def run_check(self, rule: RuleDefinition, nodes: Dict[str, dict]) -> List[CheckResult]:
        """
        Run a check across nodes based on scope.

        Scope modes:
        - per_node: Check each node independently (default)
        - any_node: Pass if at least one node passes
        - all_nodes_equal: All nodes must return the same parsed values
        - cluster: Run only on one node (cluster-wide info)

        M2 (five-pillar review): each scope strategy lives in its own
        method, unit-testable without a full engine - the monolith had
        complexity 76.
        """
        skipped = self._scope_filter_skip(rule)
        if skipped is not None:
            return skipped

        scope = rule.validation_logic.get("scope", "per_node")
        compare_keys = rule.validation_logic.get("compare_keys", [])

        if scope == "cluster":
            return self._run_cluster_scope(rule, nodes)

        results = self._fan_out_nodes(rule, nodes)

        if scope == "any_node":
            return self._aggregate_any_node(rule, results)

        if scope == "all_nodes_equal":
            return self._compare_all_nodes(rule, results, compare_keys)

        return results
