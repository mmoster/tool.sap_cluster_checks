"""CHK_SETUP_VALIDATION: the stonith-action VALUE must be 'reboot' (P3 2/4).

'off'/'poweroff' can fence a node without a reboot - the peer believes
it died while it still runs. Captured shapes: 'stonith-action=reboot
(default)' (pcs property config --all, real sosreport), modern
'stonith-action: reboot', and 'stonith-action=off'. Absent passes:
the Pacemaker default is 'reboot'.
"""

from pathlib import Path

import yaml

from tool.sap_cluster_checks.rules.engine import RulesEngine

RULES_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "tool"
    / "sap_cluster_checks"
    / "rules"
    / "health_checks"
)


def _rule_config():
    with open(RULES_DIR / "CHK_SETUP_VALIDATION.yaml") as f:
        return yaml.safe_load(f)


def _parse(output):
    return RulesEngine()._parse_output(output, _rule_config()["parser"])


def _failures(parsed):
    engine = RulesEngine()
    failed = []
    for exp in _rule_config()["validation_logic"]["expectations"]:
        if exp.get("key") != "stonith_action":
            continue
        passed, message, _ = engine._evaluate_expectation(parsed, exp)
        if not passed:
            failed.append(message)
    return failed


class TestParser:
    def test_pcs_property_config_all_shape(self):
        parsed = _parse("Cluster Properties:\n  stonith-action=reboot (default)\n")
        assert parsed["stonith_action"] == "reboot"

    def test_modern_colon_shape(self):
        parsed = _parse("stonith-action: reboot\n")
        assert parsed["stonith_action"] == "reboot"

    def test_off_value_captured(self):
        parsed = _parse("stonith-action=off\n")
        assert parsed["stonith_action"] == "off"

    def test_absent_is_none(self):
        parsed = _parse("=== CLUSTER PROPERTIES ===\n(nothing here)")
        assert parsed.get("stonith_action") is None


class TestValidation:
    def test_reboot_passes(self):
        assert _failures({"stonith_action": "reboot"}) == []

    def test_absent_passes(self):
        assert _failures({}) == []

    def test_off_fails_actionable(self):
        failed = _failures({"stonith_action": "off"})
        assert failed and "pcs property set stonith-action=reboot" in failed[0]

    def test_poweroff_fails(self):
        failed = _failures({"stonith_action": "poweroff"})
        assert failed and "poweroff" in failed[0]
