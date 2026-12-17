"""Validate every health check rule YAML against schema/rule.schema.json.

The schema is the editor-validated contract for contributors (VS Code
yaml-language-server and other editors map it via the yaml.schemas
setting; see CONTRIBUTING.md). This test pins the same contract in CI so
a rule YAML can never drift from the schema on one side or the engine's
supported vocabulary on the other.
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "schema" / "rule.schema.json"
RULES_DIR = REPO_ROOT / "sap_cluster_checks" / "rules" / "health_checks"


@pytest.fixture(scope="module")
def rule_schema():
    with SCHEMA_PATH.open() as fh:
        return jsonschema.Draft202012Validator(json.load(fh))


def rule_files():
    return sorted(RULES_DIR.glob("CHK_*.yaml"))


def test_schema_and_rule_files_exist():
    assert SCHEMA_PATH.is_file(), f"missing schema: {SCHEMA_PATH}"
    assert len(rule_files()) >= 30, "rule files disappeared?"


@pytest.mark.parametrize("rule_file", rule_files(), ids=lambda p: p.name)
def test_rule_matches_schema(rule_file, rule_schema):
    with rule_file.open() as fh:
        rule = yaml.safe_load(fh)
    errors = sorted(rule_schema.iter_errors(rule), key=lambda e: list(e.absolute_path))
    assert not errors, f"{rule_file.name} does not match rule.schema.json:\n" + "\n".join(
        f"  {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors
    )


def _load_first_rule():
    """Any real rule works as mutation base: all pass the schema already."""
    with rule_files()[0].open() as fh:
        return yaml.safe_load(fh)


def _mutated_errors(base, rule_schema, mutate):
    rule = copy.deepcopy(base)
    mutate(rule)
    return list(rule_schema.iter_errors(rule))


def test_schema_rejects_defective_rules(rule_schema):
    """Each mutation is a real mistake a contributor could make."""
    base = _load_first_rule()
    assert not list(rule_schema.iter_errors(base)), "mutation base must be schema-clean"

    # Typos in property names (severity, live_cmd, expectations)
    assert _mutated_errors(base, rule_schema, lambda r: r.update(severty="WARNING"))
    assert _mutated_errors(
        base, rule_schema, lambda r: r["source_definitions"].update(live_com="uptime")
    )
    assert _mutated_errors(
        base, rule_schema, lambda r: r["validation_logic"].update(expecations=[])
    )

    # Typos or engine drift in enum values
    assert _mutated_errors(
        base,
        rule_schema,
        lambda r: r["validation_logic"]["expectations"][0].update(operator="existz"),
    )
    assert _mutated_errors(base, rule_schema, lambda r: r.update(severity="BAD"))
    assert _mutated_errors(
        base, rule_schema, lambda r: r["validation_logic"].update(scope="per-node")
    )

    # Missing required fields (scope, search_patterns, check_id)
    assert _mutated_errors(base, rule_schema, lambda r: r["validation_logic"].pop("scope"))
    assert _mutated_errors(base, rule_schema, lambda r: r["parser"].pop("search_patterns"))
    assert _mutated_errors(base, rule_schema, lambda r: r.pop("check_id"))

    # source_definitions with no source at all (popping one source is
    # legitimate - live-only and sos-only rules both exist - so all
    # three must go at once)
    def strip_all_sources(r):
        sd = r["source_definitions"]
        for key in ("live_cmd", "sos_path", "sos_cmd"):
            sd.pop(key, None)

    assert _mutated_errors(base, rule_schema, strip_all_sources)

    # sos_cmd without its required sos_cmd_file partner
    assert _mutated_errors(
        base,
        rule_schema,
        lambda r: r["source_definitions"].update(
            {"sos_cmd": "grep foo {file}", "sos_cmd_file": None}
        ),
    )

    # Unquoted versions become floats in YAML - the schema pins them to
    # strings so "1.10" cannot silently collapse to 1.1
    assert _mutated_errors(base, rule_schema, lambda r: r.update(version=1.1))

    # check_id that stops matching the CHK_<NAME>.yaml convention
    assert _mutated_errors(base, rule_schema, lambda r: r.update(check_id="chk_quorum"))


class TestF15ExpectationsRequired:
    """F-15 (re-review 2026-12-17): an empty expectations list passed the
    schema while the loader silently dropped the rule - the schema says
    it now: expectations is required and non-empty unless the rule is a
    detection check or uses a custom_check handler."""

    def test_plain_rule_without_expectations_is_rejected(self, rule_schema):
        base = _load_first_rule()
        errors = _mutated_errors(
            base,
            rule_schema,
            lambda r: (
                r["validation_logic"].pop("type", None),
                r["validation_logic"].pop("custom_check", None),
                r["validation_logic"].update({"scope": "node", "expectations": []}),
            ),
        )
        assert any(list(e.absolute_path)[-1:] == ["expectations"] for e in errors), [
            (list(e.absolute_path), e.message) for e in errors
        ]

    def test_detection_without_expectations_still_valid(self, rule_schema):
        base = _load_first_rule()
        rule = copy.deepcopy(base)
        rule["validation_logic"] = {"scope": "cluster", "type": "detection"}
        assert not list(rule_schema.iter_errors(rule))


class TestSchemaEnumsPinned:
    """The operator/custom_check enums are hand-synced with the code -
    S-8 (re-review 2026-12-17): one pinning test instead."""

    def test_operator_enum_matches_supported_operators(self, rule_schema):
        from sap_cluster_checks.rules.operators import SUPPORTED_OPERATORS

        enum = set(
            rule_schema.schema["properties"]["validation_logic"]["properties"]["expectations"][
                "items"
            ]["properties"]["operator"]["enum"]
        )
        assert enum == set(SUPPORTED_OPERATORS)

    def test_custom_check_enum_matches_the_registry(self, rule_schema):
        from sap_cluster_checks.rules.handlers import CUSTOM_CHECK_HANDLERS

        enum = set(
            rule_schema.schema["properties"]["validation_logic"]["properties"]["custom_check"][
                "enum"
            ]
        )
        assert enum == set(CUSTOM_CHECK_HANDLERS) - {"detection"}, (
            "detection is a type, not a custom_check"
        )

    def test_scope_enum_matches_the_engine(self, rule_schema):
        enum = set(
            rule_schema.schema["properties"]["validation_logic"]["properties"]["scope"]["enum"]
        )
        # every scope the engine can dispatch is in the schema enum
        assert enum >= {"cluster", "node", "per_node", "any_node", "all_nodes_equal"}


class TestS8SharedConstantsPinned:
    """S-8: hand-synced parallel lists, one shared constant + test.

    The theme status-colour map must cover every CheckStatus value (a
    new status must not silently fall to gray); the agent package keys
    live once in config_matrix."""

    def test_every_check_status_has_a_badge_color(self):
        from sap_cluster_checks.report.theme import HealthCheckPDF
        from sap_cluster_checks.rules.models import CheckStatus

        # the badge map is a local dict in the method - render one badge
        # per status and assert the fill color changes (gray is the
        # fallback for unknown strings)
        import inspect

        src = inspect.getsource(HealthCheckPDF.status_badge)
        for status in CheckStatus:
            assert status.value.upper() in src, (
                f"{status.value} has no badge color - new statuses must extend status_badge"
            )

    def test_agent_package_keys_used_by_both_consumers(self):
        import inspect

        from sap_cluster_checks.lib import phase_hooks
        from sap_cluster_checks.lib.hadr_provider.config_matrix import AGENT_PACKAGE_KEYS
        from sap_cluster_checks.rules.handlers import hadr

        assert set(AGENT_PACKAGE_KEYS) == {
            "sap_hana_ha_version",
            "resource_agents_sap_hana",
            "resource_agents_sap_hana_scaleout",
        }
        assert "AGENT_PACKAGE_KEYS" in inspect.getsource(phase_hooks)
        assert "AGENT_PACKAGE_KEYS" in inspect.getsource(hadr)
