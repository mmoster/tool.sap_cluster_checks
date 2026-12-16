# Advanced Usage

Details that go beyond the quick start: working with the saved
configuration, verbose audit reports, and the PDF color palette.
The condensed overview lives in the
[README](../README.md); every option is documented by `sap-hc -h`
and every check by `sap-hc --describe`.

## Configuration

Results are stored in `cluster_access_config.yaml`:

```yaml
clusters:
  my_cluster:
    nodes:
    - hana01
    - hana02
nodes:
  hana01:
    hostname: hana01
    ssh_reachable: true
    preferred_method: ssh
```

### Viewing Configuration

```bash
# Show all discovered clusters and nodes
./sap_cluster_checks.py --show-config

# Show config for a specific cluster
./sap_cluster_checks.py --show-config my_cluster

# Show config for cluster containing a specific node
./sap_cluster_checks.py -S hana01
```

**Example Output:**

```
--- Cluster: my_cluster ---
    Nodes: hana01, hana02
    Discovered from: hana01
    Discovered at: 2026-04-16T16:30:40
    Cluster status: Running

    Cluster Configuration:
    --------------------------------------------
      # Node 1
      node1_hostname: hana01
      node1_fqdn: hana01.example.com
      node1_ip: 192.168.5.232

      # Node 2
      node2_hostname: hana02
      node2_fqdn: hana02.example.com
      node2_ip: 192.168.5.233

      # Virtual IP Configuration
      vip: 192.168.5.231
      vip_resource: vip_RH2_HDB00
      secondary_vip: 192.168.5.234

      # System Replication
      replication_mode: sync
      operation_mode: logreplay
      site1_name: DC1

      # STONITH/Fencing
      stonith_device: my_fence
      pcmk_host_map: hana01:hana01-ipmi;hana02:hana02-ipmi

      # Cluster Properties
      automated_register: true
      prefer_site_takeover: true
      duplicate_primary_timeout: 7200
      secondary_read: true
```

Delete with `-D` to restart the investigation from scratch.

### Reusing Access Discovery

By default, access discovery runs from scratch on every invocation - even if `cluster_access_config.yaml` already exists. This ensures the tool always reflects the current state of the cluster.

To reuse the cached config from a previous run (e.g., in CI/CD pipelines or repeated testing), set the `SAP_HA_CHECK_REUSE_CONFIG` environment variable or use the `--reuse-config` flag:

```bash
# Environment variable (accepts 1, true, or yes)
export SAP_HA_CHECK_REUSE_CONFIG=1
./sap_cluster_checks.py

# CLI flag (equivalent)
./sap_cluster_checks.py --reuse-config

# Force fresh discovery even when reuse is enabled
SAP_HA_CHECK_REUSE_CONFIG=1 ./sap_cluster_checks.py -f
```

### Environment Variables

| Variable | Effect |
|---|---|
| `SAP_HA_CHECK_REUSE_CONFIG` | Reuse the saved access config (see above; accepts `1`, `true`, `yes`) |
| `SAP_HC_RECORD` | Record every SSH/SCP/ansible/local call to this JSONL file (secrets redacted) - used to build the replay corpora (`tests/fixtures/ssh_replay/`) |
| `ANSIBLE_INVENTORY` | Inventory path for the ansible access discovery, tried when no configured inventory is found |
| `USER` | Fallback SSH user for probes without an explicit user (before `root`) |

| Flag / Variable | Behavior |
|-----------------|----------|
| *(default)* | Fresh discovery every run |
| `--reuse-config` or `SAP_HA_CHECK_REUSE_CONFIG=1` | Reuse existing `cluster_access_config.yaml` |
| `-f` / `--force` | Always force fresh discovery (overrides reuse) |

### Audit & Compliance Mode

Use `-v` (verbose) to generate a complete PDF report documenting **all** health checks - not just failures. This is ideal for audits, compliance reviews, or handover documentation:

```bash
./sap_cluster_checks.py --local -v
```

The verbose report includes every check with its full result, the discovered cluster configuration, and system details - providing a complete snapshot of your cluster's health status.

## PDF Color Scheme

The PDF report defaults to **Red Hat brand colors**. To use a custom palette instead, edit the `PdfColors` class in `sap_cluster_checks/report/theme.py` and adjust the RGB tuples:

```python
class PdfColors:
    RED = (204, 0, 0)  # Red Hat Red
    DARK_RED = (163, 0, 0)  # Darker red for headers
    ...
```

All report elements (headers, status badges, tables, recommendation boxes) read their colors from this one class, so changing a value takes effect everywhere.

## Platform Compatibility Matrix

This tool uses platform-specific commands and paths. The following matrix shows what is supported:

| Component | Supported | Not Supported |
|-----------|-----------|---------------|
| **Operating System** | RHEL for SAP Solutions 8.x, 9.x, 10.x | SLES for SAP, other Linux distributions |
| **Cluster Stack** | Pacemaker/Corosync with `pcs` CLI | Pacemaker/Corosync with `crmsh` (SUSE) |
| **Cluster Topology** | Scale-Up (2+ nodes), Scale-Out (4+ nodes + majority maker) | ASCS/ERS (planned), standalone HANA |
| **Resource Agents** | `sap-hana-ha` (ANGI, RHEL 9+), `resource-agents-sap-hana` (classic), `resource-agents-sap-hana-scaleout` (classic) | SUSE resource agents (`SAPHanaSR`, `SAPHanaSR-ScaleOut`) |
| **Fencing** | All STONITH agents supported by RHEL | - |
| **Subscription** | Red Hat Subscription Manager (`subscription-manager`) | SUSEConnect, zypper |
| **Package Manager** | `rpm`, `dnf`/`yum` | `zypper` |
| **OS Detection** | `/etc/redhat-release` | `/etc/os-release` (generic), `/etc/SuSE-release` |
| **Python** | 3.9+ (RHEL 9/10 system Python; RHEL 8 via `python39` AppStream) | Python 2.x, Python 3.6-3.8 |
| **Access Methods** | Local, SSH, Ansible, SOSreport | - |

> **Note:** Red Hat-specific dependencies include `pcs` (cluster CLI), `subscription-manager` (entitlement), `/etc/redhat-release` (version detection), and Red Hat-branded PDF report formatting. Contributions to support additional platforms are welcome.

## Test Sequence

See [test_sequence.md](test_sequence.md) for the full execution order of all built-in health checks, including steps, phases, gates, and the read-only commands used.

## Upgrading

The tool never updates itself automatically. `sap-hc --update` is the
explicit admin-invoked upgrade for git deployments:

```bash
sap-hc --update            # fast-forward to the newest release tag
sap-hc --update main       # newest main-branch state (development)
sap-hc --update --yes      # scripted, no confirmation prompt
```

It refuses a dirty working tree, shows the version delta (with a
breaking-change hint on major jumps), asks for confirmation,
fast-forwards only (never merges diverged history), reinstalls the
package when it is pip-installed, and verifies the new version.
Full topic: `sap-hc --describe update`.

### Fallback: first upgrade from a v2 deployment

v2 deployments do not know `--update` - bring them to a current
version once, manually:

```bash
cd ~/markus/tool.sap_cluster_checks
git fetch origin --tags
git stash                      # only if you have local changes
git merge --ff-only "$(git tag -l 'v*' | sort -V | tail -1)"   # newest release tag
git merge --ff-only origin/main                                  # or the newest main state
python3 -m pip install -e .    # REQUIRED: regenerates the sap-hc wrapper
sap-hc --version               # verify
```

v3.0.0 dropped the `tool` import namespace (`tool.sap_cluster_checks`
became `sap_cluster_checks`), so the pip-installed `sap-hc` wrapper
must be regenerated - without the reinstall it fails with an
ImportError. From then on, `sap-hc --update` handles every upgrade.

pipx/wheel installations are not git deployments: upgrade with
`pipx upgrade sap-cluster-checks` or reinstall from the latest
release wheel (see README).
