# Consolidation Design - One Tool in tool.sap_cluster_checks

Date: 2026-12-03
Status: Proposed
Scope: Merge the sap_hana_healthcheck (SHC) refactored base and the
tool.sap_cluster_checks (TSC) feature line into a single tool, living in
this repository.

## Intent and Why

**The core invariant (user rule, 2026-12-03)**: SSH access is the most
valuable information source. The YAML report is the central artifact -
whether it was created from SSH information or only from SOSreport
information - and the PDF report is an optional rendering of that YAML,
generated after information discovery has finished. Every consolidation
step must preserve this data flow: SSH-first discovery -> YAML report
(source-agnostic) -> optional PDF render from the file.

SHC and TSC are diverged lines of the same tool. SHC carries the
refactoring program (unified secure executor, split architecture,
subcommand CLI, packaging, 207-test infrastructure with SSH replay, CI);
TSC carries the feature program (26+ rules, check-dispatch manifest,
hana_resource_state, partially_running, standby troubleshooting,
hadr_provider validator, 349 tests). The user decision (2026-12-02):
TSC is the single home; SHC is consolidated into it and archived.

**Proof obligations (user rule, 2026-12-03)**: every design decision is
proven twice - by the existing unit tests (both suites, merged and kept
green per PR) and by live runs against the reachable cluster systems
(hana-04 / hana2 scale-up from the workstation; ndc/tdc scale-out via
the user). The per-stage proof pattern: capture a live reference report
before a change, apply the change, re-run, and compare.

## Goal

One repository (this one) containing the union: SHC's architecture and
security as the skeleton, TSC's engine features and check content as the
living tissue, both test suites unified, both packaging paths (pip +
Ansible collection) working. The merged tool must behave exactly like
TSC's feature set on top of SHC's security and reporting guarantees.

## Non-Goals

- No feature freezes or rewrites: every TSC feature and every SHC
  guarantee survives.
- No new checks or behaviors beyond the union of both.
- ASCS/ERS support (out of scope, as before).

## Anti-Goals

- Losing TSC's dispatch manifest (no return to hardcoded check lists).
- Losing SHC's executor security (no shell=True in remote paths, no
  StrictHostKeyChecking=no).
- Two engines, two rule directories, or two CLI entry points in the
  final state.
- Breaking either test suite permanently (each merged PR keeps both
  green or ports the tests in the same PR).

## Source Inventory

**From SHC (the base qualities):**
- `executor.py`: argv-list SSH/SCP, strict host keys with
  `--trust-new-hosts`, host/user validation, recording mode with secret
  redaction
- Architecture: `cli.py` (CLI layer) + `orchestrator.py` (thin
  ClusterHealthCheck facade) + subcomponents (`steps`, `cluster_config`,
  `install_status`, `menu`, `next_steps`)
- Subcommand CLI with retired-flag migration; `--offline`;
  prefer-live-access with per-check archive fallback; honest ERROR
  results for raising rules; deterministic data-source summary
- `report-from-YAML` as the single PDF path; PDF unicode sanitizing
- Packaging: src/ layout + pyproject + `sap-hc` console script +
  `python -m` + `deploy.sh` standalone
- Tests: SSH replay corpus, YAML rule cases, unhealthy-path e2e,
  smoke gate; CI on 3.9 + 3.13

**From TSC (the content):**
- Rules superset (26+ checks incl. LANDSCAPE, SR_DETAIL, HANA_VERSION,
  PROCESS_STATUS, MAINTENANCE_MODE)
- `check_dispatch.yaml` + DispatchCheck/DispatchPhase/DispatchStep/
  CheckDispatch classes (phase-sequential, parallel-within-phase)
- `hana_resource_state`, `partially_running` detection
- Standby/offline troubleshooting tips, `--suggest` enhancements,
  interactive menu additions
- `hadr_provider` validator package
- `galaxy.yml` Ansible-collection packaging
- 349-test suite, CI on 3.12-3.14

## Merge Strategy per Layer

| Layer | Base | Ported in | Notes |
|---|---|---|---|
| Executor | SHC `executor.py` | - | TSC call sites migrate to it (kills shell=True + StrictHostKeyChecking=no) |
| Rules engine | **TSC** `rules/engine.py` | SHC execution improvements: `_collect_from_sosreport` factoring, per-check live-to-archive fallback, `_record_method` deterministic summary, honest preflight/ERROR handling | TSC's engine is structurally richer (dispatch, resource state); SHC's additions are focused and test-proven |
| Rules directory | TSC superset (28) | SHC's `CHK_MASTER_SLAVE_ROLES` | 29 checks total; TSC's schema is a strict superset (skip_standby, topology_filter) - verified field-by-field |
| Access | SHC's package-root modules (`discovery`, `sosreports`, `config`, `models` - the access layer; the earlier `access/` dir was flattened during SHC's packaging step) | TSC's `access/` mixin logic (ssh_discovery, sosreport_discovery, sosreport_ops, config_display) diffed and ported where it carries behavior SHC lacks | executor migration replaces TSC's ssh calls; SHC's modules are the prefer-live, replay-corpus-proven versions |
| CLI / orchestration | SHC split skeleton | TSC's dispatch-driven step lists replace SHC's hardcoded lists in `steps.py`; standby tips + suggest + menu additions into the split modules | dispatch manifest becomes the single source of check ordering |
| Report | SHC `report_generator.py` | TSC's additions (partially_running display etc.) | report-from-YAML stays the only render path |
| Install status/guide | SHC split modules | TSC's `install_checks`/`install_guide` differences | reconcile |
| Tests | both | merge; SHC replay corpus + TSC dispatch tests coexist | only test_cib_parser overlaps (dedupe the identical RHEL 10 cases) |
| Packaging | SHC pyproject/src + deploy.sh | TSC `galaxy.yml` placeholder kept as-is | see Ansible decision below |
| CI | both matrices | union: 3.9-3.14 | |

## Decisions (from the design review, 2026-12-03)

1. **CLI contract (user decision)**: the external interface stays TSC-compatible - every current TSC invocation (flat action flags like `--suggest`, `-u/--usage`, `-i/--install`, `--guide`; bare hosts; the no-args interactive flow) keeps working verbatim. Internally these map onto SHC's subcommand handlers as thin aliases (the same normalize-argv mechanism SHC uses for its implicit `check`). The subcommand forms are additionally available and are the documented surface. No forced migration.
2. **Ansible collection**: TSC's `galaxy.yml` is a self-declared placeholder with no collection content (no roles/plugins/modules exist). It is kept as-is; building a real collection is future work outside this consolidation.
3. **Version continuity**: SHC's lineage continues - the merged tool starts the `2.1.0` dev line; SHC's `CHANGELOG.md` carries over and is extended. SHC's pyproject license field is corrected to Apache-2.0 (both LICENSE files are Apache-2.0); homepage points to this repository.
4. **Validation cadence**: per-PR gate = CI + both test suites (no live dependency). Live validation against the scale-out (ndc RHEL 9.8, tdc RHEL 10) and scale-up (hana2) clusters happens at milestones, run by the user. The final sign-off includes one SSH-replay corpus re-record covering all 29 checks (via the recording mode, on a live cluster).
5. **Access-layer direction**: corrected above - SHC's package-root access modules are the base; TSC's access mixin logic is diffed in.

## Repo Mechanics

- Development happens on branches in this repository (TSC).
- The consolidation lands as a series of reviewable PRs, each keeping
  the combined suite green (strangler pattern, as proven in SHC's
  access/cli splits).
- The SHC repository is archived (read-only) after the consolidation
  lands; its v2.0.0 release and full history preserve the former state.
  A deprecation pointer is added to its README before archiving.

## Verification

- The merged suite (SHC + TSC tests, deduplicated) runs in CI on
  3.9-3.14.
- SHC's replay corpus and unhealthy-path e2e keep the execution core
  pinned.
- Live validation against the scale-out clusters (ndc RHEL 9.8, tdc
  RHEL 10) and the hana2 scale-up cluster: sites, majority makers,
  dispatch-driven check set, report content.
- `deploy.sh` standalone and the Ansible-collection build both produce
  working artifacts.

## Approaches Considered

- **B. Re-apply SHC's refactor series to TSC's code**: rejected -
  duplicates months of work to reach a state this design starts from.
- **C. TSC depends on SHC as a library**: rejected - two engines and
  two rule dirs would live on forever; the user wants one tool.
- **A. SHC base + TSC content in the TSC repository (chosen)**: the
  only direction where every merge point has a proven pattern.

## Open Items for the Plan

- Exact diff inventory of TSC `cli.py` features vs SHC split modules
  (the port map for steps/menu/suggest). Recon done 2026-12-03: TSC's
  unique cli machinery is GateRegistry, `_run_step` (dispatch-driven),
  `_post_phase_hook`s (config/pacemaker/sap phase 1+2), standby logic
  (`_adjust_severity_for_standby`, `_detect_phantom_stopped_resources`,
  `_extract_hana_resource_state`), and the InstallStatus/InstallGuide/
  HanaStatus mixins.
- Rule-schema diff: done - TSC superset, only CHK_MASTER_SLAVE_ROLES
  ports from SHC.
- Test dedup list: done - only test_cib_parser overlaps.
- The order of PRs (executor first, engine second, skeleton third, then
  content ports, packaging last) and rollback points between them.
- Python 3.9 syntax verification of the union (ast.parse with
  feature_version=(3,9)) before the CI matrix lands.
