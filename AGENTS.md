# AGENTS.md

Guidance for AI coding agents (and humans looking for the quick map)
working in this repository.

- Read [CONTRIBUTING.md](CONTRIBUTING.md) first: development setup,
  test requirements, the output-stream contract, human review policy,
  and AI attribution.
- The module layout is [docs/architecture.md](docs/architecture.md)
  (CI-pinned: every listed path must exist).
- The tool is strictly **read-only** on target systems. `--update` is
  the only code path that changes a deployment; health check runs
  never modify cluster state or write to analyzed SOSreports.
- State files (`cluster_access_config.yaml`, `last_run_status.yaml`)
  need stable names - the tool reads them back on later runs. Report
  YAMLs/PDFs and config reference snapshots carry timestamps.
- Conventions that matter for every change: English everywhere,
  standard hyphens (no em/en-dashes), imperative commit subjects, no
  `Co-Authored-By` trailer (use `Assisted-by: <tool>`, see
  CONTRIBUTING.md "AI attribution"), every functional change ships
  with tests, `ruff check .` stays clean.
- One cluster is analyzed per run; a run is identified by its unique
  `cluster_id` (`{cluster_name}-{hash8}` over the configured members).
  Report filenames carry it as the `_hc_{hash8}` suffix. Never use the
  bare cluster name as a unique key.
- The analysis YAML is the single source of the PDF: everything the
  report shows is stored in it first. Values no source could determine
  are rendered as "not determinable" - never guessed, never hidden.
