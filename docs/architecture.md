# Architecture

The layout of the `sap_cluster_checks` package. Every path in the map
is pinned by `tests/unit/test_docs_consistency.py` (the file must exist),
so this map cannot silently rot; update it when you move or add modules.

Visual overview (data flow from access discovery to the PDF report):
[architecture_healthcheck_en.jpg](architecture_healthcheck_en.jpg) ·
[deutsche Version](architecture_healthcheck_de.jpg)

Dependency direction: `cli` -> orchestrator (`lib/steps.py`) -> the
split subcomponents -> support modules. Subcomponents never import
`cli` or the orchestrator.

| Path | Responsibility |
|---|---|
| `sap_cluster_checks/cli.py` | CLI entry, `ClusterHealthCheck`, `main()` action dispatch (`--report`, `--describe`, `--update`, `--cron`, guides, `--suggest`, fetch/collect) |
| `lib/steps.py` | Step orchestration: `run_all_checks`, `run_step` (dispatch manifest + gates), access discovery, engine construction; re-exports the pipeline API of the split modules below |
| `lib/phase_hooks.py` | Post-phase hooks and result post-processing (standby severity, phantom stopped resources, HANA resource state) |
| `lib/step_report.py` | Report step: analysis YAML, then PDF from that file |
| `lib/run_summary.py` | End of run: shared count definition, install status, console summary, exit code (`finish_run`) |
| `lib/describe.py` | `--describe`: in-tool documentation rendered from the rule YAMLs; topics: cron, sosreports, update |
| `lib/update.py` | `--update`: explicit admin-invoked upgrade (ff-only, signed-tag verification, package reinstall, version verification) |
| `lib/drift_report.py` | `--cron`: changes-since-last-run report against the previous analysis YAML |
| `lib/menu.py` | Interactive post-run menu (`MenuContext`) |
| `lib/installation.py`, `install_guide.py`, `install_status.py`, `install_checks.py` | Install guides/suggestions, install-status probe chain, status-dict schema |
| `lib/interactive.py` | `-u` usage scan, interactive startup, `-G` guide |
| `lib/next_steps.py` | Next-step advice after failures |
| `lib/utils.py` | Spinner, update-check hint, temp-file cleanup (E4), process restart helper |
| `access/cluster_id.py` | Cluster identity: `cluster_id_for` (name + members hash), resolver, migration, report filename suffix |
| `access/discover_access.py` | Discovery (SSH/Ansible/local; has its own standalone CLI); single-cluster selection |
| `access/ssh_discovery.py`, `sosreport_discovery.py` | Discovery mixins (SSH probing, sosreport parsing, membership grouping by authkey/corosync.conf fingerprints) |
| `access/sosreport_ops.py` | `-F` / `-R` sosreport collection workflows |
| `access/config_display.py` | `--show-config`, `-E` ansible export, `-D` |
| `access/archive_safety.py` | Archive validation before extraction (sosreports are untrusted input) |
| `rules/models.py` | Data model (CheckStatus, Severity, CheckResult, RuleDefinition, get_rhel_major); engine.py re-exports |
| `rules/engine.py` | `RulesEngine` facade + core run state (access config, method recording, summary, CIB resources config). Composed from the mixins below |
| `rules/loader.py` | `RulesLoadingMixin`: CHK_*.yaml -> RuleDefinition (disabled/corrupt/empty-expectation/unknown-handler files skip with a log) |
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
