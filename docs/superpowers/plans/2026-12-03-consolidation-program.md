# Consolidation Program Plan

> **For agentic workers:** This is a PROGRAM plan - a sequence of stages,
> each independently landable and each proven by the merged test suite
> plus a live cluster run. Execute stages in order; each stage's detailed
> task plan is written when the stage starts (fresh recon - earlier
> stages change the ground). REQUIRED SUB-SKILL per stage:
> superpowers:writing-plans for the stage plan, then
> superpowers:executing-plans or superpowers:subagent-driven-development.

**Workflow (user decision, 2026-12-03):** stages land as direct commits -
no pull-request ceremony. Git history is the version store: every stage
is one or more commits, so any stage can be switched back to via
checkout. Push after each stage as backup. CI runs on push.

**Goal:** One tool in this repository: SHC's skeleton (secure executor, split architecture, packaging, test infrastructure) with TSC's engine and features (dispatch manifest, gates, phase hooks, standby logic, 29 checks).

**Spec:** `docs/superpowers/specs/2026-12-03-consolidation-design.md`

**Core invariant (binding on every stage):** SSH-first discovery -> YAML report (source-agnostic central artifact) -> optional PDF rendered from that YAML after discovery finishes.

**Proof obligations (binding on every stage):**
1. Both unit-test suites green (TSC's 349 + SHC's ports; merged, deduplicated)
2. Live proof per stage: reference run on a reachable cluster before the change, re-run after, YAML report compared (timestamps normalized). hana-04/hana2 (scale-up) run from the workstation; ndc/tdc (scale-out) via the user.

## Global Constraints

- TSC's external CLI surface keeps working verbatim in every stage (flat flags, bare hosts, no-args interactive flow); subcommands are additive internals.
- No stage may lose a TSC feature or an SHC guarantee.
- TSC's package layout stays `tool/sap_cluster_checks/` (SHC modules port in with relative imports; the src/ convention is not sacred - ruling to avoid 349-test import churn).
- Commit messages: English, imperative, no Co-Authored-By. All docs English.
- Per stage: full suite green, live proof recorded in the commit message or stage notes.

## Stage Order

### Stage 0 - Program docs (this PR)
Design + program plan committed. Rollback: none needed.

### Stage 1 - Unified secure executor
Port SHC `executor.py` (argv-list ssh/scp, strict host keys + `--trust-new-hosts`, host/user validation, recording mode with redaction). Migrate every TSC SSH call site (`access/ssh_discovery.py`, `rules/engine.py`, `lib/` modules) onto it - kills all `shell=True` and `StrictHostKeyChecking=no`.
- Produces: `tool/sap_cluster_checks/executor.py`; `--trust-new-hosts` flag on the flat CLI.
- Tests: SHC `test_executor.py` + `test_shell_hardening.py` ported (imports adapted); TSC suite green.
- Live proof: hana-04 check before/after, report YAML identical modulo timestamps.
- Rollback: revert the PR; TSC's old call sites are untouched until migration completes within the same PR.

### Stage 2 - Engine execution improvements
Into TSC's engine: `_collect_from_sosreport` factoring, per-check live-to-archive fallback (annotated), `_record_method` deterministic data-source summary with mixed-source disclosure, honest preflight handling.
- Depends on: Stage 1 (fallback routes through executor semantics).
- Tests: SHC engine tests ported (fallback, plumbing pin, data-source determinism).
- Live proof: hana-04 live run + a sosreport-mode run; fallback annotations verified.

### Stage 3 - Prefer-live access + `--offline`
TSC's access preference flips to SSH-first with archives as fallback; `--offline` forces archive-only.
- Depends on: Stage 2 (per-check fallback must exist first).
- Tests: SHC discovery-preference tests ported.
- Live proof: hana-04 with `-s` (sosreport start, live preferred) and `--offline`.

### Stage 4 - Report-from-YAML
SHC's `generate_report_from_yaml` becomes the only render path in TSC's report generator; PDF unicode sanitizing ports; the YAML written before any PDF.
- Tests: SHC report e2e tests ported (re-render identity).
- Live proof: hana-04 run -> YAML -> PDF re-render on the workstation, identical text.

### Stage 5 - The split skeleton (may split into 2-3 PRs)
SHC's cli/orchestrator/steps/menu/next_steps/cluster_config/install_status structure replaces TSC's monolithic cli.py. TSC's `_run_step` (dispatch-driven), `GateRegistry`, `_post_phase_hook`s, standby logic (`_adjust_severity_for_standby`, `_detect_phantom_stopped_resources`, `_extract_hana_resource_state`), and the three mixins become the implementation inside the split modules. Flat CLI flags alias onto the subcommand handlers via normalize-argv.
- Depends on: Stages 1-4 (the skeleton's modules call the migrated layers).
- Tests: TSC CLI invocation forms pinned by new compat tests (every flag from the current --help must keep working); SHC CLI tests ported.
- Live proof: full hana-04 run through the new skeleton, report identical to Stage 4 reference modulo intended changes.

### Stage 6 - Rules and test unification
`CHK_MASTER_SLAVE_ROLES` ports (29 checks total); `test_cib_parser` duplicates dedupe; SHC's replay corpus, unhealthy-path e2e, and smoke gate land; CI matrix unions to 3.9-3.14 (after `ast.parse(feature_version=(3,9))` verification of the union).
- Live proof: replay-corpus runs offline-identical to live hana-04 run.

### Stage 7 - Packaging and version
pyproject `[project]` (name `sap-cluster-checks`, `sap-hc` console script, `python -m`), `deploy.sh` standalone, `version.py` starting the `2.1.0` dev line, SHC `CHANGELOG.md` carried over and extended, license field corrected to Apache-2.0, homepage to this repo, `galaxy.yml` placeholder kept.
- Live proof: pip install from the repo in a venv; standalone package on a scratch dir.

### Stage 8 - Final validation and SHC archival
Live validation across hana2 (workstation), ndc + tdc (user); one replay-corpus re-record covering all 29 checks; SHC repository gets a deprecation README pointer and is archived. Release `v2.1.0` when the user decides.

## Inter-stage Contracts

- Stages 1-4 are layer-local: each leaves TSC's cli.py calling the improved layers through its existing internal interfaces.
- Stage 5 is the pivot: after it, the split modules are canonical and TSC's cli.py is deleted.
- Stages 6-7 build on the pivot; Stage 8 closes.

## Risks

- Stage 5 is the largest; it carries explicit sub-PR cut points (skeleton + handlers first, menu/suggest second, dispatch integration third).
- The engine merge (Stage 2) touches execution semantics; the per-stage live-proof pattern is the safety net.
- If a stage's live proof diverges, the stage does not merge until explained (intended change) or fixed (regression).
