"""Branches of _validate_hadr_hooks (coverage round 4).

The architecture-aware HA/DR hook validation: missing provider module,
insufficient data with reconstruction, missing SID, unknown resource
agent arch, RHEL/arch incompatibility, and the findings summary
including the >5 messages truncation.
"""

import sys

from sap_cluster_checks.rules.engine import (
    CheckResult,
    CheckStatus,
    RuleDefinition,
    RulesEngine,
    Severity,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.handlers.hadr"

RAW_OK = "=== GLOBAL_INI ===\n[system_replication]\nsite_id = 1\nsite_name = SITE1\n"


def _rule():
    return RuleDefinition(check_id="CHK_HADR_HOOKS", description="d", severity="WARNING")


def _result_with(check_id, parsed):
    return CheckResult(
        check_id=check_id,
        description="d",
        status=CheckStatus.PASSED,
        severity=Severity.INFO,
        details={"parsed": parsed},
        node="node1",
    )


def _engine(**kw):
    engine = RulesEngine(access_config=kw.pop("access_config", {}))
    engine.results = kw.pop("results", [])
    engine._resources_config_cache = kw.pop(
        "_resources_config_cache", {"available": False, "sid": ""}
    )
    return engine


class TestGuardSkips:
    def test_missing_provider_module_skips(self, monkeypatch):
        # hadr_provider import fails -> clean skip, never a traceback
        monkeypatch.setitem(sys.modules, "sap_cluster_checks.lib.hadr_provider", None)
        engine = RulesEngine()
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)
        assert result.status == CheckStatus.SKIPPED
        assert "hadr_provider module not available" in result.message

    def test_insufficient_data_without_extras_skips(self, tmp_path):
        # no section markers in the output and nothing to reconstruct:
        # honest skip, no fabricated findings
        engine = RulesEngine(
            access_config={
                "nodes": {
                    "node1": {
                        "sosreport_path": str(tmp_path / "sosreport-node1-1"),
                        "preferred_method": "sosreport",
                    }
                }
            }
        )
        (tmp_path / "sosreport-node1-1" / "etc").mkdir(parents=True)
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", "unrelated output")
        assert result.status == CheckStatus.SKIPPED
        assert "requires SSH/local access" in result.message

    def test_reconstruction_from_extras_extends_insufficient_data(self, tmp_path):
        # raw output lacks markers, but the node's sos_extras carry a
        # global.ini: the reconstruction feeds the validation
        sos = tmp_path / "sosreport-node1-1"
        extras = sos / "sos_commands" / "sos_extras" / "sap_hana_ha"
        extras.mkdir(parents=True)
        (extras / "cat_.hana.shared.S4D.global.hdb.custom.config.global.ini").write_text(
            "[system_replication]\nsite_id = 1\n"
        )
        (sos / "etc").mkdir(parents=True)
        engine = RulesEngine(
            access_config={
                "nodes": {
                    "node1": {
                        "sosreport_path": str(sos),
                        "preferred_method": "sosreport",
                    }
                }
            }
        )
        # no CHK_HANA_INSTALLED result: SID missing -> skip AFTER
        # reconstruction succeeded (proves the reconstructed data flowed)
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", "unrelated output")
        assert result.status == CheckStatus.SKIPPED
        assert "SID not detected" in result.message

    def test_missing_sid_skips(self):
        engine = _engine(results=[])
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)
        assert result.status == CheckStatus.SKIPPED
        assert "SID not detected" in result.message

    def test_unknown_arch_type_skips(self):
        engine = _engine(
            results=[
                _result_with("CHK_HANA_INSTALLED", {"sid": "S4D"}),
                # package result without any HANA resource agent package
                _result_with("CHK_PACKAGE_CONSISTENCY", {"pacemaker_version": "2.1.7"}),
            ]
        )
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)
        assert result.status == CheckStatus.SKIPPED
        assert "resource agent package not detected" in result.message


class TestCompatibilityGate:
    def test_rhel10_with_legacy_agents_fails_compatibility(self):
        engine = _engine(
            access_config={"rhel_version": "RHEL 10"},
            results=[
                _result_with("CHK_HANA_INSTALLED", {"sid": "S4D"}),
                _result_with(
                    "CHK_PACKAGE_CONSISTENCY",
                    {"resource_agents_sap_hana": "resource-agents-sap-hana-1:1.0.el10"},
                ),
            ],
        )
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL
        assert "does not support legacy resource agents" in result.message
        assert result.details["rhel_major"] == 10


class TestFindingsSummary:
    def _compatible_engine(self):
        return _engine(
            access_config={"rhel_version": "9"},
            results=[
                _result_with("CHK_HANA_INSTALLED", {"sid": "S4D"}),
                _result_with(
                    "CHK_PACKAGE_CONSISTENCY",
                    {"resource_agents_sap_hana": "resource-agents-sap-hana-1:1.0.el9"},
                ),
            ],
        )

    @staticmethod
    def _finding(i, severity="CRITICAL"):
        from sap_cluster_checks.lib.hadr_provider.models import Finding

        return Finding(
            category="global_ini",
            severity=severity,
            what_is_wrong=f"problem {i}",
            expected_value="expected",
            actual_value="actual",
            fix_description="fix it",
            fix_command="pcs ...",
            node="node1",
        )

    def test_many_findings_truncate_the_summary(self, monkeypatch):
        findings = [self._finding(i) for i in range(7)]
        monkeypatch.setattr(
            "sap_cluster_checks.lib.hadr_provider.HadrValidator.validate",
            lambda self, actual, expected: findings,
        )
        engine = self._compatible_engine()
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)

        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL
        assert "(+2 more)" in result.message, "only the first 5 messages show"
        assert "[CRITICAL] problem 0" in result.message
        assert result.details["total_findings"] == 7
        assert result.details["critical_count"] == 7

    def test_info_only_findings_pass_with_a_note(self, monkeypatch):
        findings = [self._finding(0, severity="INFO")]
        monkeypatch.setattr(
            "sap_cluster_checks.lib.hadr_provider.HadrValidator.validate",
            lambda self, actual, expected: findings,
        )
        engine = self._compatible_engine()
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", RAW_OK)

        assert result.status == CheckStatus.PASSED
        assert "1 info note(s)" in result.message
        assert result.details["info_count"] == 1


class TestS11CaptureOwnContext:
    """S-11 (re-review 2026-12-17): the collector's package/RHEL
    sections were parsed and never read - rhel/arch came only from
    OTHER checks (CHK_PACKAGE_CONSISTENCY). The capture wins now."""

    def _engine_with_capture(self, capture_packages, capture_rhel, results):
        engine = _engine(
            results=[_result_with("CHK_HANA_INSTALLED", {"sid": "S4D"})] + list(results)
        )
        return engine

    def test_arch_comes_from_the_capture_without_package_results(self):
        """No CHK_PACKAGE_CONSISTENCY result at all - the capture's
        PACKAGES section answers, so the check no longer skips."""
        engine = _engine(results=[_result_with("CHK_HANA_INSTALLED", {"sid": "S4D"})])
        raw = (
            "=== GLOBAL_INI ===\n[system_replication]\nsite_id = 1\nsite_name = SITE1\n"
            "=== PACKAGES ===\nsap-hana-ha-1.2.10-1.el9.noarch\n"
            "=== RHEL ===\nRed Hat Enterprise Linux release 9.6\n"
        )
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", raw)
        assert result.status != CheckStatus.SKIPPED or "package not detected" not in result.message

    def test_rhel_major_comes_from_the_capture(self):
        from sap_cluster_checks.rules.handlers.hadr import HadrMixin

        assert HadrMixin._rhel_major_from("9.6") == 9
        assert HadrMixin._rhel_major_from("10.0") == 10
        assert HadrMixin._rhel_major_from("") is None
        assert HadrMixin._rhel_major_from("garbage") is None

    def test_capture_rhel10_with_legacy_agents_fails(self):
        """The compatibility gate sees the capture's RHEL 10 even
        without the other-check fallback."""
        engine = _engine(results=[_result_with("CHK_HANA_INSTALLED", {"sid": "S4D"})])
        raw = (
            "=== GLOBAL_INI ===\n[system_replication]\nsite_id = 1\nsite_name = SITE1\n"
            "=== PACKAGES ===\nresource-agents-sap-hana-1:1.0.el10\n"
            "=== RHEL ===\nRed Hat Enterprise Linux release 10.0\n"
        )
        result = engine._validate_hadr_hooks(_rule(), {}, "node1", raw)
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL
