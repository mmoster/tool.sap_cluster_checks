"""--try-rule: drive ONE rule YAML through the real engine, offline.

    sap-hc --try-rule RULE.yaml                     run the rule's acceptance cases
    sap-hc --try-rule RULE.yaml --rule-input FILE   evaluate captured command output
    sap-hc --try-rule RULE.yaml --rule-input -      ... read from stdin

The rule file may live anywhere, so a rule author or reviewer can edit
a copy (an operator, a regex, a severity) and watch the verdicts
change without touching the installation. Nothing is executed on any
host: the live command is answered with the given text, exactly as in
the CI acceptance harness (tests/rules/test_acceptance.py), which uses
run_rule_on_text and case_mismatches from this module - one definition
of "a case holds" for the tool and for CI.
"""

import json
import sys
from pathlib import Path
from typing import List

import yaml

from ..rules.engine import CheckResult, CheckStatus, RuleDefinition, RulesEngine, Severity
from ..rules.loader import rule_definition_from_yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "schema" / "rule.schema.json"
FIXTURES_DIR = REPO_ROOT / "tests" / "rules" / "fixtures"


def rule_from_yaml(data: dict) -> RuleDefinition:
    """A RuleDefinition from parsed rule YAML (same fields as the loader)."""
    # The core fields are REQUIRED here (a broken file must exit 2,
    # not silently get the loader's defaults); the mapping itself is
    # the loader's (M1.6: one definition, no field drift)
    for key in (
        "check_id",
        "severity",
        "description",
        "source_definitions",
        "parser",
        "validation_logic",
    ):
        if not data.get(key):
            raise KeyError(key)
    return rule_definition_from_yaml(data)


def run_rule_on_text(rule: RuleDefinition, text: str, engine: RulesEngine = None) -> CheckResult:
    """Evaluate one rule on one node whose live command printed text.

    The preflight probe ('command -v X ...') answers OK; every other
    command returns text verbatim. No host is contacted.
    """
    engine = engine or RulesEngine()

    def fake_exec(cmd, node, method, user=None, **kwargs):
        if cmd.startswith("command -v "):
            return True, "OK"
        return True, text

    engine._execute_command = fake_exec
    return engine._run_check_on_node(rule, "acceptance", method="ssh")


def case_mismatches(result: CheckResult, expect: dict) -> List[str]:
    """Why result does not meet an acceptance case's expect block
    (empty list = the case holds)."""
    problems = []
    if result.status != CheckStatus[expect["status"]]:
        problems.append(
            f"expected {expect['status']}, got {result.status.value} "
            f"with message {result.message!r}"
        )
    if "severity" in expect and result.severity != Severity[expect["severity"]]:
        problems.append(f"expected severity {expect['severity']}, got {result.severity.value}")
    parsed = (result.details or {}).get("parsed", {})
    for key, value in (expect.get("parsed") or {}).items():
        if key not in parsed:
            problems.append(f"parsed output lacks {key!r}; parsed={parsed}")
        elif parsed[key] != value:
            problems.append(f"parsed[{key!r}] is {parsed[key]!r}, expected {value!r}")
    message = result.message or ""
    for needle in expect.get("message_contains", []):
        if needle not in message:
            problems.append(f"message {message!r} lacks {needle!r}")
    for needle in expect.get("not_message_contains", []):
        if needle in message:
            problems.append(f"message {message!r} must not contain {needle!r}")
    return problems


def resolve_case_input(check_id: str, case: dict, fixtures_dir: Path = FIXTURES_DIR) -> str:
    """A case's input text: inline 'input' or 'input_file' under
    tests/rules/fixtures/<check_id>/."""
    if "input" in case:
        return case["input"]
    path = Path(fixtures_dir) / check_id / case["input_file"]
    if not path.is_file():
        raise FileNotFoundError(f"input_file {path} does not exist")
    return path.read_text(encoding="utf-8")


def _validate_schema(data: dict) -> bool:
    """Schema check when jsonschema and the schema file are available
    (a git checkout); prints the outcome, False only when INVALID."""
    try:
        import jsonschema
    except ImportError:
        print("schema: skipped (jsonschema not installed)")
        return True
    if not SCHEMA_PATH.is_file():
        print(f"schema: skipped ({SCHEMA_PATH} not found)")
        return True
    try:
        jsonschema.validate(data, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    except jsonschema.ValidationError as e:
        print(f"schema: INVALID - {e.message}")
        return False
    print("schema: valid")
    return True


def run_try_rule(rule_path: str, input_path: str = None, fixtures_dir: Path = FIXTURES_DIR) -> int:
    """Entry point for --try-rule. Exit code: 0 all cases hold (or the
    input was evaluated), 1 a case failed or the rule has no cases,
    2 the rule file is unreadable or schema-invalid."""
    try:
        data = yaml.safe_load(Path(rule_path).read_text(encoding="utf-8"))
        rule = rule_from_yaml(data)  # replaced by the loader result below
    except (OSError, yaml.YAMLError, KeyError, TypeError) as e:
        print(f"[ERROR] cannot load rule {rule_path}: {e}")
        return 2
    if not _validate_schema(data):
        return 2

    # F-16 (re-review 2026-12-17): --try-rule mapped the YAML itself,
    # so it OKed rules the real loader drops (unknown severity, empty
    # expectations, unknown custom_check) - the loader decision is the
    # authority. Run it on a scratch dir; its warnings are printed.
    import tempfile

    from ..rules.engine import RulesEngine

    name = Path(rule_path).name
    if not name.startswith("CHK_"):
        name = f"CHK_{name}"
    with tempfile.TemporaryDirectory() as tmp:
        rules_dir = Path(tmp) / "rules"
        rules_dir.mkdir()
        (rules_dir / name).write_text(Path(rule_path).read_text(encoding="utf-8"), "utf-8")
        import logging as _logging

        captured = []

        class _Capture(_logging.Handler):
            def emit(self, record):
                captured.append(record.getMessage())

        handler = _Capture(level=_logging.WARNING)
        lg = _logging.getLogger("sap_cluster_checks.rules.loader")
        lg.addHandler(handler)
        try:
            loaded = RulesEngine(rules_path=str(rules_dir)).load_rules()
        finally:
            lg.removeHandler(handler)
        for msg in captured:
            print(f"  loader: {msg}")
        if not loaded:
            print("[ERROR] the rule loader drops this rule (see 'loader:' above)")
            return 2
        rule = loaded[0]

    if input_path:
        text = sys.stdin.read() if input_path == "-" else Path(input_path).read_text()
        r = run_rule_on_text(rule, text)
        print(f"\n{rule.check_id}: {r.status.value} ({r.severity.value})")
        print(f"  message: {r.message}")
        print(f"  parsed:  {(r.details or {}).get('parsed')}")
        return 0

    cases = data.get("acceptance") or []
    if not cases:
        print(f"{rule.check_id}: no acceptance cases in this rule")
        return 1
    failed = 0
    for case in cases:
        try:
            text = resolve_case_input(rule.check_id, case, fixtures_dir)
        except FileNotFoundError as e:
            problems, r = [str(e)], None
        else:
            r = run_rule_on_text(rule, text)
            problems = case_mismatches(r, case["expect"])
        failed += bool(problems)
        verdict = f"{r.status.value} {r.severity.value}" if r else "no input"
        print(f"  {'FAIL' if problems else 'OK  '} {case['case']:<50} -> {verdict}")
        for p in problems:
            print(f"       {p}")
    print(f"\n{len(cases) - failed}/{len(cases)} cases as specified")
    return 1 if failed else 0
