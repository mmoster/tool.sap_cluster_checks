# Reference: `check_dispatch.yaml` and `CHK_*.yaml`

**sap-cluster-checks** (as of v3.13.0, 2026-12-18) ·
German version: [`YAML_REFERENCE_de.md`](YAML_REFERENCE_de.md) ·
Architecture diagram: [`architecture_healthcheck_en.jpg`](architecture_healthcheck_en.jpg)

The behavior of every health check is declared in **two kinds of YAML
files**. They answer different questions and are maintained independently:

| File | Answers | Where |
|------|---------|-------|
| `check_dispatch.yaml` | **when and where** a check runs: step, phase, ordering, parallelism, gate, topology | `sap_cluster_checks/rules/check_dispatch.yaml` |
| `CHK_*.yaml` (31 files) | **what** is checked and **how**: data collection, parsing, validation, acceptance cases | `sap_cluster_checks/rules/health_checks/` |

A new requirement is therefore YAML-only: one rule file + one dispatch
line. No Python. Both files are cross-validated at startup and in CI.

---

## 1. `check_dispatch.yaml` — the dispatch manifest

### Purpose

The manifest wires checks to the three check steps (2 configuration,
3 Pacemaker/Corosync, 4 SAP-specific) and declares the execution model:

- **Steps** run sequentially; **phases within a step** run sequentially
  (a later phase sees the results of the earlier one - that is how
  `CHK_CLUSTER_TYPE` topology or `CHK_HANA_INSTALLED` state is available
  to gates of later phases).
- **Checks within a phase** run in parallel.
- **Gates** skip a phase or a single check at runtime when a condition
  does not hold (closed gate → result `SKIPPED` with the reason).
- **Topology filters** drop checks that do not apply to the detected
  topology (`Scale-Up` / `Scale-Out`).

### Structure

```yaml
steps:
  <step-key>:                 # config | pacemaker | sap
    name: "Display Name"      # shown in the report/console
    step_number: 3            # ordering in the flow
    phases:
      - phase: 1              # sequential within the step
        parallel: true        # checks in this phase run in parallel (default)
        gate: hana_installed  # OPTIONAL phase-level gate
        checks:
          - check_id: CHK_SBD_WATCHDOG
            gate: sbd_fencing_in_use    # OPTIONAL check-level gate
          - check_id: CHK_MAJORITY_MAKER
            topology: [Scale-Out]       # OPTIONAL topology filter
```

### Fields

| Field | Level | Meaning |
|-------|-------|---------|
| `steps.<key>` | top | Step key: `config`, `pacemaker`, `sap` |
| `name` | step | Display name |
| `step_number` | step | Position in the 5-step flow (access=1 … report=5) |
| `phases[]` | step | Sequential phases within the step |
| `phase` | phase | Phase number (for display and ordering) |
| `parallel` | phase | Whether the phase's checks run in parallel (default `true`) |
| `gate` | phase / check | Runtime condition; a closed gate records `SKIPPED` |
| `checks[].check_id` | check | Must match a `CHK_*.yaml` rule ID |
| `checks[].topology` | check | Restrict to topologies, e.g. `[Scale-Out]` |

### Registered gates

| Gate | Open when |
|------|-----------|
| `hana_installed` | at least one node has HANA installed |
| `hana_resource_running` | the HANA resource is active in Pacemaker |
| `not_legacy_scaleup` | the cluster is NOT a legacy Scale-Up setup |
| `sbd_fencing_in_use` | fencing actually uses SBD (not cloud/fence_xvm) |
| `sap_hana_workload` | the `sap_hana` workload was detected (extension seam) |
| `sap_app_workload` | the `sap_app` workload was detected (ASCS/ERS seam) |

### Validation

At startup (and in CI) the manifest is cross-referenced against the
loaded rules (`rules/dispatch.py: validate_against_rules`):

- a manifest entry without a rule file → warning at startup
- a rule file without a manifest entry → warning; **the rule does not run**
- an unknown gate name → warning; the gate **fails open** (the check runs)

A malformed manifest is a hard error with the position (`--dispatch-path`
runs use it, the shipped manifest aborts the run).

### Trying changes safely

```bash
sap-hc --dispatch-path my_dispatch.yaml --describe    # copy, edit, compare
sap-hc --rules-path ../review/scratch/one_rule        # one rule directory
```

---

## 2. `CHK_*.yaml` — the rule files

### Purpose

One file per check: specification **and** evidence in a single place.
The three-layer model (collect → extract → validate) runs identically
against live systems and offline SOSreports.

### Complete annotated rule

```yaml
# ============================================================ METADATA
check_id: CHK_MY_CHECK          # MUST match the file name (^CHK_[A-Z0-9_]+$)
version: "1.0"                  # quoted! (YAML parses 1.10 as the float 1.1)
severity: CRITICAL              # CRITICAL | WARNING | INFO
description: One-line summary for --list-rules and the report
remediation: >-                 # OPTIONAL fix hint; travels with every
  Short hint how to fix it.     #   result into the analysis YAML and PDF
enabled: true                   # false = skipped at load

# ============================================================ FILTERS (all optional)
optional: false                 # true = failure is informational, no exit-code impact
hana_nodes_only: false          # skip majority-maker / app nodes
skip_standby: false             # skip standby nodes
topology_filter: [Scale-Out]    # safety net next to the dispatch topology
workload_filter: [sap_app]      # sap_hana | sap_app | list (ERS/ASCS seam)

# ============================================== LAYER 1: DATA COLLECTION
source_definitions:             # at least one source is required
  live_cmd: "crm_mon -1 2>/dev/null | grep -iE 'quorate'"  # SSH/local/Ansible
  sos_path: "sos_commands/corosync/corosync-quorumtool_-s" # path/glob in the SOSreport
  sos_path_alternates: [etc/corosync/corosync.conf]        # fallbacks, tried in order
  sos_cmd: "pcs -f {file} ..."  # offline command on a SOSreport file
  sos_cmd_file: "sos_commands/pacemaker/cib.xml"           # required together with sos_cmd
  timeout: 30                   # default: 15 s
  preflight_check: true         # probe command availability first (default)

# ==================================================== LAYER 2: PARSING
parser:
  type: regex                   # only regex today; new types = engine + schema
  multiline: true               # match across the whole output
  search_patterns:
    - name: quorate             # key for expectations and ${name} placeholders
      regex: "Quorate:\\s*Yes"  # Python regex; | block scalars need no \\d
      group: 0                  # capture group, 0 = whole match
      find_all: false           # all matches joined with ", "

# ==================================================== LAYER 3: VALIDATION
validation_logic:
  scope: cluster                # cluster | node | per_node | any_node | all_nodes_equal
  match_mode: all               # all | any
  cluster_retry_if: <key>       # cluster scope: retry on the next node when key has a value
  compare_keys: [pacemaker_version]  # only for scope: all_nodes_equal
  type: detection               # info gatherer without expectations
  custom_check: hadr_hooks_validation  # only when operators cannot express it
  expectations:
    - key: quorate              # references a search_patterns name
      operator: exists          # one of 13 operators, see table
      value: true               # reference value (exists/not_exists ignore it)
      severity: WARNING         # OPTIONAL per-expectation override
      message: "No quorum"      # failure message; supports ${key} placeholders
      pass_message: "..."       # OPTIONAL, for info operators

# ============================================== SPECIFICATION + EVIDENCE
acceptance:
  - case: healthy               # test id <CHECK_ID>/healthy; unique per rule
    input: |                    # OR input_file: (tests/rules/fixtures/<CHECK_ID>/)
      Quorate:    Yes
    expect:
      status: PASSED            # + optional severity, parsed (subset match),
      parsed: {quorate: "Quorate:    Yes"}   # message_contains, not_message_contains
```

### Scopes

| Scope | Behavior |
|-------|----------|
| `cluster` | one node represents the cluster (`cluster_retry_if` failover) |
| `node` | alias of `per_node` |
| `per_node` | every node evaluated independently (default) |
| `any_node` | passes if at least one node passes |
| `all_nodes_equal` | the `compare_keys` values must be identical on all nodes |

### Operators (13)

| Operator | Semantics |
|----------|-----------|
| `exists` / `not_exists` | value present / absent |
| `eq` / `ne` | equal / not equal |
| `in` / `not_in` | membership in a list (or equality for a scalar value) |
| `contains` | substring |
| `regex` | `re.search` on the parsed value |
| `gt` / `lt` | numeric comparison, fail-closed on non-numeric input |
| `info_if_exists` | always passes; shows `pass_message` when the key exists |
| `in_if_exists` / `gt_if_exists` | like `in` / `gt`, but pass when the key is absent (live-only probes in offline replays) |

### Validation and tooling

| Tool | Effect |
|------|--------|
| `schema/rule.schema.json` | the formal contract; editors can validate live (VS Code `yaml.schemas`) |
| `tests/unit/test_rule_schema.py` | validates every rule in CI, including mutation probes |
| Loader schema guard (v3.12+) | a schema-invalid rule is skipped at load with the precise schema message |
| `tests/rules/test_acceptance.py` | executes every `acceptance` case through the real engine; gate: every enabled rule needs ≥ 1 case |
| `sap-hc --try-rule CHK_X.yaml` | schema + acceptance offline while authoring (exit 0/1/2) |
| `sap-hc --describe CHK_X` | installed rule + cases + remediation in full detail |

### Result contract: rule YAML → analysis YAML

Every check produces one entry per evaluation unit in the analysis
YAML's `results:` list - the PDF renders exclusively from that file:

| Rule YAML | → | Result field |
|-----------|---|--------------|
| `check_id` / `description` | → | `check_id` / `description` |
| `severity` (expectation override wins) | → | `severity` |
| engine verdict over `expectations` | → | `status` (PASSED/FAILED/SKIPPED/ERROR) |
| `expectations[].message` (`${key}` substituted) | → | `message` |
| `remediation` | → | `remediation` (v3.13.0+) |
| `parser` extractions | → | `details.parsed` |
| failed expectations | → | `details.failed` (each with its message) |
| `optional` | → | `details.optional` |
| `pass_message` (info operators) | → | `details.info_messages` |
| execution context | → | `node` (or `<node> (cluster)`) |
| gate closed / filter | → | `status: SKIPPED` + reason in `message` |

---

## 3. The workflow

```bash
# 1. author the rule (YAML only)
sap-hc --try-rule CHK_MY_CHECK.yaml          # schema + cases, offline (0/1/2)
# 2. register it: one line in check_dispatch.yaml
#    (sap-hc warns at startup when a rule is missing from the manifest)
# 3. one row in the check table of docs/EXTENDING_HEALTH_CHECKS.md
#    (CI-pinned against the rule YAMLs)
# 4. run: the check appears in console, exit code, analysis YAML and PDF
```

See also: the architecture diagrams
[`architecture_healthcheck_en.jpg`](architecture_healthcheck_en.jpg) /
[`architecture_healthcheck_de.jpg`](architecture_healthcheck_de.jpg)
and [`docs/EXTENDING_HEALTH_CHECKS.md`][ext] in the tool repo.

[ext]: https://github.com/mmoster/tool.sap_cluster_checks/blob/main/docs/EXTENDING_HEALTH_CHECKS.md
