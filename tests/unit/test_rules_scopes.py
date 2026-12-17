"""run_check scope dispatch (coverage round 4).

The four scope modes and the skip paths around them: cluster-scope
retry/degraded failover, hana_nodes_only exclusion, standby skips,
worker exceptions, any_node aggregation, and all_nodes_equal
comparison with the mismatch categorization.
"""

from types import SimpleNamespace

from sap_cluster_checks.rules.engine import (
    CheckResult,
    CheckStatus,
    RuleDefinition,
    RulesEngine,
    Severity,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.scopes"


def _rule(scope="per_node", **kw):
    validation = dict(kw.pop("validation_logic", {}))
    validation["scope"] = scope
    return RuleDefinition(
        check_id="CHK_X",
        description="d",
        severity="WARNING",
        source_definitions={},
        parser={},
        validation_logic=validation,
        **kw,
    )


def _result(status=CheckStatus.PASSED, node="n1", parsed=None, message=""):
    return CheckResult(
        check_id="CHK_X",
        description="d",
        status=status,
        severity=Severity.WARNING,
        message=message,
        details={"parsed": parsed if parsed is not None else {}},
        node=node,
    )


def _install(engine, monkeypatch, results_by_node):
    """Fake _run_check_on_node: return prepared results per node name,
    or raise for names mapped to an exception."""

    def fake(rule, node, method, user=None, sos_base=None):
        value = results_by_node[node]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(engine, "_run_check_on_node", fake)


SSH = {"preferred_method": "ssh", "ssh_user": "root"}


class TestClusterScope:
    def test_retry_key_collects_then_degrades_to_fallback(self, monkeypatch):
        """cluster_retry_if: the first node's result is kept as fallback
        when its parsed data shows the retry condition; if every later
        node is degraded, the fallback reports."""
        engine = RulesEngine()
        rule = _rule(
            scope="cluster",
            validation_logic={"cluster_retry_if": "hdbnsutil_failed"},
        )
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(
                    parsed={"hdbnsutil_failed": "permission denied"},
                    message="degraded answer",
                ),
                "n2": _result(status=CheckStatus.SKIPPED, message="no archive"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        assert len(results) == 1
        assert results[0].message == "degraded answer", (
            "no healthy node answered: the retry-candidate result reports"
        )

    def test_retry_key_fails_over_to_a_healthy_node(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(
            scope="cluster",
            validation_logic={"cluster_retry_if": "hdbnsutil_failed"},
        )
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(parsed={"hdbnsutil_failed": "majority maker"}, message="degraded"),
                "n2": _result(message="healthy answer"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        assert len(results) == 1
        assert results[0].message == "healthy answer"

    def test_no_accessible_node_at_all_skips(self):
        engine = RulesEngine()
        rule = _rule(scope="cluster")
        results = engine.run_check(rule, {})
        assert len(results) == 1
        assert results[0].status == CheckStatus.SKIPPED
        assert "No accessible node" in results[0].message

    def test_all_nodes_degraded_reports_first_degraded(self, monkeypatch):
        """C8: every node SKIPPED/ERROR -> the FIRST degraded result
        reports, never a misleading 'no accessible node' skip."""
        engine = RulesEngine()
        rule = _rule(scope="cluster")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(status=CheckStatus.SKIPPED, message="first degraded"),
                "n2": _result(status=CheckStatus.ERROR, message="second degraded"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        assert len(results) == 1
        assert results[0].message == "first degraded"


class TestHanaNodesOnly:
    def test_excluded_nodes_are_skipped_not_checked(self, monkeypatch):
        """hana_nodes_only: exclusion constraints and majority makers from
        the CIB summary, plus non-HANA nodes, must be SKIPPED, and the
        HANA nodes still run."""
        engine = RulesEngine()
        rule = _rule(hana_nodes_only=True)
        engine._resources_config_cache = {
            "available": True,
            "hana_excluded_nodes": ["mm1"],
            "hana_excluded_node": "mm4",
            "majority_makers": ["mm2"],
            "majority_maker": "mm3",
        }
        engine._non_hana_nodes = {"app1"}
        _install(
            engine,
            monkeypatch,
            {"hana1": _result(node="hana1", message="checked")},
        )
        nodes = {"mm1": SSH, "mm2": SSH, "mm3": SSH, "mm4": SSH, "app1": SSH, "hana1": SSH}
        results = engine.run_check(rule, nodes)

        skipped = {r.node: r for r in results if r.status == CheckStatus.SKIPPED}
        assert set(skipped) == {"mm1", "mm2", "mm3", "mm4", "app1"}
        for r in skipped.values():
            assert "excluded from HANA" in r.message
        ran = [r for r in results if r.status == CheckStatus.PASSED]
        assert len(ran) == 1 and ran[0].node == "hana1"

    def test_standby_nodes_are_skipped_for_managed_rules(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(skip_standby=True)
        engine._standby_nodes = {"sb1"}
        _install(engine, monkeypatch, {"n1": _result(node="n1")})
        results = engine.run_check(rule, {"sb1": SSH, "n1": SSH})

        skipped = [r for r in results if r.status == CheckStatus.SKIPPED]
        assert len(skipped) == 1
        assert skipped[0].node == "sb1"
        assert "standby" in skipped[0].message

    def test_node_without_method_skips(self):
        engine = RulesEngine()
        rule = _rule()
        results = engine.run_check(rule, {"n1": {"preferred_method": None}})
        assert len(results) == 1
        assert results[0].status == CheckStatus.SKIPPED
        assert "No access method" in results[0].message


class TestWorkerExceptions:
    def test_raising_worker_becomes_an_error_result(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule()
        _install(engine, monkeypatch, {"n1": RuntimeError("worker exploded")})
        results = engine.run_check(rule, {"n1": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.ERROR
        assert "worker exploded" in results[0].message
        assert results[0].node == "n1"


class TestAnyNodeScope:
    def test_one_passing_node_passes_the_check(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(scope="any_node")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(status=CheckStatus.FAILED, node="n1", message="down"),
                "n2": _result(node="n2", message="up"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.PASSED
        assert "Passed on 1/2 node(s)" in results[0].message
        assert results[0].details["passed_nodes"] == ["n2"]

    def test_all_nodes_failing_fails_the_check(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(scope="any_node")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(status=CheckStatus.FAILED, node="n1", message="down"),
                "n2": _result(status=CheckStatus.FAILED, node="n2", message="also down"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.FAILED
        assert results[0].message == "Failed on all nodes"
        assert {r["node"] for r in results[0].details["results"]} == {"n1", "n2"}


class TestAllNodesEqualScope:
    def test_single_passing_node_returns_without_comparison(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(scope="all_nodes_equal")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(node="n1", parsed={"a": "1"}),
                "n2": _result(status=CheckStatus.FAILED, node="n2"),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})
        # fewer than two PASSED results: nothing to compare, per-node results
        assert all(r.node in ("n1", "n2") for r in results)
        assert not any("Differs" in (r.message or "") for r in results)

    def test_missing_and_extra_packages_are_critical_mismatches(self, monkeypatch):
        """Node A has pkgA, node B has pkgB, compare_keys names both: each
        node is missing what the other has - both mismatch directions
        fire deterministically no matter which node completes first."""
        engine = RulesEngine()
        rule = _rule(
            scope="all_nodes_equal",
            validation_logic={"compare_keys": ["pkgA", "pkgB"]},
        )
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(node="n1", parsed={"pkgA": "1.0"}),
                "n2": _result(node="n2", parsed={"pkgB": "1.0"}),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})

        comparison = [r for r in results if r.node == "(comparison)"]
        assert len(comparison) == 1
        assert comparison[0].status == CheckStatus.FAILED, (
            "non-SAP-HANA package presence differences are always critical"
        )
        assert "Differs across nodes: pkgA, pkgB" in comparison[0].message
        assert len(comparison[0].details["mismatches"]) == 2, (
            "one missing-package and one extra-package mismatch"
        )
        assert set(comparison[0].details["version_table"]) == {"pkgA", "pkgB"}

    def test_version_differences_are_reported_per_node(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(scope="all_nodes_equal")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(node="n1", parsed={"pacemaker_version": "2.1.7-1.el9"}),
                "n2": _result(node="n2", parsed={"pacemaker_version": "2.1.9-1.el9"}),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})

        comparison = [r for r in results if r.node == "(comparison)"]
        assert len(comparison) == 1
        assert comparison[0].status == CheckStatus.FAILED
        assert "Differs across nodes: pacemaker" in comparison[0].message
        table = comparison[0].details["version_table"]["pacemaker_version"]
        assert set(table) == {"n1", "n2"}
        assert sorted(table.values()) == ["2.1.7-1.el9", "2.1.9-1.el9"]

    def test_sap_hana_package_only_diffs_pass_as_majority_maker_expected(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(scope="all_nodes_equal")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(node="n1", parsed={"sap_hana_ha_version": "2.7.0-1.el9"}),
                "n2": _result(node="n2", parsed={}),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})

        comparison = [r for r in results if r.node == "(comparison)"]
        assert len(comparison) == 1
        assert comparison[0].status == CheckStatus.PASSED
        assert "expected for MajorityMaker" in comparison[0].message
        assert comparison[0].details["majority_maker_expected"] is True

    def test_sap_hana_package_version_diffs_also_pass_as_expected(self, monkeypatch):
        """Same package, different versions on the SAP HANA package keys:
        a version difference (not just presence), still majority-maker
        expected territory."""
        engine = RulesEngine()
        rule = _rule(scope="all_nodes_equal")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(node="n1", parsed={"saphanasr_version": "2.1.0-1.el9"}),
                "n2": _result(node="n2", parsed={"saphanasr_version": "1.2.0-1.el9"}),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})

        comparison = [r for r in results if r.node == "(comparison)"]
        assert len(comparison) == 1
        assert comparison[0].status == CheckStatus.PASSED
        assert "expected for MajorityMaker" in comparison[0].message
        assert comparison[0].details["majority_maker_expected"] is True

    def test_mixed_critical_and_sap_hana_diffs_fail(self, monkeypatch):
        """S-2 (re-review 2026-12-17, surviving probe): the
        CRITICAL-vs-HANA-package distinction was unpinned - only the
        HANA-only case was tested. A pacemaker difference next to a HANA
        package difference is NOT majority-maker territory: it fails."""
        engine = RulesEngine()
        rule = _rule(scope="all_nodes_equal")
        _install(
            engine,
            monkeypatch,
            {
                "n1": _result(
                    node="n1",
                    parsed={"pacemaker_version": "2.1.9-1.el9", "saphanasr_version": "2.1.0"},
                ),
                "n2": _result(
                    node="n2",
                    parsed={"pacemaker_version": "2.1.7-1.el9", "saphanasr_version": "1.2.0"},
                ),
            },
        )
        results = engine.run_check(rule, {"n1": SSH, "n2": SSH})

        comparison = [r for r in results if r.node == "(comparison)"]
        assert len(comparison) == 1
        assert comparison[0].status == CheckStatus.FAILED
        assert "majority_maker_expected" not in (comparison[0].details or {})


class TestTopologyAndWorkloadFilters:
    def test_topology_filter_skips_mismatched_topology(self):
        engine = RulesEngine()
        engine.set_detected_topology("Scale-Up")
        rule = _rule(topology_filter="Scale-Out")
        results = engine.run_check(rule, {"n1": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.SKIPPED
        assert "Not applicable for Scale-Up topology" in results[0].message

    def test_topology_filter_accepts_list_form(self, monkeypatch):
        engine = RulesEngine()
        engine.set_detected_topology("Scale-Out")
        rule = _rule(topology_filter=["Scale-Up", "Scale-Out"])
        _install(engine, monkeypatch, {"n1": _result(node="n1")})
        results = engine.run_check(rule, {"n1": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.PASSED, "Scale-Out is in the allowed list"

    def test_workload_filter_skips_foreign_workload(self):
        engine = RulesEngine()
        engine.set_detected_workloads({"sap_app"})
        rule = _rule(workload_filter="sap_hana")
        results = engine.run_check(rule, {"n1": SSH})
        assert results[0].status == CheckStatus.SKIPPED
        assert "Not applicable for this SAP workload" in results[0].message
        assert "sap_app" in results[0].message

    def test_workload_filter_passes_matching_workload(self, monkeypatch):
        engine = RulesEngine()
        engine.set_detected_workloads({"sap_hana", "sap_app"})
        rule = _rule(workload_filter="sap_hana")
        _install(engine, monkeypatch, {"n1": _result(node="n1")})
        results = engine.run_check(rule, {"n1": SSH})
        assert len(results) == 1
        assert results[0].status == CheckStatus.PASSED


class TestF20AnyNodeAggregation:
    def _aggregate(self, results):
        engine = RulesEngine()
        rule = _rule(scope="any_node")
        return engine._aggregate_any_node(rule, results)

    def test_all_skipped_is_not_a_failure_verdict(self):
        """F-20: all-SKIPPED/ERROR read 'Failed on all nodes' - a verdict
        about checks that never evaluated."""
        results = [self._res("n1", CheckStatus.SKIPPED), self._res("n2", CheckStatus.ERROR)]
        agg = self._aggregate(results)
        assert agg[0].status == CheckStatus.ERROR
        assert "Could not check" in agg[0].message

    def test_real_failures_still_fail(self):
        results = [self._res("n1", CheckStatus.FAILED), self._res("n2", CheckStatus.SKIPPED)]
        agg = self._aggregate(results)
        assert agg[0].status == CheckStatus.FAILED
        assert agg[0].message == "Failed on all nodes"

    def test_one_pass_still_passes(self):
        results = [self._res("n1", CheckStatus.PASSED), self._res("n2", CheckStatus.FAILED)]
        agg = self._aggregate(results)
        assert agg[0].status == CheckStatus.PASSED

    @staticmethod
    def _res(node, status):
        return SimpleNamespace(node=node, status=status, message="m")
