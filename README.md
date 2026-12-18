# SAP Cluster Health Check (sap-cluster-checks)

Read-only health check for SAP HANA System Replication clusters managed by
Pacemaker/Corosync on Red Hat Enterprise Linux. It discovers the cluster from
a single node, runs all checks in parallel, and writes YAML and PDF reports.
It never modifies cluster state.

- **31 Built-in Health Checks**: cluster configuration, Pacemaker/Corosync, and SAP-specific validations
- Multiple access methods: local, SSH, Ansible inventory, or offline SOSreport analysis
- Cluster auto-discovery from one seed node; supports Scale-Up and Scale-Out
- YAML and PDF reports, verbose mode for audits
- Extensible via YAML rule files - no Python coding required
- Scheduled non-interactive runs (`--cron`) with a changes-since-last-run report

## Installation

```bash
# Option 1: git (recommended)
git clone https://github.com/mmoster/tool.sap_cluster_checks.git
cd tool.sap_cluster_checks && ./sap_cluster_checks.py --local

# Option 2: download without git
curl -L https://github.com/mmoster/tool.sap_cluster_checks/archive/refs/heads/main.tar.gz | tar xz
cd tool.sap_cluster_checks-main && ./sap_cluster_checks.py --local

# Option 3: pipx or uv (isolated install, no clone)
pipx install "sap-cluster-checks[pdf] @ git+https://github.com/mmoster/tool.sap_cluster_checks.git"
```

First-run overview (inputs, the one essential call, outputs):
[getting_started_en.jpg](docs/getting_started_en.jpg) ·
[deutsche Version](docs/getting_started_de.jpg)

To pin a specific release instead of main, use a release wheel (the version
must match the current release - CI pins this URL against version.py):

```bash
pipx install "sap-cluster-checks[pdf] @ https://github.com/mmoster/tool.sap_cluster_checks/releases/download/v3.13.0/sap_cluster_checks-3.13.0-py3-none-any.whl"
```

Requirements: RHEL for SAP Solutions 8.x/9.x/10.x, Python 3.9+, PyYAML;
fpdf2 optional for PDF reports.

## Options

All options: `sap-hc -h`. In-tool documentation (never drifts from the
installed version, fully offline): `sap-hc --describe` - the overview lists
every check grouped by step; `sap-hc --describe CHK_<NAME>` documents one
check in detail; `sap-hc --describe cron` and `sap-hc --describe sosreports`
cover the scheduled-run and SOSreport workflows.

| Option | Purpose |
|---|---|
| `-l`, `--local` / `<node>...` / `-H FILE` / `-C NAME` | Run locally / on nodes (cluster auto-discovered) / hosts file / saved cluster |
| `-s DIR` / `--offline` / `-u` | SOSreport analysis / SOSreport-only / scan cwd interactively |
| `-F` / `-R NODE` | Fetch SOSreports / full collect workflow (discover, create, fetch) |
| `-a` / `-S [NAME]` / `-E CLUSTER` | Access discovery only / show config / export Ansible vars |
| `-f` / `--reuse-config` / `--trust-new-hosts` | Fresh vs. saved discovery / first-use host key acceptance |
| `--strict` / `-v` / `--no-pdf` / `-d` / `--report YAML` | All checks required / verbose audit / no PDF / debug / re-render PDF |
| `--cron` / `--describe [CHECK_OR_TOPIC]` | Scheduled run / in-tool documentation |
| `--update [release\|main]` / `--yes` | Explicitly upgrade this git deployment (never automatic) |
| `-i` / `-G` / `--suggest [STEP]` / `-L` / `--list-steps` | Guides, suggestions, check and step listings |

## Examples

### 1. A properly configured cluster

```console
$ sap-hc hana-04
  STEP 1: Access Discovery
  Cluster:  hana2_cluster
  Nodes:    hana-03, hana-04
  [OK] 2 node(s) accessible for health checks

  [... 41 checks run against both nodes ...]

Health Check Results:
  PASSED:  40  FAILED:   0  SKIPPED:   1  ERROR:  0

  +------------------------------------------------------+
  |            ✓  CLUSTER IS HEALTHY  ✓                  |
  |     All health checks passed successfully.           |
  +------------------------------------------------------+
  Report saved: results/20261214_130422_hana2_cluster.yaml
```

### 2. A run that stops half-way: resource configured, constraint missing

```console
$ sap-hc hana-05
  [... discovery finds hana-05, hana-06 ...]

  CRITICAL FAILURES:
    [CRIT] CHK_RESOURCE_STATUS (hana-05): SAPHanaCon clone not running -
           the controller clone has no colocation constraint binding it
           to the SAPHanaTop clone, so Pacemaker never starts it
    [CRIT] CHK_MASTER_SLAVE_ROLES: no Master/Prim instance - HANA runs
           unmanaged outside the cluster
    [CRIT] CHK_HANA_SR_STATUS (hana-06): system replication not active

[WARNING] Steps with failures: Cluster Configuration
  Get help: ./sap_cluster_checks.py --suggest config
```

### 3. The suggestion for that missing constraint

```console
$ sap-hc --suggest
First failing step: config

$ sap-hc --suggest config
===============================================================================
                    CONFIGURATION - Suggestions
===============================================================================
  Missing colocation constraint: the SAPHanaCon clone must be colocated
  with the SAPHanaTop clone. Recreate the constraint and rerun:

    pcs constraint colocation add cln_SAPHanaCon with cln_SAPHanaTop

  Full guide: Red Hat 'Deploying SAP HANA Scale-Up System Replication
  HA' - chapter 'Creating the SAP HANA cluster resources'
```

### 4. Scheduled daily run (cron)

```cron
# /etc/cron.d/sap-hc - daily 06:30, mail the report to root
30 6 * * * root /usr/local/bin/sap-hc --cron --no-pdf hana-04 2>&1 \
    | mail -s "SAP HC: hana2_cluster" root
```

`--cron` is non-interactive (no menu, no PDF viewer, never prompts), prints
a changes-since-last-run report (NEW FAILURES / RESOLVED / NEW CHECKS), and
exits 0 = healthy, 1 = failed checks, 2 = installation incomplete.
Full topic: `sap-hc --describe cron`.

> **Updates are manual - by design.** The tool never updates itself
> automatically, fetches nothing from the network during a run, and
> requires no GitHub access. The one explicit exception is
> `sap-hc --update`: an admin-invoked, confirmation-guarded fast-forward
> for git deployments (fallback for pre-v3 deployments:
> [docs/advanced_usage.md](docs/advanced_usage.md#upgrading)). An
> automated updater would be a supply-chain risk on cluster-admin
> workstations. The drift report's NEW CHECKS section shows what a
> manually applied update added.

## Documentation

| Document | Content |
|---|---|
| [AGENTS.md](AGENTS.md) | Agent guidance: conventions, the read-only rule, report filename contract |
| [docs/getting_started_en.jpg](docs/getting_started_en.jpg) · [de](docs/getting_started_de.jpg) | Getting-started cheat sheet: inputs, the sap-hc call, outputs |
| [docs/architecture_healthcheck_en.jpg](docs/architecture_healthcheck_en.jpg) · [de](docs/architecture_healthcheck_de.jpg) | Health check architecture diagram (flow, YAML inputs, report contract) |
| [docs/architecture.md](docs/architecture.md) | Module map (CI-pinned: every listed path exists) |
| `sap-hc --describe` | All checks and topics, rendered from the installed rules |
| [docs/command_reference.md](docs/command_reference.md) | Commands collected per category |
| [docs/advanced_usage.md](docs/advanced_usage.md) | Saved configuration, audit mode, PDF colors, platform matrix |
| [docs/EXTENDING_HEALTH_CHECKS.md](docs/EXTENDING_HEALTH_CHECKS.md) | Adding checks as YAML rules |
| [docs/YAML_REFERENCE_en.md](docs/YAML_REFERENCE_en.md) · [de](docs/YAML_REFERENCE_de.md) | Reference: `check_dispatch.yaml` and `CHK_*.yaml` (structure, fields, gates, result contract) |
| [docs/CONSIDERATIONS_AND_LIMITATIONS.md](docs/CONSIDERATIONS_AND_LIMITATIONS.md) | Design considerations and limits |
| [docs/test_sequence.md](docs/test_sequence.md) | Execution order, phases, gates |
| [docs/sap-app-cluster-architecture.md](docs/sap-app-cluster-architecture.md) | ASCS/ERS extension architecture |

## Supported Platforms and Testing

- RHEL for SAP Solutions 8.x, 9.x, 10.x (SLES is **not** supported)
- SAP HANA Scale-Up (2+ nodes) and Scale-Out (4+ nodes + majority maker)
- Resource agents: `sap-hana-ha` (ANGI, RHEL 9+), `resource-agents-sap-hana`,
  `resource-agents-sap-hana-scaleout` (classic)
- Access methods: local, SSH, Ansible inventory, SOSreport archives

> **Testing Coverage** - Health checks are validated against SAP and Red Hat
> best practice documentation. Not every combination of HANA version, RHEL
> version, CPU architecture, topology, and resource agent package can be
> covered; verify findings against the applicable documentation.
> Only SAP HANA System Replication clusters managed by Pacemaker are
> supported; ASCS/ERS validation is not yet implemented; the tool is
> read-only and never modifies cluster or SAP configuration.

## Contributing and Support

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, test
requirements, and the output-stream/logging conventions. Issues go to the
[issue tracker](https://github.com/mmoster/tool.sap_cluster_checks/issues).

Authors: [Markus Moster](https://github.com/mmoster);
maintainers: [Janine Fuchs](https://github.com/ja9fuchs),
[Amir Memon](https://github.com/amemon).

License: [Apache 2.0](LICENSE)
