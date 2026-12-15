"""Acceptance harness: executes every rule's acceptance cases.

The review unit for a check extension is the rule YAML: specification
(parser, expectations) and evidence (acceptance cases) in one file
(reviewability design, docs/superpowers/specs/2026-12-15-reviewability-design.md).
This module is the CI side of that contract: it feeds each case's
input through the REAL loader, parser, and validation logic and
asserts the expected outcome - a reviewer reads the YAML, CI proves
it.

Contract: cases prove the per-node check behavior (parse +
expectations). Scope aggregation (cluster failover, all_nodes_equal)
keeps its dedicated unit tests; multi-node cases are a deferred
extension. Context-dependent custom handlers (CHK_HADR_HOOKS) prove
their GUARD paths here; their full validation keeps its dedicated
tests. The acceptance gate below is ACTIVE (maintainer decision
2026-12-15: activate after full migration): every enabled rule must
carry at least one case.
"""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = REPO_ROOT / "sap_cluster_checks" / "rules" / "health_checks"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _collect_cases():
    """Every acceptance case of every rule, as pytest params."""
    cases = []
    for rule_file in sorted(RULES_DIR.glob("CHK_*.yaml")):
        rule = yaml.safe_load(rule_file.read_text(encoding="utf-8"))
        for case in rule.get("acceptance") or []:
            cases.append(pytest.param(rule_file.stem, case, id=f"{rule_file.stem}/{case['case']}"))
    return cases


def pytest_generate_tests(metafunc):
    if {"rule_id", "case"} <= set(metafunc.fixturenames):
        metafunc.parametrize("rule_id,case", _collect_cases())


def test_acceptance(rule_id, case):
    """One rule, one input, one expected outcome - spec is proof.

    The rule comes through the REAL loader; evaluation and the case
    comparison are the ones sap-hc --try-rule uses (lib/try_rule.py),
    so the tool and CI agree on when a case holds.
    """
    from sap_cluster_checks.lib.try_rule import (
        case_mismatches,
        resolve_case_input,
        run_rule_on_text,
    )
    from sap_cluster_checks.rules.engine import RulesEngine

    engine = RulesEngine()
    engine.load_rules()
    rule = next(r for r in engine.rules if r.check_id == rule_id)

    text = resolve_case_input(rule_id, case, FIXTURES_DIR)
    result = run_rule_on_text(rule, text, engine)
    problems = case_mismatches(result, case["expect"])
    assert not problems, "; ".join(problems)


def test_case_names_are_unique_per_rule():
    """Duplicate case names would silently overwrite test ids."""
    for rule_file in sorted(RULES_DIR.glob("CHK_*.yaml")):
        rule = yaml.safe_load(rule_file.read_text(encoding="utf-8"))
        names = [c["case"] for c in rule.get("acceptance") or []]
        assert len(names) == len(set(names)), f"{rule_file.stem}: duplicate case names"


def test_every_enabled_rule_has_acceptance_cases():
    """The acceptance gate (maintainer decision 2026-12-15: active after
    full migration). A rule without evidence is not reviewable from its
    file alone - spec and evidence must travel together."""
    missing = []
    for rule_file in sorted(RULES_DIR.glob("CHK_*.yaml")):
        rule = yaml.safe_load(rule_file.read_text(encoding="utf-8"))
        if rule.get("enabled", True) and not rule.get("acceptance"):
            missing.append(rule_file.stem)
    assert not missing, (
        f"Rules without acceptance cases: {missing}. Every enabled rule "
        "carries spec + evidence in one file (reviewability design); add "
        "at least one case per rule."
    )
