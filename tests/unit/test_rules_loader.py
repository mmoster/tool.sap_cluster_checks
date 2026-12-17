"""Rule loading and context-helper branches (coverage round 4).

get_rhel_major (module function), load_rules edge cases (missing path,
disabled rules, corrupt YAML), list_rules, and the prior-result
helpers _get_rhel_major/_get_hadr_sid/_detect_hadr_arch_type that
feed architecture-aware checks.
"""

from sap_cluster_checks.rules.engine import (
    CheckResult,
    CheckStatus,
    RulesEngine,
    Severity,
    get_rhel_major,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.loader"

VALID_RULE = """\
check_id: CHK_TEST_ONE
description: A valid rule for loading tests
severity: WARNING
source_definitions:
  live_cmd: crm_mon -1
validation_logic:
  expectations:
    - key: quorate
      operator: exists
      message: no quorum
"""


def _result_with(check_id, parsed):
    return CheckResult(
        check_id=check_id,
        description="d",
        status=CheckStatus.PASSED,
        severity=Severity.INFO,
        details={"parsed": parsed},
        node="n1",
    )


class TestGetRhelMajorModuleFunction:
    def test_dict_config_with_rhel_version(self):
        assert get_rhel_major({"rhel_version": "RHEL 8.8"}) == 8

    def test_dict_config_without_version_defaults(self):
        assert get_rhel_major({}) == 9
        assert get_rhel_major({"rhel_version": "not a version"}) == 9

    def test_custom_default(self):
        assert get_rhel_major({}, default=10) == 10


class TestLoadRulesEdges:
    def test_missing_rules_path_is_an_empty_list(self, tmp_path):
        engine = RulesEngine(rules_path=str(tmp_path / "no-such-dir"))
        assert engine.load_rules() == []

    def test_disabled_rule_is_not_loaded(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        # S-2 (re-review 2026-12-17): the fixture had no expectations,
        # so the empty-expectations rule dropped it anyway and the
        # 'enabled' check was never what excluded it. A rule that would
        # load if enabled isolates the enabled: false behavior.
        (rules_dir / "CHK_DISABLED.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_DISABLED") + "enabled: false\n"
        )
        (rules_dir / "CHK_ENABLED.yaml").write_text(VALID_RULE)

        engine = RulesEngine(rules_path=str(rules_dir))
        rules = engine.load_rules()
        assert [r.check_id for r in rules] == ["CHK_TEST_ONE"]

    def test_corrupt_rule_file_is_skipped_not_fatal(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_CORRUPT.yaml").write_text("{unclosed: [")
        (rules_dir / "CHK_GOOD.yaml").write_text(VALID_RULE)

        engine = RulesEngine(rules_path=str(rules_dir))
        rules = engine.load_rules()
        assert [r.check_id for r in rules] == ["CHK_TEST_ONE"], (
            "one broken rule file must not take down rule loading"
        )

    def test_unknown_custom_check_is_skipped_not_loaded(self, tmp_path, caplog):
        """R-5 (re-review 2026-12-17): a misspelled custom_check name used
        to load fine and pass VACUOUSLY at run time - resolve_handler
        returned None, the rule carries no expectations to fail, and
        match_mode 'all' with zero failed expectations reads as PASSED.
        The loader must skip it with a named reason, like the unknown
        severity."""
        import logging

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_GHOST.yaml").write_text(
            "check_id: CHK_GHOST\ndescription: broken handler name\n"
            "validation_logic:\n  custom_check: no_such_handler\n"
        )
        (rules_dir / "CHK_GOOD.yaml").write_text(VALID_RULE)

        engine = RulesEngine(rules_path=str(rules_dir))
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.rules.loader"):
            rules = engine.load_rules()

        assert [r.check_id for r in rules] == ["CHK_TEST_ONE"], (
            "a rule whose custom_check resolves to no handler must not load"
        )
        assert "unknown custom_check" in caplog.text
        assert "detection" in caplog.text, "the warning names the registered handlers"

    def test_registered_custom_check_still_loads(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_DETECT.yaml").write_text(
            "check_id: CHK_DETECT\ndescription: detection rule\n"
            "validation_logic:\n  type: detection\n"
        )
        engine = RulesEngine(rules_path=str(rules_dir))
        rules = engine.load_rules()
        assert [r.check_id for r in rules] == ["CHK_DETECT"]

    def test_list_rules_summarizes_loaded_rules(self):
        import contextlib
        import io

        engine = RulesEngine()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.load_rules()
        listed = engine.list_rules()
        assert listed, "the shipped rules must be listed"
        assert all({"check_id", "severity", "description", "enabled"} <= set(r) for r in listed)


class TestPriorResultHelpers:
    def test_get_rhel_major_early_return_from_access_config(self):
        engine = RulesEngine(access_config={"rhel_version": "8.6"})
        assert engine._get_rhel_major() == 8

    def test_get_rhel_major_falls_back_to_package_results(self):
        engine = RulesEngine(access_config={})
        engine.results = [
            _result_with(
                "CHK_PACKAGE_CONSISTENCY",
                {"sap_hana_ha_version": "sap-hana-ha-2.7.0-1.el10.noarch"},
            )
        ]
        assert engine._get_rhel_major() == 10

    def test_get_rhel_major_defaults_to_9_without_signals(self):
        engine = RulesEngine(access_config={})
        engine.results = [
            _result_with("CHK_PACKAGE_CONSISTENCY", {"pacemaker_version": "2.1.7-5.el9"})
        ]
        # package key is not scanned (only .el in the three SAP agent keys)
        # -> no el match in the scanned values -> safe default
        assert engine._get_rhel_major() == 9

    def test_get_hadr_sid_falls_back_to_resources_config(self):
        engine = RulesEngine()
        engine._resources_config_cache = {"available": True, "sid": "S4D"}
        assert engine._get_hadr_sid() == "S4D"

    def test_get_hadr_sid_from_installed_result_wins(self):
        engine = RulesEngine()
        engine._resources_config_cache = {"available": True, "sid": "FROM_CIB"}
        engine.results = [
            _result_with("CHK_HANA_INSTALLED", {"sid": "S4D"}),
        ]
        assert engine._get_hadr_sid() == "S4D"

    def test_detect_arch_type_none_without_agent_packages(self):
        engine = RulesEngine()
        engine.results = [
            _result_with("CHK_PACKAGE_CONSISTENCY", {"pacemaker_version": "2.1.7"}),
        ]
        assert engine._detect_hadr_arch_type() is None

    def test_detect_arch_type_angi_from_sap_hana_ha(self):
        from sap_cluster_checks.lib.hadr_provider.models import ArchType

        engine = RulesEngine()
        engine.results = [
            _result_with(
                "CHK_PACKAGE_CONSISTENCY",
                {"sap_hana_ha_version": "sap-hana-ha-2.7.0-1.el9.noarch"},
            )
        ]
        assert engine._detect_hadr_arch_type() == ArchType.ANGI


class TestEmptyExpectationsGuard:
    """Nice-to-have (external audit 2026-12-16): an empty expectations
    list passes vacuously - every case 'holds' without verifying
    anything. Such rules are skipped at load time; detection and
    custom_check rules are exempt."""

    def test_empty_expectations_is_skipped_with_warning(self, tmp_path, caplog):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_VACUOUS.yaml").write_text(
            VALID_RULE.replace(
                "expectations:\n    - key: quorate\n      operator: exists\n      message: no quorum\n",
                "expectations: []\n",
            )
        )
        engine = RulesEngine(rules_path=rules_dir)
        with caplog.at_level("WARNING", logger="sap_cluster_checks.rules.loader"):
            engine.load_rules()
        assert engine.rules == []
        assert "empty expectations" in caplog.text

    def test_detection_rule_without_expectations_loads(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_DETECT.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_DETECT").replace(
                "expectations:\n    - key: quorate\n      operator: exists\n      message: no quorum\n",
                "type: detection\n",
            )
        )
        engine = RulesEngine(rules_path=rules_dir)
        engine.load_rules()
        assert [r.check_id for r in engine.rules] == ["CHK_DETECT"]
