"""Review plan V1: every module of the rules engine has its own test
file, named test_rules_<module>*.py, that declares MODULE_UNDER_TEST.

A reviewer of rules/scopes.py finds its tests by name. A new module
without a test file, or a declaration pointing at a module that no
longer exists, turns this test red.
"""

import importlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "sap_cluster_checks" / "rules"
DECL = re.compile(r'^MODULE_UNDER_TEST = "([\w.]+)"', re.M)


def _declared():
    found = {}
    for f in sorted((ROOT / "tests" / "unit").glob("test_rules_*.py")):
        m = DECL.search(f.read_text(encoding="utf-8"))
        if m:
            found.setdefault(m.group(1), []).append(f.name)
    return found


def _modules():
    mods = []
    for p in sorted(RULES.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(ROOT).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
            if parts == ["sap_cluster_checks", "rules"]:
                continue  # empty package marker
        mods.append(".".join(parts))
    return mods


def test_every_rules_module_has_a_test_file():
    declared = _declared()
    missing = [m for m in _modules() if m not in declared]
    assert not missing, f"rules modules without a test_rules_*.py declaring them: {missing}"


def test_every_declaration_names_an_existing_module():
    for mod, files in _declared().items():
        importlib.import_module(mod)  # raises on a stale declaration
        assert mod in _modules(), f"{files} declare {mod}, which is not a rules module"
