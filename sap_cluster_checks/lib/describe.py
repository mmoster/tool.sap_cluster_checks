"""--describe: in-tool documentation (pacemaker-style).

Renders check documentation directly from the installed rule YAMLs at
runtime, so the documentation can never drift from the installed
version and is available offline on the cluster node - no network and
no GitHub access are required or performed.

    sap-hc --describe                          # all checks, grouped by step
    sap-hc --describe CHK_MAINTENANCE_MODE     # one check in full detail
    sap-hc --describe cron                     # scheduled-run topic
    sap-hc --describe sosreports               # SOSreport workflows (-s/-u/-F/-R)
    sap-hc --describe update                   # upgrading (--update, fallback)
"""

import sys
from pathlib import Path

_CRON_TOPIC = """
SCHEDULED DAILY RUNS (--cron)
===============================================================

--cron runs the check non-interactively for cron jobs or systemd
timers: no menu, no PDF viewer, no update check, and it never
prompts - nodes must be given on the command line.

After the run it prints a 'Changes since last run' report:

  NEW FAILURES    failing now, not failing last time
  RESOLVED        failing last time, passing now
  NEW CHECKS      checks a (manually applied) tool update added
  REMOVED CHECKS  checks the running version no longer ships

Exit codes: 0 = healthy, 1 = failed checks, 2 = installation
incomplete (stable contract for monitoring wrappers).

Example (/etc/cron.d/sap-hc):

  30 6 * * * root /usr/local/bin/sap-hc --cron --no-pdf hana-04 2>&1 \\
      | mail -s "SAP HC: daily" root

Updates are ALWAYS manual: the tool never updates itself, fetches
nothing from the network during a run, and needs no GitHub access.
Apply a new version explicitly (release wheel + reinstall, or git
pull on the deployment clone).
"""

_SOSREPORTS_TOPIC = """
SOSREPORT WORKFLOWS
===============================================================

Analyze existing sosreports (fully offline, no cluster access):

  sap-hc -s /path/to/sosreports           # analyze a directory
  sap-hc -u                               # scan cwd, pick interactively

Fetch existing sosreports from the cluster (-F):

  sap-hc -F clu1                          # by saved cluster name
  sap-hc -F node1 node2                   # by node list
  sap-hc -F -C clu1 --create-sosreports   # create where missing

Full collection workflow (-R): discovers the cluster from one seed
node, optionally configures the SAP sos extensions, then creates and
fetches sosreports in one go:

  sap-hc -R hana-04
  sap-hc -R hana-04 --configure-extensions

SOSreports are untrusted input: every archive is validated before
extraction (archive_safety). The -s analysis path runs fully offline
and never touches the cluster.
"""

_UPDATE_TOPIC = """
UPGRADING (--update)
===============================================================

  sap-hc --update              # fast-forward to the newest release tag
  sap-hc --update main         # newest main-branch state (development)
  sap-hc --update --yes        # scripted, no confirmation prompt

--update is the explicit admin-invoked upgrade for git deployments.
It never runs automatically - not during health checks, not in --cron.
It refuses a dirty working tree, shows the version delta (with a
breaking-change hint on major jumps), asks for confirmation,
fast-forwards only (never merges diverged history), reinstalls the
package when it is pip-installed, and verifies the new version.

FALLBACK - deployments whose version predates --update (v2 era):

  cd <repo>
  git fetch origin --tags
  git stash                       # only if you have local changes
  git merge --ff-only "$(git tag -l 'v*' | sort -V | tail -1)"   # newest release tag
  git merge --ff-only origin/main                                # or the newest main state
  python3 -m pip install -e .     # REQUIRED: regenerates the sap-hc wrapper
  sap-hc --version                # verify

Without the reinstall the old pip wrapper fails with an ImportError:
v3.0.0 dropped the 'tool' import namespace ('tool.sap_cluster_checks'
became 'sap_cluster_checks'), so the console script must be
regenerated during the upgrade.

Not a git deployment? Use 'pipx upgrade sap-cluster-checks' or
reinstall from the latest release wheel (see README).
"""

TOPICS = {
    "cron": ("Scheduled daily runs (--cron)", _CRON_TOPIC),
    "sosreports": ("SOSreport workflows", _SOSREPORTS_TOPIC),
    "update": ("Upgrading (--update)", _UPDATE_TOPIC),
}

_STEP_ORDER = ["access", "config", "pacemaker", "sap"]
_SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}


def _load_rules(rules_path):
    from ..rules.engine import RulesEngine

    engine = RulesEngine(rules_path=str(rules_path))
    if not engine.load_rules():
        return None
    return {r.check_id: r for r in engine.rules}


def _check_to_step_map(dispatch):
    """check_id -> (step_name, gates, topology) from the dispatch manifest.

    F-9 (re-review 2026-12-17): only the PHASE gate was carried - the
    per-check gates (CHK_SBD_WATCHDOG: sbd_fencing_in_use, and the
    SR/site/hook checks) never showed, so --describe called a gated
    check ungated. gates is the list of every gate that applies.
    """
    mapping = {}
    for step_name in _STEP_ORDER:
        step = dispatch.get_step(step_name)
        if not step:
            continue
        for phase in step.phases:
            for entry in phase.checks:
                labeled = []
                if phase.gate:
                    labeled.append(f"phase gate: {phase.gate}")
                if getattr(entry, "gate", None):
                    labeled.append(f"check gate: {entry.gate}")
                mapping.setdefault(
                    entry.check_id,
                    (step_name, labeled, getattr(entry, "topology", "all")),
                )
    return mapping


def _print_overview(rules_path, dispatch_path=None) -> int:
    from ..rules.dispatch import CheckDispatch

    rules = _load_rules(rules_path)
    if not rules:
        print(f"error: no rules found under {rules_path}", file=sys.stderr)
        return 1
    dispatch = CheckDispatch(dispatch_path)
    dispatch.load()
    step_map = _check_to_step_map(dispatch)

    print("=" * 63)
    print(" sap-cluster-checks - health check documentation")
    print("=" * 63)
    print(f"\n  {len(rules)} checks, rendered from the installed rule set.")
    print("  Full detail for one check:   sap-hc --describe CHK_<NAME>")
    print(f"  Topics: {', '.join(sorted(TOPICS))} -> sap-hc --describe <topic>")

    for step_name in _STEP_ORDER:
        step_checks = sorted(
            (cid for cid in rules if step_map.get(cid, (None,))[0] == step_name),
            key=lambda c: (_SEVERITY_ORDER.get(rules[c].severity, 9), c),
        )
        if not step_checks:
            continue
        step = dispatch.get_step(step_name)
        title = step.name if step else step_name
        print(f"\n  STEP {getattr(step, 'step_number', '')}: {title} ({len(step_checks)} checks)")
        for cid in step_checks:
            rule = rules[cid]
            print(f"    {cid:<30} {rule.severity:<8} {rule.description.splitlines()[0]}")
    return 0


def _print_check(check_id, rules_path, dispatch_path=None) -> int:
    from ..rules.dispatch import CheckDispatch

    rules = _load_rules(rules_path)
    rule = rules.get(check_id) if rules else None
    if rule is None:
        print(
            f"error: unknown check '{check_id}'. "
            "Run 'sap-hc --describe' to list all checks, "
            f"or try a topic: {', '.join(sorted(TOPICS))}",
            file=sys.stderr,
        )
        return 1

    raw = rule.raw_yaml or {}
    dispatch = CheckDispatch(dispatch_path)
    if not dispatch.load() and getattr(dispatch, "load_error", None):
        # F-9: a broken manifest used to show every check as
        # 'not dispatched' without saying why
        print(f"warning: dispatch manifest not loaded: {dispatch.load_error}", file=sys.stderr)
    step_info = _check_to_step_map(dispatch).get(check_id, (None, [], None))
    step_name, gates, topology = step_info

    print("=" * 63)
    print(f" {check_id}")
    print(f" {rule.description.splitlines()[0]}")
    print("=" * 63)

    print(f"\n  Severity:   {rule.severity:<10} Version: {rule.version}")
    step_label = (
        f"STEP {dispatch.get_step(step_name).step_number}: {dispatch.get_step(step_name).name}"
        if step_name
        else "not dispatched"
    )
    print(f"  Step:       {step_label}")
    filters = []
    if topology and topology != "all":
        filters.append(f"topology={topology}")
    filters.extend(gates or [])
    if rule.hana_nodes_only:
        filters.append("HANA nodes only")
    if rule.skip_standby:
        filters.append("skipped on standby nodes")
    if rule.optional:
        filters.append("optional (warning in non-strict mode)")
    print(f"  Filters:    {', '.join(filters) if filters else 'none'}")

    sources = raw.get("source_definitions", {})
    live_cmd = (sources.get("live_cmd") or "").strip()
    sos_cmd = (sources.get("sos_cmd") or "").strip()
    print("\n  What it runs:")
    if live_cmd:
        print("    live:     " + live_cmd.replace("\n", "\n              "))
    if sos_cmd:
        sos_file = sources.get("sos_cmd_file", "")
        print("    sosreport: " + sos_cmd.replace("\n", "\n              "))
        if sos_file:
            print(f"    (sosreport source file: {sos_file})")
    if not live_cmd and not sos_cmd:
        print("    (no commands - derived from cluster state)")

    print("\n  What it validates:")
    logic = raw.get("validation_logic", {})
    scope = logic.get("scope", "")
    mode = logic.get("match_mode", "")
    if scope:
        print(f"    scope: {scope}, match_mode: {mode}")
    for exp in logic.get("expectations", []):
        key = exp.get("key")
        operator = exp.get("operator")
        sev = exp.get("severity", rule.severity)
        print(f"    - {key} {operator}  (severity on failure: {sev})")
        msg = exp.get("message")
        if msg:
            print(f"      FAIL: {msg.splitlines()[0]}")
        pass_msg = exp.get("pass_message")
        if pass_msg:
            print(f"      PASS: {pass_msg.splitlines()[0]}")

    acceptance = raw.get("acceptance") or []
    if acceptance:
        print("\n  Acceptance cases (CI executes each input through parser")
        print("  and validation - tests/rules/test_acceptance.py):")
        for case in acceptance:
            expect = case.get("expect", {})
            notes = []
            if "input" in case:
                lines = case["input"].splitlines() or [""]
                notes.append(f"inline input, {len(lines)} line(s)")
            elif "input_file" in case:
                notes.append(f"input_file {case['input_file']}")
            # M5 (five-pillar review): --describe used to show only
            # status + message_contains - the CI contract also pins
            # severity, parsed values and message absences
            if "severity" in expect:
                notes.append(f"severity {expect['severity']}")
            for key, value in (expect.get("parsed") or {}).items():
                notes.append(f"parsed[{key}] == {value!r}")
            for needle in expect.get("message_contains", []):
                notes.append(f"message contains {needle!r}")
            for needle in expect.get("not_message_contains", []):
                notes.append(f"message lacks {needle!r}")
            note = "; ".join(notes)
            print(f"    {case.get('case', '?'):<34} -> {expect.get('status', '?')}")
            if note:
                print(f"        {note}")

    remediation = raw.get("remediation")
    if remediation:
        print(f"\n  Remediation: {remediation}")

    print("\n  Docs: Red Hat SAP HANA HA guides - Scale-Up and Scale-Out")
    print("        system replication cluster configuration (docs.redhat.com)")
    return 0


def _print_topic(topic) -> int:
    print(TOPICS[topic][1].strip("\n"))
    return 0


def run_describe(targets, rules_path, dispatch_path=None) -> int:
    """Entry point for --describe. Returns the process exit code."""
    targets = list(targets or [])
    if not targets:
        return _print_overview(rules_path, dispatch_path)
    code = 0
    for target in targets:
        if target in TOPICS:
            code = _print_topic(target) or code
        elif target.startswith("CHK_") or Path(str(rules_path), f"{target}.yaml").exists():
            code = _print_check(target, rules_path, dispatch_path) or code
        else:
            print(
                f"error: unknown check or topic '{target}'. "
                f"Topics: {', '.join(sorted(TOPICS))}. "
                "Checks are listed by 'sap-hc --describe'.",
                file=sys.stderr,
            )
            code = 1
    return code
