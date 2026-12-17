# STATUS - Orientation for AI Tools and Contributors

> Snapshot of the current state, refreshed at every release.
> The release line below is CI-pinned against version.py
> (tests/unit/test_docs_consistency.py) so this file cannot drift
> silently. Full history: [CHANGELOG.md](CHANGELOG.md).

**Current release:** v3.10.0 (2026-12-17)

## What this is

Read-only health check for SAP HANA System Replication clusters on
Pacemaker/Corosync (RHEL for SAP 8.x/9.x/10.x, Scale-Up and
Scale-Out). Discovers the cluster from one node, runs 31 YAML-defined
checks, writes YAML + PDF reports. Never modifies cluster state.

## Current state

- Test map: every rules/ module has tests/unit/test_rules_<module>*.py
  declaring MODULE_UNDER_TEST; tests/unit/test_rules_module_map.py keeps
  that complete (a new module without tests turns CI red)
- 1761 tests green, coverage 97% (9684 statements); rules/ split into focused modules (models, engine facade, loader, execution, sosreport, scopes, handlers/) each 100% covered except the register_handler seam; steps.py, executor.py, next_steps.py, hana_status.py, theme.py 100%; cli.py and report_generator.py 99% (their `__main__` guards)
- Acceptance-in-YAML: all 31 rules carry spec + evidence (75 cases) executed by tests/rules/test_acceptance.py; the acceptance gate fails CI for enabled rules without cases; `sap-hc --describe <CHECK_ID>` renders them (reviewability design)
- CI green on every push: ruff lint + pytest matrix py3.9-3.14 + coverage
- 31 health check rules; 3 offline replay corpora (see below)
- Python >= 3.9; dependencies: PyYAML, fpdf2 (optional, PDF only)

## Architecture map

| Path | Responsibility |
|---|---|
| `sap_cluster_checks/cli.py` | CLI entry, `ClusterHealthCheck`, `main()` action dispatch (`--report`, `--describe`, `--update`, `--cron`, guides, `--suggest`, fetch/collect) |
| `lib/steps.py` | Step orchestration: `run_all_checks`, `run_step` (dispatch manifest + gates), access discovery, engine construction; re-exports the pipeline API of the split modules below |
| `lib/phase_hooks.py` | Post-phase hooks and result post-processing (standby severity, phantom stopped resources, HANA resource state) |
| `lib/step_report.py` | Report step: analysis YAML, then PDF from that file |
| `lib/run_summary.py` | End of run: shared count definition, install status, console summary, exit code (`finish_run`) |
| `lib/describe.py` | `--describe`: in-tool documentation rendered from the rule YAMLs; topics: cron, sosreports, update |
| `lib/update.py` | `--update`: explicit admin-invoked upgrade (ff-only, package reinstall, verification) |
| `lib/drift_report.py` | `--cron`: changes-since-last-run report against the previous analysis YAML |
| `lib/menu.py` | Interactive post-run menu (`MenuContext`) |
| `lib/installation.py`, `install_guide.py`, `install_status.py`, `install_checks.py` | Install guides/suggestions, install-status probe chain, status-dict schema |
| `lib/interactive.py` | `-u` usage scan, interactive startup, `-G` guide |
| `lib/next_steps.py` | Next-step advice after failures |
| `lib/utils.py` | Spinner, update-check hint, temp-file cleanup (E4), process restart helper |
| `access/discover_access.py` | Discovery (SSH/Ansible/local; has its own standalone CLI) |
| `access/ssh_discovery.py`, `sosreport_discovery.py` | Discovery mixins (SSH probing, sosreport parsing) |
| `access/sosreport_ops.py` | `-F` / `-R` sosreport collection workflows |
| `access/config_display.py` | `--show-config`, `-E` ansible export, `-D` |
| `access/archive_safety.py` | Archive validation before extraction (sosreports are untrusted input) |
| `rules/models.py` | Data model (CheckStatus, Severity, CheckResult, RuleDefinition, get_rhel_major); engine.py re-exports |
| `rules/engine.py` | `RulesEngine` facade + core run state (access config, method recording, summary, CIB resources config). Composed from the mixins below |
| `rules/loader.py` | `RulesLoadingMixin`: CHK_*.yaml -> RuleDefinition (disabled/corrupt files skip with a log) |
| `rules/execution.py` | `ExecutionMixin`: preflight probing, pcs/-f cib.xml transform, command execution, parsing, expectation evaluation, the per-node run with live-to-archive fallback |
| `rules/sosreport.py` | `SosreportMixin`: node-dir resolution (token boundary), sos_cmd runner, file readers, the collect chain (sos_path -> sos_cmd -> alternates) |
| `rules/scopes.py` | `ScopesMixin`: `run_check` scope dispatch (per_node, cluster retry/degraded failover, any_node, all_nodes_equal), topology/workload filters |
| `rules/handlers/` | custom_check registry: `resolve_handler` dispatches detection/clone_max/hadr; a new mechanism is a module + registry entry + schema enum |
| `rules/dispatch.py` | `rules/check_dispatch.yaml` manifest model (steps, phases, gates) |
| `rules/operators.py` | Expectation operators |
| `rules/health_checks/*.yaml` | The 31 rule definitions; schema: `schema/rule.schema.json` (`additionalProperties: false`, optional `remediation` field) |
| `report/theme.py`, `report/sections.py` | PDF rendering (Red Hat palette via `PdfColors`) |
| `report_generator.py` | YAML-to-PDF facade, `find_analysis_yamls` (single naming-scheme owner) |
| `executor.py` | SSH/SCP executor: argv lists, strict host keys, recording mode (`SAP_HC_RECORD=<file>` jsonl corpus, secret redaction) |

## Recent releases

| Release | Date | Content |
|---|---|---|
| v3.10.0 | 2026-12-17 | Reviewability series complete: eleven behavior-neutral refactors (discover_all/run_check/show_config/finish_run/discover_hana_info/install_status/cluster-config renderer decomposed; one-truth: pcs parser, missing-commands, guide blocks, hostname filter, probe tables, resource categorizer, hook table) |
| v3.9.2 | 2026-12-16 | PDF layout fixes for the font migration: measured page header (the title no longer runs into the cluster name), adaptive info_table label column with wrapping values |
| v3.9.1 | 2026-12-16 | External audit follow-up: one set of sosreport collect helpers (the F7 drift is structurally impossible now), sorted globs, find_all respects group:, site names without the 20-char cap, empty-expectations guard at load, standby counts as online, --update root warning |
| v3.9.0 | 2026-12-16 | External audit release: ERROR results affect the exit code (a blind cron run is no longer healthy), --cron never blocks on the install prompt, sudoers validation anchored to sidadm/SID, empty captures fail closed, a stopped cluster is a verdict, multi-SID configs keep every resource, the --all merge is per cluster, Unicode PDF fonts embedded |
| v3.8.1 | 2026-12-16 | The install prompt's rerun loops inside run_all_checks instead of recursing (no stack growth in the monitor loop) |
| v3.8.0 | 2026-12-16 | Five-pillar follow-ups: one pcs_config parser (VIP drift), structured missing-command data, shared guide blocks, executor bypasses closed + ansible recorded, guide text as data files, cli parser extraction + action table, E1 residue closed, --describe shows the full acceptance contract |
| v3.7.0 | 2026-12-16 | Five-pillar review: eleven blockers fixed (wrong verdicts B1/B2/B8-B11, crash/loss B3-B7), one shared 'failed' and YAML mapping, schema/input validation hardened, --all hardware attribution per cluster |
| v3.6.2 | 2026-12-16 | CHK_HANA_LANDSCAPE v2.0: missing landscape status is CRITICAL (empty output passed before); offline landscape with HANA down stays WARNING |
| v3.6.1 | 2026-12-16 | CHK_HANA_SR_DETAIL v2.0: missing or non-active replication status is CRITICAL (live primary status now read); phantom node 'with' from the pcs status nodes fallback fixed; manifest load errors name their reason; review follow-ups |
| v3.6.0 | 2026-12-15 | Review tooling: `--try-rule` (one rule file offline, same case comparison as CI) and `--dispatch-path`; lib/steps.py split into four modules; rules tests named after their modules; startup cluster-name crm_mon fallback; coverage 97% |
| v3.5.2 | 2026-12-15 | CHK_HANA_PROCESS_STATUS v2.0: stopped HANA is CRITICAL on the primary site, WARNING (missing redundancy) on the secondary, CRITICAL when the role is undeterminable |
| v3.5.1 | 2026-12-15 | SOSreport discovery: short-name node matching (hana1 no longer takes hana10's report), validated etc/hostname pass, honest debug messages |
| v3.5.0 | 2026-12-15 | Engine split: eight focused rules/ modules behind the unchanged facade, custom_check handler registry; SSH/SCP failure reasons no longer truncated; coverage round 5 (93%) |
| v3.4.0 | 2026-12-15 | Reviewability: acceptance cases in every rule YAML (75 cases, generic harness, gate-enforced), --describe renders them, doc-truth pins, coverage round 4 (91%, five modules at 100%) |
| v3.3.1 | 2026-12-14 | `--describe --update` double-flag tolerated (describe documents, never acts) |
| v3.3.0 | 2026-12-14 | Operations release: `--cron`, `--describe`, `--update`; maintenance-mode parser fix; healthy-run status file; docs condensed |
| v3.2.0 | 2026-12-14 | Quality program: coverage 82->88%, steps.py 100%, logging split documented, maintenance-box routing fixed |
| v3.1.0 | 2026-12-11 | Review Round 2 complete: correctness, security (S-series), error visibility (E1-E8), performance (P-series), SAP workload seam |

## Conventions and guards (read before changing code)

- English everywhere; standard hyphens only (no em/en-dashes); commit messages imperative, no Co-Authored-By - AI-assisted work carries an `Assisted-by: <tool>` trailer instead (CONTRIBUTING.md "AI attribution")
- Three-stream contract (CONTRIBUTING.md): stdout = report flow; stderr via `logging` = diagnostics (`-v` INFO, `-vv`/`--debug` DEBUG); plain stderr = CLI validation errors. Never gate diagnostics behind `if debug:` prints
- `--describe` only documents; `--update` is the only code path that changes a deployment; updates are manual by design (no network during health check runs)
- Every functional change ships with tests. Offline patterns: stub-driven flows (`tests/unit/conftest.py` mini-host), corpus replay (`tests/unit/ssh_replay.py` + `tests/fixtures/ssh_replay/*.jsonl`: `hana2_cluster` healthy, `hana2_cluster_maintenance`, `ndc_scaleout`)
- CI-pinned documents (`test_docs_consistency.py`): README wheel URL, SECURITY.md major row, the "N Built-in Health Checks" line, this file's release line
- Known flake guards: PDF header clock is frozen in the rerender-identity test; analysis YAML filenames carry second granularity (C32) - two-run tests sleep 1.1s; `monkeypatch.setenv` must own env vars that `main()` writes

## Where improvements are waiting

Coverage below 90%: only `__main__.py` (the two-line `python -m`
entry, exercised by the subprocess smoke tests, invisible to in-process
coverage). Every other module is at 93% or higher.

Coverage round 6 (2026-12-15, after v3.5.2): the modules this file used
to list as offline-untestable were not - access/discover_access.py
38->93% (the whole -s SOSreport orchestration runs on on-disk sosreport
trees with a stubbed SSH probe), lib/update.py 81->100% (against real
local git repositories), lib/menu.py 83->100%, lib/interactive.py
87->100%, lib/cluster_report.py 89->100%, hadr_provider/suggestions.py
87->100%; total 93->97%. Fixes on the way: a name-shadowing trap in
discover_all (the thread pool was named 'executor' and only a
'dead-looking' re-import kept run_ssh working), four dead report-model
methods including a hand-maintained key list, unreachable returns and a
PyYAML fallback for a hard dependency in interactive.py, and
copy-pasted debug messages in the cluster-name reader.

Coverage round 5 (2026-12-15, after v3.4.0): report/sections.py
85->96%, lib/cluster_config.py 85->100% (a dead ImportError guard
removed), lib/install_status.py 85->98%, access/sosreport_discovery.py 87->98%
(two bugs fixed on the way: the etc/hostname second pass bypassed the
S4 resolver, and cluster-node matching by substring gave hana1 the
hana10 sosreport); total 91->93%.

Coverage round 4 (2026-12-15) closed the previous last-mile list:
engine.py 85->100%, executor.py 78->100%, theme.py 72->100%,
next_steps.py 71->100%, hana_status.py 72->100%,
report_generator.py 66->99% (only its `__main__` guard remains,
like cli.py). Total 88->91% with 146 tests added; three fixes fell
out of the round (standalone `python -m sap_cluster_checks.report_generator`
invocation documented and tested, `is_secret_key` non-string guard
that crashed instead of returning False, dead details-None branch in
the fallback annotation removed).

Deferred by maintainer decision: output slimming (Step-1 double
banner; step-5 summary vs. "Health Check Complete" duplication) -
cosmetic, no quality issue.

Extension seam ready: `sap_app` workload gates are registered
(ASCS/ERS direction); rules not yet written - see
[docs/sap-app-cluster-architecture.md](docs/sap-app-cluster-architecture.md).

## Deployment and upgrade model

- Git deployments: `sap-hc --update` (newest release tag) or `--update main` (development state), confirmation-gated, reinstalls the package; verified live on the lab deployment host (a9, `~/markus/tool.sap_cluster_checks`)
- v2 first jump (pre `--update`): manual fallback in [docs/advanced_usage.md](docs/advanced_usage.md#upgrading)
- pipx/wheel installations: manual reinstall (guidance printed by `--update`)
