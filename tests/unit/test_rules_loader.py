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
version: "1.0"
description: A valid rule for loading tests
severity: WARNING
enabled: true
source_definitions:
  live_cmd: crm_mon -1
parser:
  type: regex
  search_patterns:
    - name: quorate
      regex: Quorate
      group: 0
validation_logic:
  scope: per_node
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
        # Schema-valid detection rule: the F3 schema guard (2026-12-18)
        # is the loader's last gate, so fixtures that must LOAD have to
        # satisfy schema/rule.schema.json like real rules do.
        (rules_dir / "CHK_DETECT.yaml").write_text(
            "check_id: CHK_DETECT\nversion: '1.0'\ndescription: detection rule\n"
            "severity: INFO\nenabled: true\nsource_definitions:\n  live_cmd: /usr/bin/true\n"
            "parser:\n  type: regex\n  search_patterns:\n    - name: k\n"
            "      regex: 'k: (\\S+)'\n      group: 1\n"
            "validation_logic:\n  scope: node\n  type: detection\n"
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


class TestSchemaGuard:
    """F3 (architecture review 2026-12-18): the loader validates every
    candidate against schema/rule.schema.json as its LAST gate - after
    the incremental guards, so those keep their precise messages. A
    malformed rule (typo'd key, wrong shape, missing required field)
    is skipped with the schema's message instead of surfacing as a
    generic runtime failure."""

    def test_schema_invalid_rule_is_skipped_with_named_reason(self, tmp_path, caplog):
        import logging

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        # Typo'd key: 'search_paterns' passes every incremental guard
        # (valid severity, non-empty expectations, no custom_check) -
        # only the schema contract catches it.
        (rules_dir / "CHK_TYPO.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_TYPO").replace(
                "search_patterns", "search_paterns"
            )
        )
        (rules_dir / "CHK_GOOD.yaml").write_text(VALID_RULE)

        engine = RulesEngine(rules_path=str(rules_dir))
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.rules.loader"):
            rules = engine.load_rules()

        assert [r.check_id for r in rules] == ["CHK_TEST_ONE"], (
            "a schema-invalid rule must not load when its schema-valid neighbor does"
        )
        assert "schema-invalid" in caplog.text
        assert "search_paterns" in caplog.text, "the warning names the offending key"

    def test_guard_degrades_gracefully_without_jsonschema(self, tmp_path, monkeypatch):
        """Without jsonschema (or the schema file, as in a wheel
        install) the guard skips silently and the incremental guards
        remain the only defense - the same rule then loads and runs
        fail-closed at runtime instead of being dropped."""
        import sap_cluster_checks.rules.loader as loader

        monkeypatch.setattr(loader, "_schema_validator", False)
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_TYPO.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_TYPO").replace(
                "search_patterns", "search_paterns"
            )
        )

        engine = RulesEngine(rules_path=str(rules_dir))
        rules = engine.load_rules()
        assert [r.check_id for r in rules] == ["CHK_TYPO"]

    def test_incremental_guards_fire_before_the_schema_guard(self, tmp_path, caplog):
        """Ordering contract: the specific guards (here: empty
        expectations) keep their precise messages because they run
        before the schema guard."""
        import logging

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_VACUOUS.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_VACUOUS").replace(
                "expectations:\n    - key: quorate\n      operator: exists\n      message: no quorum\n",
                "expectations: []\n",
            )
        )
        engine = RulesEngine(rules_path=str(rules_dir))
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.rules.loader"):
            engine.load_rules()
        assert "empty expectations" in caplog.text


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

    def test_remediation_travels_from_the_rule_yaml(self, tmp_path):
        """The rule's remediation hint maps onto RuleDefinition (follow-up
        to the 2026-12-18 architecture review): the report step
        serializes it into every result of the analysis YAML, so the
        PDF renders it from the file alone."""
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "CHK_WITH_HINT.yaml").write_text(
            VALID_RULE.replace("CHK_TEST_ONE", "CHK_WITH_HINT")
            + "remediation: Run 'corosync-quorumtool -s' and inspect ring 0.\n"
        )
        engine = RulesEngine(rules_path=str(rules_dir))
        rules = engine.load_rules()
        assert rules[0].remediation == "Run 'corosync-quorumtool -s' and inspect ring 0."
