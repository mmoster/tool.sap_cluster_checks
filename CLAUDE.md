# SAP Cluster Health Check Tool

> Read [STATUS.md](STATUS.md) first: current release, architecture
> map, recent changes, conventions, and where improvements are
> waiting. It is CI-pinned against version.py and refreshed at every
> release.

## Architecture
- Main CLI entry: `sap_cluster_checks/cli.py` (ClusterHealthCheck class)
- Step orchestration: `sap_cluster_checks/lib/steps.py` (run_all_checks, dispatch gates); post-phase hooks in `lib/phase_hooks.py`, report step in `lib/step_report.py`, end-of-run summary and exit code in `lib/run_summary.py`
- In-tool docs: `sap_cluster_checks/lib/describe.py` (--describe; topics cron/sosreports/update)
- Admin upgrade: `sap_cluster_checks/lib/update.py` (--update; the only deployment-changing path)
- Cron drift report: `sap_cluster_checks/lib/drift_report.py` (--cron)
- Access discovery: `sap_cluster_checks/access/discover_access.py` (also has standalone CLI)
- Config extraction: `sap_cluster_checks/lib/config_extractor.py`
- PDF reports: `sap_cluster_checks/report_generator.py`
- Rules engine: `sap_cluster_checks/rules/engine.py`

## Output files
- Default output directory: `./results/` (gitignored) - contains reports, configs, and access state
- Report YAMLs and PDFs always have timestamps in filenames
- State files (`cluster_access_config.yaml`, `last_run_status.yaml`) need stable names - the tool reads them back on subsequent runs
- Config reference files (`{cluster}_config.yaml`) are write-only snapshots and include timestamps

## Conventions
- All communication, documentation, and commit messages are in English
- Commit messages: do NOT add Co-Authored-By lines. When AI produced part or all of the change, append an `Assisted-by: <tool>` trailer instead (see CONTRIBUTING.md "AI attribution")
- Use standard hyphens (`-`) in markdown and text. Never use em-dashes or en-dashes.
- Always add new tests when adding or changing functionality (engine operators, validation logic, etc.)
