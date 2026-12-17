"""Tests for RulesEngine._validate_clone_max()."""

from sap_cluster_checks.rules.engine import (
    RulesEngine,
    RuleDefinition,
    CheckStatus,
    Severity,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.handlers.clone_max"


def _parsed(**overrides):
    """Build a parsed data dict with valid clone config defaults."""
    defaults = {
        "controller_clone_max": "4",
        "topology_clone_max": "4",
        "controller_clone_node_max": "1",
        "topology_clone_node_max": "1",
        "controller_interleave": "true",
        "topology_interleave": "true",
        "controller_promotable": "true",
    }
    defaults.update(overrides)
    return defaults


def _validate(parsed, rule=None):
    """Helper: call _validate_clone_max on a fresh engine."""
    engine = RulesEngine()
    if rule is None:
        rule = RuleDefinition(
            check_id="CHK_CLONE_CONFIG",
            description="Validate clone configuration",
            severity="CRITICAL",  # as the shipped CHK_CLONE_CONFIG
        )
    return engine._validate_clone_max(rule, parsed, "node1")


class TestValidConfig:
    def test_all_correct(self):
        result = _validate(_parsed())
        assert result.status == CheckStatus.PASSED
        assert "valid" in result.message.lower()

    def test_scale_up_valid(self):
        result = _validate(
            _parsed(
                controller_clone_max="2",
                topology_clone_max="2",
            )
        )
        assert result.status == CheckStatus.PASSED


class TestInvalidCloneNodeMax:
    def test_controller_clone_node_max_not_1(self):
        result = _validate(_parsed(controller_clone_node_max="2"))
        assert result.status == CheckStatus.FAILED
        assert "clone-node-max=2" in result.message

    def test_topology_clone_node_max_not_1(self):
        result = _validate(_parsed(topology_clone_node_max="3"))
        assert result.status == CheckStatus.FAILED
        assert "Topology" in result.message


class TestInvalidInterleave:
    def test_controller_interleave_not_true(self):
        result = _validate(_parsed(controller_interleave="false"))
        assert result.status == CheckStatus.FAILED
        assert "interleave=false" in result.message

    def test_topology_interleave_not_true(self):
        result = _validate(_parsed(topology_interleave="false"))
        assert result.status == CheckStatus.FAILED


class TestInvalidPromotable:
    def test_controller_promotable_not_true(self):
        result = _validate(_parsed(controller_promotable="false"))
        assert result.status == CheckStatus.FAILED
        assert "promotable=false" in result.message


class TestCloneMaxMismatch:
    def test_controller_topology_mismatch(self):
        result = _validate(_parsed(topology_clone_max="6"))
        assert result.status == CheckStatus.FAILED
        assert "mismatch" in result.message.lower()
        assert "Controller=4" in result.message
        assert "Topology=6" in result.message


class TestNoCloneConfig:
    """C25 (Review Round 2): the no-data branch failed OPEN - a CRITICAL
    validation reported PASSED when its data could not be read. Honest
    trichotomy: no SAPHana resources at all -> SKIPPED; SAPHana resources
    exist but the clone config is unreadable -> FAILED at the rule's
    severity; existence itself undeterminable -> FAILED, naming the
    missing source."""

    NO_DATA = _parsed(
        controller_clone_max=None,
        topology_clone_max=None,
        controller_clone_node_max=None,
        topology_clone_node_max=None,
        controller_interleave=None,
        topology_interleave=None,
        controller_promotable=None,
    )

    def _engine_with(self, resource_config):
        engine = RulesEngine()
        if resource_config is not None:
            engine.get_cluster_resources_config = lambda: resource_config
        return engine

    def _rule(self):
        return RuleDefinition(
            check_id="CHK_CLONE_CONFIG",
            description="Validate clone configuration",
            severity="CRITICAL",
        )

    def test_no_saphana_resources_is_skipped(self):
        engine = self._engine_with({"available": True, "sap_hana": {}})
        result = engine._validate_clone_max(self._rule(), dict(self.NO_DATA), "node1")
        assert result.status == CheckStatus.SKIPPED
        assert result.severity == Severity.INFO
        assert "not applicable" in result.message.lower(), (
            "a cluster without SAPHana resources has nothing to validate "
            "- honest SKIPPED, not PASSED"
        )

    def test_existing_saphana_with_unreadable_config_fails_critical(self):
        engine = self._engine_with(
            {"available": True, "sap_hana": {"cln_SAPHanaCon_HDB00": {"SID": "S4D"}}}
        )
        result = engine._validate_clone_max(self._rule(), dict(self.NO_DATA), "node1")
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL, (
            "SAPHana resources exist but the CRITICAL clone validation "
            "could not read their configuration - it must not pass silently"
        )
        assert "unreadable" in result.message.lower()

    def test_undeterminable_existence_fails_closed(self):
        # negative: no resource config available at all - fail closed
        # AND say why, instead of a silent PASSED
        engine = self._engine_with(None)  # keep real get_cluster_resources_config
        engine.get_cluster_resources_config = lambda: {"available": False}
        result = engine._validate_clone_max(self._rule(), dict(self.NO_DATA), "node1")
        assert result.status == CheckStatus.FAILED
        assert "undeterminable" in result.message.lower(), (
            "without usable resource data the check must fail closed and "
            "name the missing source, not pass silently"
        )

    def test_partial_clone_config(self):
        """Only controller config present, topology missing - the
        controller's own values still validate (T5: the old
        'status in (PASSED, FAILED)' membership assertion was
        tautological and pinned nothing)."""
        result = _validate(
            _parsed(
                topology_clone_max=None,
                topology_clone_node_max=None,
                topology_interleave=None,
            )
        )
        assert result.status == CheckStatus.PASSED, (
            "controller values are valid; the missing topology half "
            "is reported informationally, not as a failure: "
            f"{result.status} {result.message}"
        )


class TestEmptyStringValues:
    def test_empty_clone_max_treated_as_missing(self):
        result = _validate(
            _parsed(
                controller_clone_max="",
                topology_clone_max="",
            )
        )
        # Empty strings are missing values -> the C25 no-data
        # trichotomy applies: a fresh engine with no resource data
        # reports FAILED-undeterminable (the old dual-membership
        # assertion masked this honest outcome)
        assert result.status == CheckStatus.FAILED
        assert "undeterminable" in result.message.lower()

    def test_empty_interleave_treated_as_not_configured(self):
        """Empty string interleave is treated same as None - not validated."""
        result = _validate(_parsed(controller_interleave=""))
        assert result.status == CheckStatus.PASSED


class TestMultipleIssues:
    def test_multiple_issues_combined(self):
        result = _validate(
            _parsed(
                topology_clone_max="6",
                controller_clone_node_max="2",
                controller_interleave="false",
            )
        )
        assert result.status == CheckStatus.FAILED
        assert "clone-node-max=2" in result.message
        assert "interleave=false" in result.message
        assert "mismatch" in result.message.lower()

    def test_failed_result_carries_the_rule_severity(self):
        """F-8 (re-review 2026-12-17): a real misconfiguration was a
        hardcoded WARNING while unreadable data failed CRITICAL."""
        result = _validate(_parsed(controller_clone_node_max="2"))
        assert result.severity == Severity.CRITICAL
