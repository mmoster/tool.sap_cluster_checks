"""Docs and manifest consistency pins.

Keeps the README check count, the dispatch manifest, the rule
directory, and the extending guide in sync so they cannot drift
silently:

- the "N Built-in Health Checks" claim in README.md equals the number of
  unique checks dispatched in check_dispatch.yaml
- every dispatched check_id has a rule YAML file
- rule YAML files that are NOT dispatched must be listed in
  KNOWN_UNDISPATCHED (adding a new orphan fails here and forces an
  explicit decision: dispatch it or document it)
- the check inventory table in docs/EXTENDING_HEALTH_CHECKS.md (count,
  severities, descriptions) equals the rule YAMLs - the table listed
  22 of 31 checks before this pin existed
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = REPO_ROOT / "sap_cluster_checks" / "rules" / "health_checks"
DISPATCH_FILE = REPO_ROOT / "sap_cluster_checks" / "rules" / "check_dispatch.yaml"
README_FILE = REPO_ROOT / "README.md"
EXTENDING_FILE = REPO_ROOT / "docs" / "EXTENDING_HEALTH_CHECKS.md"

# Rule files that intentionally exist without a dispatch entry.
# Extend this list ONLY with a comment explaining why the check is not
# dispatched (see the known follow-ups in the project memory).
KNOWN_UNDISPATCHED: set = set()
# (empty - every rule is dispatched; CHK_SBD_WATCHDOG joined behind the
# sbd_fencing_in_use gate on 2026-12-10)


def _dispatched_check_ids():
    with open(DISPATCH_FILE) as f:
        manifest = yaml.safe_load(f)
    ids = set()
    for step in manifest.get("steps", {}).values():
        for phase in step.get("phases", []):
            for check in phase.get("checks", []):
                check_id = check["check_id"]
                assert check_id not in ids, f"{check_id} dispatched twice"
                ids.add(check_id)
    return ids


def _rule_file_ids():
    return {p.stem for p in RULES_DIR.glob("CHK_*.yaml")}


def _readme_check_count():
    text = README_FILE.read_text()
    marker = " Built-in Health Checks"
    for line in text.splitlines():
        if marker in line and "**" in line:
            # Line shape: "- **27 Built-in Health Checks**: ..."
            prefix = line.split(marker)[0]
            digits = "".join(ch for ch in prefix if ch.isdigit())
            return int(digits)
    raise AssertionError(f"No check-count claim found in {README_FILE.name}")


def test_readme_check_count_matches_dispatch():
    dispatched = _dispatched_check_ids()
    claimed = _readme_check_count()
    assert claimed == len(dispatched), (
        f"README claims {claimed} built-in checks but check_dispatch.yaml "
        f"dispatches {len(dispatched)}: {sorted(dispatched)}"
    )


def test_readme_has_no_stale_numeric_check_mentions():
    """The one pinned count is line 74's 'N Built-in Health Checks'.

    Every other 'N health checks' wording in the README drifts silently
    (22 survived two count bumps). Numeric mentions elsewhere are
    forbidden; use 'all (built-in) health checks' instead.
    """
    import re as _re

    text = README_FILE.read_text()
    pattern = _re.compile(r"\b(\d{1,2})\s+(?:built-in\s+)?health\s+checks?\b", _re.IGNORECASE)
    numeric = [(m.start(), m.group(0)) for m in pattern.finditer(text)]
    pinned = _re.search(r"\*\*(\d+)\s+Built-in Health Checks\*\*", text)
    assert pinned, "the pinned '**N Built-in Health Checks**' feature line went missing"
    for pos, phrase in numeric:
        line = text.count("\n", 0, pos) + 1
        if line != text.count("\n", 0, pinned.start()) + 1:
            raise AssertionError(
                f"README line {line} hard-codes a check count: {phrase!r}. "
                f"Use non-numeric wording or update the pinned feature line."
            )


def test_every_dispatched_check_has_a_rule_file():
    dispatched = _dispatched_check_ids()
    on_disk = _rule_file_ids()
    missing = dispatched - on_disk
    assert not missing, f"Dispatched checks without a rule YAML: {sorted(missing)}"


def test_undispatched_rule_files_are_known():
    dispatched = _dispatched_check_ids()
    on_disk = _rule_file_ids()
    orphans = on_disk - dispatched
    unexpected = orphans - KNOWN_UNDISPATCHED
    assert not unexpected, (
        f"Rule files without a dispatch entry: {sorted(unexpected)}. "
        f"Either add them to check_dispatch.yaml or extend KNOWN_UNDISPATCHED "
        f"with a justification."
    )
    stale = KNOWN_UNDISPATCHED - on_disk
    assert not stale, f"KNOWN_UNDISPATCHED lists files that no longer exist: {sorted(stale)}"


def test_rule_operators_are_supported():
    """Every operator used in a rule YAML must be one the engine knows.

    A typo like ``operator: exits`` would fail closed at runtime with
    'Unknown operator' - this test catches it at CI time instead.
    """
    from sap_cluster_checks.rules.operators import SUPPORTED_OPERATORS

    unknown = {}
    for rule_file in sorted(RULES_DIR.glob("CHK_*.yaml")):
        with open(rule_file) as f:
            rule = yaml.safe_load(f)
        for expectation in rule.get("validation_logic", {}).get("expectations", []):
            operator = expectation.get("operator")
            if operator is not None and operator not in SUPPORTED_OPERATORS:
                unknown.setdefault(rule_file.stem, set()).add(operator)
    assert not unknown, (
        f"Unknown operators in rule YAMLs: { {k: sorted(v) for k, v in unknown.items()} }"
    )


def _rule_inventory():
    """check_id -> (severity, description) from the rule YAMLs."""
    inventory = {}
    for rule_file in sorted(RULES_DIR.glob("CHK_*.yaml")):
        with open(rule_file) as f:
            rule = yaml.safe_load(f)
        inventory[rule["check_id"]] = (rule["severity"], rule["description"])
    return inventory


def _extending_doc_table():
    """check_id -> (severity, description) from the table rows in
    docs/EXTENDING_HEALTH_CHECKS.md."""
    import re as _re

    row_re = _re.compile(r"^\|\s*`(CHK_[A-Z0-9_]+)`\s*\|\s*([A-Z]+)\s*\|\s*(.+?)\s*\|$")
    table = {}
    for line in EXTENDING_FILE.read_text(encoding="utf-8").splitlines():
        m = row_re.match(line)
        if m:
            assert m.group(1) not in table, f"{m.group(1)} listed twice in the table"
            table[m.group(1)] = (m.group(2), m.group(3))
    return table


def test_extending_doc_check_table_matches_rules():
    """The extending guide's check inventory is review orientation: a
    reviewer who cannot see the repository must be able to trust it.

    The table listed 22 of 31 checks (and stale descriptions) before
    this pin existed. Every row is now compared against the rule YAMLs
    - a new rule without a table row, a removed rule with a leftover
    row, or a changed severity/description without a doc update turns
    the pipeline red with the exact diff to make.
    """
    expected = _rule_inventory()
    listed = _extending_doc_table()
    assert listed, "the check inventory table went missing from docs/EXTENDING_HEALTH_CHECKS.md"

    missing = sorted(set(expected) - set(listed))
    assert not missing, (
        f"Checks missing from the EXTENDING_HEALTH_CHECKS.md table: {missing}. "
        f"Add one table row per rule (pinned against the rule YAMLs)."
    )
    stale = sorted(set(listed) - set(expected))
    assert not stale, (
        f"Table rows without a rule YAML: {stale}. Remove them from "
        f"docs/EXTENDING_HEALTH_CHECKS.md."
    )
    for check_id, (severity, description) in expected.items():
        listed_row = listed[check_id]
        assert listed_row[0] == severity, (
            f"{check_id}: table says severity {listed_row[0]}, rule YAML says "
            f"{severity} - refresh the table row"
        )
        assert listed_row[1] == description, (
            f"{check_id}: table description drifted from the rule YAML. "
            f"Table: {listed_row[1]!r}. YAML: {description!r}"
        )


def test_extending_doc_check_count_matches_rules():
    """The 'Currently **N checks**' sentence must state the real count."""
    import re as _re

    text = EXTENDING_FILE.read_text(encoding="utf-8")
    m = _re.search(r"Currently \*\*(\d+) checks\*\* are defined", text)
    assert m, "EXTENDING_HEALTH_CHECKS.md lost its 'Currently **N checks**' count"
    real = len(list(RULES_DIR.glob("CHK_*.yaml")))
    assert int(m.group(1)) == real, (
        f"EXTENDING_HEALTH_CHECKS.md claims {m.group(1)} checks but the rule "
        f"directory has {real} - refresh the count and the table"
    )


def test_release_references_match_package_version():
    """Release-staleness pins (improvements plan rev 4, P1).

    Two documents went stale RIGHT AFTER each release - twice:
    SECURITY.md's supported-versions table ('2.2.x (main)' while main
    shipped 3.1.0) and the README's pinned-wheel example (pointing at
    the previous release's wheel). Both now fail CI when they drift
    from version.py, so a release authored without touching them
    turns the pipeline red instead of shipping stale docs.
    """
    from sap_cluster_checks.version import __version__

    major = __version__.split(".")[0]

    # SECURITY.md's supported-versions table must name the CURRENT major
    security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    table_line = next((line for line in security.splitlines() if "(`main`)" in line), None)
    assert table_line, "SECURITY.md supported-versions table needs an '(main)' row"
    assert table_line.startswith(f"| {major}.x (`main`)"), (
        f"SECURITY.md says {table_line!r} but the package version is "
        f"{__version__} - refresh the supported-versions table (it went "
        "stale after releases twice before)"
    )

    # The README's pinned-wheel example must reference the CURRENT
    # release: GitHub's releases/latest/download needs the exact asset
    # filename (which carries the version), so the evergreen URL that
    # used to be pinned here 404'd. The version-pinned URL goes stale
    # on every release instead - so it is pinned against version.py
    # here, the same mechanism as the SECURITY.md table above.
    readme = README_FILE.read_text(encoding="utf-8")
    import re

    wheel_urls = re.findall(r"releases/download/v([\d.]+)/sap_cluster_checks-([\d.]+)-py3", readme)
    assert wheel_urls, (
        "README lost its pinned-wheel example - restore a releases/download/v<version>/ wheel URL"
    )
    for tag_version, wheel_version in wheel_urls:
        assert tag_version == __version__, (
            f"README pins wheel from v{tag_version} but the package version is "
            f"{__version__} - refresh the README wheel example (it went "
            "stale after releases twice before)"
        )
        assert wheel_version == __version__, (
            f"README's wheel filename says {wheel_version} but the package "
            f"version is {__version__} - the wheel filename must match the "
            "release tag"
        )


def test_architecture_map_paths_exist():
    """docs/architecture.md is the module map - every path in its table
    must exist on disk (REVIEW_CLAUDE_STATUS 2026-12-17: the old
    STATUS.md map could rot silently; this pin cannot)."""
    import re as _re

    text = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    first_cells = _re.findall(r"^\|\s*`([^`]+)`", text, _re.MULTILINE)
    assert len(first_cells) >= 25, "the architecture map lost its table?"

    def resolve(token):
        if "*" in token:
            return None
        if token.startswith(("sap_cluster_checks/", "schema/")):
            return REPO_ROOT / token
        # lib/, access/, rules/, report/, report_generator.py, executor.py
        return REPO_ROOT / "sap_cluster_checks" / token

    missing = []
    for token in first_cells:
        # comma-separated cells name several modules - check each part
        for part in [t.strip() for t in token.split(",")]:
            path = resolve(part)
            if path is not None and not path.exists():
                missing.append(part)
    assert not missing, f"architecture.md names modules that do not exist: {missing}"
