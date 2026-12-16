"""M1.3/M1.4 (five-pillar review): the pcs_config parser is ONE
(ConfigExtractor, C30 VIP classification), and 'which essential
commands are missing' is ONE definition shared by run_summary,
next_steps and --suggest - structured first, prose only as fallback."""

from types import SimpleNamespace

from sap_cluster_checks.lib import run_summary
from sap_cluster_checks.rules.engine import CheckStatus, Severity


def _res(message="", details=None, status=CheckStatus.FAILED, severity=Severity.WARNING):
    r = SimpleNamespace(message=message, status=status, severity=severity)
    r.details = details if details is not None else {}
    return r


class TestMissingEssentialCommands:
    def test_structured_field_wins(self):
        r = _res(
            "Skipped: Commands not found on n1: pcs, crm_mon",
            details={"missing_commands": ["pcs", "crm_mon"]},
        )
        assert run_summary.missing_essential_commands(r) == ["pcs", "crm_mon"]

    def test_non_essential_commands_are_filtered(self):
        r = _res(details={"missing_commands": ["SAPHanaSR-showAttr", "pcs"]})
        assert run_summary.missing_essential_commands(r) == ["pcs"]

    def test_dict_results_from_saved_yamls_work(self):
        assert run_summary.missing_essential_commands(
            {"details": {"missing_commands": ["pcs"]}, "message": "x"}
        ) == ["pcs"]

    def test_prose_fallback_still_matches(self):
        # recordings that predate the structured field
        assert run_summary.missing_essential_commands(_res("Command 'pcs' not found")) == ["pcs"]
        assert run_summary.missing_essential_commands(_res("some other finding")) == []

    def test_details_without_the_field_falls_back_to_prose(self):
        r = _res("Command 'crm_mon' not found", details={"parsed": {"x": "y"}})
        assert run_summary.missing_essential_commands(r) == ["crm_mon"]


class TestReportsMissingPackages:
    def test_exact_rule_wording_matches(self):
        assert run_summary.reports_missing_packages(_res("Pacemaker package not found"))
        assert run_summary.reports_missing_packages(
            _res("Corosysnc typo aside: corosync package not found")
        )

    def test_loose_wording_matches(self):
        assert run_summary.reports_missing_packages(_res("package not found: pcs"))

    def test_other_findings_do_not(self):
        assert not run_summary.reports_missing_packages(_res("Quorum lost"))


class TestNeedsInstallTrigger:
    def test_structured_missing_command_triggers(self):
        r = _res("Skipped: Commands not found on n1: pcs", details={"missing_commands": ["pcs"]})
        assert run_summary.needs_install_trigger([r]) is True

    def test_healthy_results_do_not_trigger(self):
        assert run_summary.needs_install_trigger([_res("All good")]) is False


class TestProducerEmitsStructuredData:
    def test_skipped_result_carries_missing_commands(self):
        """M1.4: the engine records which commands were missing; the old
        prose sniffing for "command 'X' not found" never matched the
        actual message ("Commands not found on ...") and was dead."""
        from sap_cluster_checks.rules.engine import RulesEngine, RuleDefinition

        engine = RulesEngine()

        def unavailable(cmd, node, method, user=None, **kw):
            return False, f"Commands not found on {node}: pcs", ["pcs"]

        engine._check_command_available = unavailable
        rule = RuleDefinition(
            check_id="CHK_X",
            description="d",
            severity="WARNING",
            source_definitions={"live_cmd": "pcs config"},
            parser={},
            validation_logic={"expectations": []},
        )
        result = engine._run_check_on_node(rule, "n1", "ssh")
        assert result.status == CheckStatus.SKIPPED
        assert result.details["missing_commands"] == ["pcs"]
        assert run_summary.missing_essential_commands(result) == ["pcs"]
