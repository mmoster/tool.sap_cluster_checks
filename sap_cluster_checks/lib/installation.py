"""
Installation and guidance functions for SAP Pacemaker Cluster Health Check.

This module contains functions for displaying:
- Installation guides
- Step descriptions
- Troubleshooting suggestions
"""

import logging
from pathlib import Path

from .guide_blocks import SAPHANA_RESOURCES, STONITH_OPTION_B

logger = logging.getLogger(__name__)


def get_redhat_doc_urls(rhel_major: int = 9) -> dict:
    """Return Red Hat documentation URLs for the given RHEL major version.

    Args:
        rhel_major: RHEL major version (8, 9, 10, ...). Defaults to 9.

    Returns:
        Dict with keys: ha_clusters, ha_quorum, ha_fencing, sap_solutions,
        sap_scale_up, sap_scale_out
    """
    v = rhel_major
    base = "https://docs.redhat.com/en/documentation"
    ha = f"{base}/red_hat_enterprise_linux/{v}/html/configuring_and_managing_high_availability_clusters"
    sap_base = f"{base}/red_hat_enterprise_linux_for_sap_solutions/{v}"
    # SAP-specific guides: RHEL 8 uses "Automating...", RHEL 9+ uses "Deploying..."
    # RHEL 10+ SAP deployment guides not yet published - use RHEL 9 URLs as fallback
    # TODO: When RHEL 10 SAP guides are published, bump cap to 10:
    #       sap_ver = v if v <= 10 else 10
    #       RHEL 10 is expected to use the same "Deploying..." slug as RHEL 9.
    sap_ver = v if v <= 9 else 9
    sap_guide_base = f"{base}/red_hat_enterprise_linux_for_sap_solutions/{sap_ver}"
    if v <= 8:
        scale_up = f"{sap_guide_base}/html/automating_sap_hana_scale-up_system_replication_using_the_rhel_ha_add-on/"
        scale_out = f"{sap_guide_base}/html/automating_sap_hana_scale-out_system_replication_using_the_rhel_ha_add-on/"
    else:
        scale_up = f"{sap_guide_base}/html/deploying_sap_hana_scale-up_system_replication_high_availability/"
        scale_out = f"{sap_guide_base}/html/deploying_sap_hana_scale-out_system_replication_high_availability/"
    multitarget_dr = f"{sap_guide_base}/html/configuring_sap_hana_scale-up_multitarget_system_replication_for_disaster_recovery/"
    return {
        "ha_clusters": f"{ha}/",
        "ha_quorum": f"{ha}/assembly_configuring-cluster-quorum-configuring-and-managing-high-availability-clusters",
        "ha_fencing": f"{ha}/assembly_configuring-fencing-configuring-and-managing-high-availability-clusters",
        "sap_solutions": f"{sap_base}/",
        "sap_scale_up": scale_up,
        "sap_scale_out": scale_out,
        "sap_multitarget_dr": multitarget_dr,
    }


def print_guide(rhel_major: int = 9):
    """Print detailed usage guide.

    Args:
        rhel_major: RHEL major version for documentation URLs. Defaults to 9.
    """
    urls = get_redhat_doc_urls(rhel_major)
    print("""
===============================================================================
                    SAP Pacemaker Cluster Health Check - Guide
===============================================================================

QUICK START
-----------
  1. Run directly on a cluster node (auto-detects local mode):
     ./sap_cluster_checks.py

  2. Check a live cluster remotely (auto-discovers all members):
     ./sap_cluster_checks.py hana01

  3. Analyze SOSreports offline:
     ./sap_cluster_checks.py -s /path/to/sosreports/

  4. Show current configuration:
     ./sap_cluster_checks.py --show-config

WORKFLOW
--------
  Step 1: ACCESS DISCOVERY
    The tool first discovers how to access your nodes:
    - SSH direct access (preferred)
    - Ansible inventory
    - SOSreport directories

    Example: ./sap_cluster_checks.py --access-only hana01

  Step 2: CLUSTER DISCOVERY
    From the first reachable node, discovers all cluster members:
    - Uses: crm_node -l, pcs status nodes, corosync-cmapctl
    - Saves cluster name for future runs

    Example: ./sap_cluster_checks.py -C mycluster  # Use saved cluster

  Step 3: HEALTH CHECKS
    Runs all CHK_*.yaml rules against discovered nodes:
    - Cluster configuration (quorum, fencing, resources)
    - Pacemaker status (nodes, resources, failures)
    - SAP-specific (HANA SR status, hooks, systemd)

    Example: ./sap_cluster_checks.py --list-rules  # See all checks

  Step 4: REPORT GENERATION
    Generates YAML report with all findings:
    - Critical failures (must fix)
    - Warnings (should review)
    - Passed checks

COMMON USE CASES
----------------
  Run on the cluster node itself (local mode):
    ./sap_cluster_checks.py              # Auto-detects local mode
    ./sap_cluster_checks.py --local      # Explicit local mode

  Live cluster check from remote:
    ./sap_cluster_checks.py hana01 hana02

  SOSreport analysis (auto-extracts .tar.xz):
    ./sap_cluster_checks.py -s /path/to/sosreports/

  Debug mode (verbose output):
    ./sap_cluster_checks.py -d hana01

  Use saved cluster:
    ./sap_cluster_checks.py -C production_cluster

  Skip specific steps:
    ./sap_cluster_checks.py --skip sap report hana01

  Force re-discovery:
    ./sap_cluster_checks.py -f hana01

  Ansible inventory group:
    ./sap_cluster_checks.py -g sap_hana_cluster

OPTIONS REFERENCE
-----------------
  Input Sources:
    (none)            Auto-detect local mode (on cluster node)
    <hosts>           Hostnames to check (auto-discovers cluster)
    -H, --hosts-file  File with hostnames (one per line)
    -s, --sosreport   Directory with SOSreport archives
    -g, --group       Ansible inventory group filter
    -C, --cluster     Use saved cluster name
    -l, --local       Explicit local mode (on cluster node)

  Actions:
    -a, --access-only  Only run access discovery
    -S, --show-config  Show current configuration
    -D, --delete-reports Delete report files (keeps node config)
    -L, --list-rules   List available health checks
    -G, --guide        Show this guide

  Modifiers:
    -d, --debug       Debug mode (verbose)
    -f, --force       Force re-discovery
    -w, --workers     Parallel workers (default: 10)
    -r, --rules-path  Custom rules directory

AUTOMATION & CRONJOB SUPPORT
----------------------------
  The tool is designed to run unattended (cron, pipelines, scripts):

  - Menu auto-timeouts: the post-run menu auto-quits after 20 seconds of
    inactivity. Every other prompt blocks until answered (Ctrl+C
    cancels). The cluster selection never auto-selects: several
    clusters without -C/--cluster abort non-interactive runs with
    exit code 2 and the list of cluster_ids.
  - Non-TTY detection: When stdin is not a terminal (piped/cron), all
    interactive prompts are skipped automatically
  - Spinner suppression: Progress animations are disabled when stdout
    is not a terminal (redirected to file/pipe)
  - Exit codes: Returns non-zero on critical failures for scripting
  - YAML output: Machine-readable results in last_run_status.yaml
  - PDF can be skipped: --no-pdf avoids PDF generation overhead

  Example cronjob:
    0 6 * * 1 /opt/sap-cluster-checks/sap_cluster_checks.py --local \
        --no-update-check --no-pdf >> /var/log/sap_healthcheck.log 2>&1

AUTO-DETECTION & INTELLIGENCE
-----------------------------
  The tool automatically detects and adapts to your environment:

  - RHEL version: Reads /etc/redhat-release (supports RHEL 8, 9, 10)
  - Pacemaker version: Detects from installed RPM
  - Cluster type: Scale-Up vs Scale-Out (based on clone-max value)
  - Architecture type: ANGI (sap-hana-ha) vs legacy (resource-agents-sap-hana)
  - HANA SID & instance: Discovers sidadm user, SID, instance number
  - HANA running status: Detects if database is running or stopped
  - Cluster status: Warns if Pacemaker/Corosync not running, falls back
    to static corosync.conf analysis
  - Hostname aliases: Resolves mismatches between corosync node names
    and system hostnames via /etc/hosts IP matching (SOSreport mode)
  - Majority maker: Identifies majority maker nodes in Scale-Out clusters

SOSREPORT SPECIAL FEATURES
--------------------------
  SOSreport analysis works entirely offline (no SSH to cluster nodes):

  Supported formats:
    .tar.xz, .tar.gz, .tar.bz2, .tar (plain uncompressed)

  Features:
  - Auto-extraction: Archives extracted automatically in parallel
  - SOSreport-only mode: With -s flag, skips all SSH access attempts
    and works purely from SOSreport data
  - Hostname alias resolution: Matches corosync node names to SOSreport
    hostnames via /etc/hosts IP cross-referencing
  - Cluster name detection: Extracts cluster name from corosync.conf
    inside the SOSreport
  - Complete SOSreport workflow (-R): Discover cluster from seed node,
    configure SAP extensions, create and fetch SOSreports in one step

  SOSreport collection examples:
    ./sap_cluster_checks.py -R hana01                  # Full workflow
    ./sap_cluster_checks.py -R hana01 --configure-extensions  # Auto-config
    ./sap_cluster_checks.py -F mycluster               # Fetch existing
    ./sap_cluster_checks.py -F mycluster --create-sosreports  # Create & fetch

PERFORMANCE FEATURES
--------------------
  - TCP port pre-check: Before SSH login, checks if port 22 is open
    (2s timeout). Unreachable nodes are skipped immediately instead of
    waiting for SSH timeout (~14s per node)
  - Parallel execution: Health checks run in parallel within phases
    (configurable: -w/--workers, default 10)
  - Parallel extraction: SOSreport archives extracted in parallel
  - Config caching: Cluster topology saved in cluster_access_config.yaml,
    subsequent runs reuse discovery results (use -f to force re-discovery)

VERSION & UPDATE CHECK
----------------------
  - Passive check: on interactive (TTY) startup, the tool compares its
    local git HEAD with the remote and prints
    "[INFO] A newer version is available (N commit(s) behind)"
  - Updates are manual - when you see the notice, run 'sap-hc --update'
    yourself; the tool never updates or restarts itself
  - Skipped when running as root (the fetch would be a network call
    from a privileged process the user never asked for)
  - Disable: --no-update-check skips the check entirely

LESS-KNOWN FLAGS
----------------
  -a, --access-only      Only discover cluster access, skip health checks
  -E, --export-ansible   Export cluster config as Ansible group_vars YAML
  --strict               Strict mode - all checks required, no soft-skip
  --skip STEPS           Skip steps: access, config, pacemaker, sap, report
  --suggest STEP         Show troubleshooting suggestions for a step
  --suggest auto         Auto-detect failing step and show suggestions
  -w N, --workers N      Parallel workers for rule execution (default: 10)
  -r PATH                Custom rules directory (CHK_*.yaml files)
  -c DIR, --config-dir   Custom config directory
  --create-sosreports    Auto-create missing SOSreports (with -F)
  --configure-extensions Auto-configure SAP extensions (with -R)

TROUBLESHOOTING
---------------
  No SSH access:
    - Check SSH keys: ssh-copy-id root@hana01
    - Try: ./sap_cluster_checks.py -d hana01  # Debug output

  Commands timing out:
    - Some SAP commands are slow, tool uses 15s timeout
    - Use SOSreports for offline analysis

  Wrong nodes discovered:
    - Specify nodes explicitly: ./sap_cluster_checks.py hana01 hana02
    - Use hosts file: ./sap_cluster_checks.py -H my_hosts.txt

DOCUMENTATION
-------------""")
    print(f"""  SAP HANA Platform:
    https://help.sap.com/docs/SAP_HANA_PLATFORM

  SAP HANA System Replication:
    https://help.sap.com/docs/SAP_HANA_PLATFORM/6b94445c94ae495c83a19646e7c3fd56

  SAP HANA Administration Guide:
    https://help.sap.com/docs/SAP_HANA_PLATFORM/6b94445c94ae495c83a19646e7c3fd56/330e5550b09d4f0f8b6cceb14a1f956d.html

  Red Hat HA Clusters:
    {urls["ha_clusters"]}

  Red Hat SAP HANA HA:
    {urls["sap_solutions"]}

  Red Hat SAP HANA Scale-Up HA:
    {urls["sap_scale_up"]}

  Red Hat SAP HANA Scale-Out HA:
    {urls["sap_scale_out"]}

  Red Hat SAP HANA Multitarget DR:
    {urls["sap_multitarget_dr"]}

  Pacemaker Documentation:
    https://clusterlabs.org/pacemaker/doc/

  ClusterLabs Wiki:
    https://wiki.clusterlabs.org/

HEALTH CHECK RULES
------------------
  Rules are defined in YAML files (CHK_*.yaml). Each rule specifies:
    - Command to run (live_cmd) or SOSreport path (sos_path)
    - Parser to extract values (regex patterns)
    - Validation logic (expectations)

  Custom rules: ./sap_cluster_checks.py -r /path/to/my_rules/

===============================================================================
""")


def print_steps():
    """Print all health check steps with descriptions."""
    print("""
===============================================================================
                    SAP Cluster Health Check - Steps
===============================================================================

STEP        DESCRIPTION                              SUGGESTIONS
----        -----------                              -----------
install     Full installation guide for SAP HANA     --suggest install
            HA cluster (packages, setup, config)

access      Discover access to cluster nodes         --suggest access
            (SSH, Ansible, SOSreports)

config      Check cluster configuration              --suggest config
            (quorum, corosync, node status)

pacemaker   Check Pacemaker/Corosync                 --suggest pacemaker
            (STONITH, resources, fencing)

sap         Check SAP HANA configuration             --suggest sap
            (System Replication, HA/DR hooks)

report      Generate health check report             (no suggestions)

===============================================================================

USAGE EXAMPLES
--------------
  # Show full installation guide
  ./sap_cluster_checks.py --suggest install

  # Run all steps
  ./sap_cluster_checks.py hana01

  # Skip specific steps
  ./sap_cluster_checks.py --skip sap report hana01

  # Only run access discovery
  ./sap_cluster_checks.py --access-only hana01

  # Get suggestions for a step
  ./sap_cluster_checks.py --suggest config

  # Get suggestions for all steps
  ./sap_cluster_checks.py --suggest all

===============================================================================
""")


def _load_suggestion(step: str, rhel_major: int = 9) -> str:
    """Render a step's suggestion from its data file.

    M2 (five-pillar review): the guide text is data - 560 lines of
    triple-quoted strings left the code and live in
    sap_cluster_checks/guides/suggestions/<step>.txt. Only the shared
    command blocks (guide_blocks) and the RHEL-version URLs are
    substituted, by plain replacement: any other braces in the text
    stay literal.
    """
    path = Path(__file__).parent.parent / "guides" / "suggestions" / f"{step}.txt"
    if not path.is_file():
        return f"No suggestions available for '{step}'"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:  # noqa: BLE001 - degrade visibly, keep the CLI usable
        logger.warning("reading guide %s failed: %s", path, e)
        return f"No suggestions available for '{step}'"
    urls = get_redhat_doc_urls(rhel_major)
    for key, value in (
        ("STONITH_OPTION_B", STONITH_OPTION_B),
        ("SAPHANA_RESOURCES", SAPHANA_RESOURCES),
        ("url_scale_up", urls["sap_scale_up"]),
        ("url_scale_out", urls["sap_scale_out"]),
        ("rhel_major", str(rhel_major)),
    ):
        text = text.replace("{" + key + "}", value)
    return text


def print_suggestions(step: str, rhel_major: int = 9):
    """Print detailed suggestions for a specific step.

    Args:
        step: Step name (access, config, pacemaker, sap, install, all).
        rhel_major: RHEL major version for documentation URLs. Defaults to 9.
    """
    if step == "all":
        for s in ["install", "access", "config", "pacemaker", "sap"]:
            print(_load_suggestion(s, rhel_major))
    else:
        print(_load_suggestion(step, rhel_major))
