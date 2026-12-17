"""
SAP Pacemaker Cluster Health Check - Access Discovery Module

Discovers available access methods to cluster nodes:
1. SSH direct access (preferred)
2. Ansible inventory
3. SOSreport files

Results are stored in a YAML config file for incremental investigation.
"""

import argparse
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from .. import executor
from .models import NodeAccess, AccessConfig, asdict
from .config_display import show_config, delete_config
from .sosreport_discovery import SOSReportDiscoveryMixin
from .ssh_discovery import SSHDiscoveryMixin

logger = logging.getLogger(__name__)


def filter_hosts_by_group(ansible_hosts: dict, group: str) -> dict:
    """Filter ansible host info dicts by group membership.

    THE '--group' filter (review round 2, C11): hosts carry their group
    chain in info['groups'] (see _parse_ansible_inventory). A host
    without a 'groups' key matches no specific group - old-shape data
    must not silently pass the filter.
    """
    if group == "all":
        return dict(ansible_hosts)
    return {
        hostname: info
        for hostname, info in ansible_hosts.items()
        if group in (info.get("groups") or [])
    }


class AccessDiscovery(SOSReportDiscoveryMixin, SSHDiscoveryMixin):
    """Discovers and validates access methods to cluster nodes."""

    CONFIG_FILE = "cluster_access_config.yaml"
    ANSIBLE_CFG_LOCATIONS = [
        "./ansible.cfg",
        os.path.expanduser("~/.ansible.cfg"),
        "/etc/ansible/ansible.cfg",
    ]
    DEFAULT_ANSIBLE_INVENTORY = "/etc/ansible/hosts"
    SSH_TIMEOUT = 5
    MAX_WORKERS = 10

    def __init__(  # pylint: disable=unknown-option-value,too-many-positional-arguments
        self,
        config_dir: str = ".",
        sosreport_dir: Optional[str] = None,
        hosts_file: Optional[str] = None,
        force_rediscover: bool = False,
        debug: bool = False,
        ansible_group: Optional[str] = None,
        skip_ansible: bool = False,
        cluster_name: Optional[str] = None,
        local_mode: bool = False,
        force_offline: bool = False,
    ):
        self.config_dir = Path(config_dir)
        self.config_path = self.config_dir / self.CONFIG_FILE
        self.sosreport_dir = sosreport_dir
        self.hosts_file = hosts_file
        self.force_rediscover = force_rediscover
        self.debug = debug
        self.ansible_group = ansible_group
        self.skip_ansible = skip_ansible
        self.cluster_name = cluster_name
        self.local_mode = local_mode
        # Prefer SOSreport data even when SSH works (--offline: for
        # historical SOSreports where live data would mix timeframes)
        self.force_offline = force_offline
        self.local_hostname = None
        self.config = self._load_or_create_config()

    def _load_or_create_config(self) -> AccessConfig:
        """Load existing config or create new one.

        By default, discovery always runs from scratch. To reuse a previously
        saved config set the environment variable SAP_HA_CHECK_REUSE_CONFIG=1
        (or use the --reuse-config CLI flag).  The -f/--force flag always
        overrides and forces a fresh discovery.
        """
        reuse_config = os.environ.get("SAP_HA_CHECK_REUSE_CONFIG", "").strip()
        allow_reuse = reuse_config in ("1", "true", "yes")

        if self.config_path.exists() and allow_reuse and not self.force_rediscover:
            print(f"Loading existing config from {self.config_path}")
            print("  (SAP_HA_CHECK_REUSE_CONFIG is set)")
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                if not isinstance(data, dict):
                    raise ValueError("file does not contain a YAML mapping")
                config = AccessConfig(**data)
                # Clear old nodes if hosts file specified (fresh discovery for those hosts)
                if self.hosts_file:
                    logger.debug("Clearing old nodes for fresh cluster discovery")
                    config.nodes = {}
                return config
            except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
                # E3 (review round 2): one corrupt/half-written saved
                # config crashed every start with REUSE_CONFIG set -
                # fall back to fresh discovery instead of bricking
                print(f"  [WARN] Saved config is unreadable ({e}) - starting fresh discovery")
        if self.force_rediscover:
            print("Starting fresh discovery (--force)")
        return AccessConfig()

    def save_config(self):
        """Save current configuration to YAML file (redacted, 0600)."""
        from ..lib.utils import write_protected

        self.config.discovery_timestamp = datetime.now().isoformat()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        write_protected(
            self.config_path,
            yaml.dump(
                executor.redact_secrets_deep(asdict(self.config)),
                default_flow_style=False,
            ),
        )

    def _discover_sosreport_mode(self):
        """Step 0: the -s SOSreport directory mode.

        Cluster-aware sosreport discovery with selection prompt,
        saved-sosreport reuse and (without --offline) live hardware
        collection per cluster. Returns the FINISHED config when a
        cluster was analyzed; None to fall through to the common
        candidate collection (no usable clusters in the directory).
        Verbatim from discover_all (M2, five-pillar review)."""
        # Use cluster-aware discovery
        clusters = self.discover_sosreports_with_clusters()

        if clusters:
            # Determine which sosreports to use
            sosreports = {}
            # F11 (external audit 2026-12-16): set when 'Analyze all
            # clusters' merged each cluster's own sosreport already
            per_cluster_merged = False

            if len(clusters) > 1:
                # Multiple clusters detected - prompt for selection
                print("\n" + "=" * 63)
                print(" Multiple clusters detected in SOSreports")
                print("=" * 63)
                # Default to the cluster containing CLI-specified nodes
                default_cluster = None
                if self.hosts_file and os.path.exists(self.hosts_file):
                    with open(self.hosts_file, "r", encoding="utf-8") as f:
                        cli_hosts = [
                            line.strip().split()[0]
                            for line in f
                            if line.strip() and not line.strip().startswith("#")
                        ]
                    if cli_hosts:
                        for cname, cinfo in clusters.items():
                            if set(cli_hosts) & set(cinfo["nodes"].keys()):
                                default_cluster = cname
                                break
                selected_cluster = self.prompt_cluster_selection(
                    clusters, default_cluster=default_cluster
                )

                if selected_cluster is None:
                    print("\n[INFO] Cluster selection cancelled.")
                    sys.exit(0)
                elif selected_cluster == "__all__":
                    # Use all sosreports. Register each cluster's
                    # basic info so per-cluster data (and the CIB
                    # extraction below) is NOT silently discarded
                    # (review round 2, C23)
                    cluster_name = list(clusters.keys())[0]
                    print(f"\n[INFO] Analyzing all {len(clusters)} clusters together")
                    for cluster_info in clusters.values():
                        sosreports.update(cluster_info["nodes"])
                    for cname, cinfo in clusters.items():
                        self.config.clusters.setdefault(
                            cname,
                            {
                                "nodes": list(cinfo.get("nodes", {}).keys()),
                                "discovered_from": "sosreport",
                                "discovered_at": datetime.now().isoformat(),
                            },
                        )
                    # F11 (external audit 2026-12-16): merge each
                    # cluster's OWN first sosreport into its OWN entry.
                    # The old code merged the globally-first sosreport
                    # into the FIRST cluster key - after alias
                    # resolution that key can name a different cluster,
                    # so one cluster could receive another's
                    # SID/VIP/stonith while clusters 2..N got no CIB
                    # config at all.
                    per_cluster_merged = True
                    for cname, cinfo in clusters.items():
                        c_nodes = cinfo.get("nodes", {})
                        if c_nodes:
                            self.merge_first_sosreport_cluster_config(
                                cname, list(c_nodes.values())[0]
                            )
                else:
                    # Use only selected cluster's sosreports
                    cluster_name = selected_cluster
                    sosreports = clusters[selected_cluster]["nodes"]
                    print(f"\n[INFO] Analyzing cluster '{selected_cluster}' only")
                    # Store cluster info
                    self.config.clusters[selected_cluster] = {
                        "nodes": list(sosreports.keys()),
                        "discovered_from": "sosreport",
                        "discovered_at": datetime.now().isoformat(),
                    }
            else:
                # Single cluster - use all sosreports
                cluster_name = list(clusters.keys())[0]
                sosreports = clusters[cluster_name]["nodes"]
                if cluster_name != "(unknown)":
                    print(f"\n[INFO] Single cluster detected: {cluster_name}")
                    self.config.clusters[cluster_name] = {
                        "nodes": list(sosreports.keys()),
                        "discovered_from": "sosreport",
                        "discovered_at": datetime.now().isoformat(),
                    }

            if sosreports:
                print(f"\n[INFO] SOSreport mode: {len(sosreports)} sosreports found")

                # Extract detailed cluster configuration from the first
                # available SOSreport and merge it into the target
                # cluster entry - creating the entry when missing so
                # 'Analyze all clusters' / '(unknown)' selections no
                # longer discard it (review round 2, C23).
                # F11: skipped in --all mode - each cluster got its OWN
                # merge above; the globally-first sosreport can belong
                # to a different cluster than the first cluster key.
                if not per_cluster_merged:
                    first_sosreport = list(sosreports.values())[0]
                    if cluster_name:
                        self.merge_first_sosreport_cluster_config(cluster_name, first_sosreport)

                # Check if cluster was running when SOSreports were captured
                for hostname, sos_path in sosreports.items():
                    was_running, reason = self.was_cluster_running_in_sosreport(sos_path)
                    if not was_running:
                        print(
                            f"\n  \u26a0\ufe0f  WARNING: Cluster was NOT running when {hostname}'s SOSreport was captured"
                        )
                        print(f"     Reason: {reason}")
                        print("     Some health check results may be incomplete or show errors")
                        print("     Consider creating new SOSreports with cluster running\n")
                        break  # Only warn once

                # Extract all expected cluster nodes from corosync.conf
                expected_nodes = set()
                for hostname, sos_path in sosreports.items():
                    nodes_in_cluster = self.get_cluster_nodes_from_sosreport(sos_path)
                    if nodes_in_cluster:
                        expected_nodes.update(nodes_in_cluster)

                # Add the SOSreport hostnames too (in case extraction failed)
                expected_nodes.update(sosreports.keys())

                # Find nodes we don't have SOSreports for
                missing_sosreports = expected_nodes - set(sosreports.keys())

                # Resolve hostname aliases: corosync names may differ from /etc/hostname
                # (e.g., corosync uses "syz2bns2dbn01" but /etc/hostname is "ANL0117800957")
                # When resolved, register under the corosync name (what pacemaker uses)
                # and drop the /etc/hostname duplicate to avoid running checks twice
                resolved_aliases = {}
                # F-2 (re-review 2026-12-17): old-name -> corosync-name
                # mapping so every cluster's node list can be renamed
                # per cluster below; the old code wrote the MERGED
                # sosreport list into the FIRST cluster's entry, so the
                # first cluster absorbed every node of every cluster
                # (and via the per-cluster hardware intersection every
                # node's hardware too - the 6f713e1/F11 regression path).
                alias_renames = {}
                if missing_sosreports:
                    resolved_aliases = self._resolve_sosreport_aliases(
                        sosreports, missing_sosreports
                    )
                    if resolved_aliases:
                        for corosync_name, sos_path in resolved_aliases.items():
                            primary = [h for h, p in sosreports.items() if p == sos_path]
                            primary_name = primary[0] if primary else "?"
                            print(
                                f"\n[INFO] Hostname alias resolved: {corosync_name} = {primary_name} (same host)"
                            )
                            # Re-register sosreport under corosync name, remove /etc/hostname entry
                            sosreports[corosync_name] = sos_path
                            if primary_name in sosreports and primary_name != corosync_name:
                                del sosreports[primary_name]
                                alias_renames[primary_name] = corosync_name
                        # Remove resolved nodes from missing set
                        missing_sosreports -= set(resolved_aliases.keys())
                        # Update cluster nodes list to use corosync names
                        if per_cluster_merged:
                            # --all: each cluster keeps only its OWN
                            # members, renamed to the corosync names
                            for cname, src in clusters.items():
                                cinfo = self.config.clusters.get(cname)
                                if not cinfo:
                                    continue
                                src_nodes = src.get("nodes", {}) or {}
                                cinfo["nodes"] = [
                                    alias_renames.get(node, node) for node in src_nodes
                                ]
                        elif cluster_name and cluster_name in self.config.clusters:
                            self.config.clusters[cluster_name]["nodes"] = list(sosreports.keys())

                if missing_sosreports:
                    print(
                        f"\n[INFO] Cluster has {len(expected_nodes)} nodes, but only {len(sosreports)} sosreports"
                    )
                    print(f"       Missing SOSreports for: {', '.join(sorted(missing_sosreports))}")
                    print("       Attempting SSH access to get live data...")

                # Clear old nodes
                self.config.nodes = {}

                # Get local hostname to detect if we're running on a cluster node
                local_hostname = self.local_hostname or self.get_local_hostname()

                # Live SSH is preferred whenever reachable (user rule):
                # a -s run starts FROM the SOSreports (node list, cluster
                # identification) but collects live data when the nodes
                # are reachable - the archive fills the gaps per check.
                # --offline forces archive-only analysis for historical
                # SOSreports where live data would mix timeframes.
                total_nodes = len(sosreports) + len(missing_sosreports)
                print(f"\n=== Checking access to {total_nodes} cluster node(s) ===")

                all_hosts = dict(sosreports)
                for hostname in missing_sosreports:
                    all_hosts.setdefault(hostname, None)

                with ThreadPoolExecutor(max_workers=min(len(all_hosts), self.MAX_WORKERS)) as pool:
                    futures = {
                        pool.submit(self.check_node_access, hostname, None, sos_path): hostname
                        for hostname, sos_path in all_hosts.items()
                    }
                    for future in as_completed(futures):
                        hostname = futures[future]
                        try:
                            node = future.result()
                            if hostname == local_hostname:
                                node.preferred_method = "local"
                                print(f"  {hostname}: Local (this node) -> local")
                            elif node.sosreport_path and node.ssh_reachable:
                                target = (
                                    "sosreport (offline forced)"
                                    if self.force_offline
                                    else "ssh (live)"
                                )
                                print(f"  {hostname}: SOSreport + SSH({node.ssh_user}) -> {target}")
                            elif node.sosreport_path:
                                print(f"  {hostname}: SOSreport -> sosreport")
                            elif node.ssh_reachable:
                                print(
                                    f"  {hostname}: SSH({node.ssh_user}) -> ssh (live, no SOSreport)"
                                )
                            else:
                                print(f"  {hostname}: NO ACCESS")
                            self.config.nodes[hostname] = asdict(node)
                        except Exception as e:
                            print(f"  {hostname}: Error - {e}")

                # Live-preferred nodes: collect live hardware (adds the
                # primary IP; the archive hardware has none). Stored in
                # the cluster entry; the config extraction unions it
                # with the archive hardware per node.
                if not self.force_offline:
                    from ..lib.node_hardware import collect_via_ssh

                    live_hw = {}
                    for hostname, node_info in self.config.nodes.items():
                        if node_info.get("preferred_method") != "ssh":
                            continue
                        ssh_user = node_info.get("ssh_user") or "root"

                        def _run(cmd, target=hostname, user=ssh_user):
                            ok, out = executor.run_ssh(target, cmd, user=user, timeout=15)
                            return out if ok else ""

                        hw = collect_via_ssh(_run)
                        if hw:
                            live_hw[hostname] = hw
                    if live_hw:
                        # Open question 1 (five-pillar review), confirmed:
                        # this used to store ALL live hardware under the
                        # FIRST cluster's entry while nodes span every
                        # cluster in --all mode - mis-attribution. Each
                        # cluster gets its own members' hardware.
                        for cname, cinfo in self.config.clusters.items():
                            members = set(cinfo.get("nodes", []) or [])
                            if isinstance(members, dict):
                                members = set(members)
                            hw_for_cluster = {h: hw for h, hw in live_hw.items() if h in members}
                            if hw_for_cluster:
                                cinfo["node_hardware"] = hw_for_cluster

                self.config.sosreport_directory = self.sosreport_dir
                self.config.discovery_complete = True
                self.save_config()
                self._print_summary()
                return self.config
        return None

    def _collect_host_candidates(self) -> tuple:
        """Collect the candidate hosts for the non-sosreport modes:
        saved cluster (-C), hosts file/CLI, seed-host cluster
        auto-discovery, ansible inventory, and known sosreport paths.
        Returns (all_hosts, file_hosts). Verbatim from discover_all."""
        all_hosts = {}  # hostname -> {ansible_info, sosreport_path}
        file_hosts = []

        # saved cluster (-C)
        if self.cluster_name:
            if self.cluster_name in self.config.clusters:
                cluster_info = self.config.clusters[self.cluster_name]
                file_hosts = cluster_info.get("nodes", [])
                print(f"\n=== Using saved cluster: {self.cluster_name} ===")
                print(f"  Nodes: {', '.join(file_hosts)}")
                print(f"  Discovered from: {cluster_info.get('discovered_from', 'unknown')}")
                # Clear old nodes - only check this cluster's nodes
                self.config.nodes = {}
            else:
                print(f"\n[WARNING] Cluster '{self.cluster_name}' not found in config")
                print(f"  Known clusters: {', '.join(self.config.clusters.keys()) or '(none)'}")
                print("  Run with a node name first to discover the cluster")

        # hosts file / CLI
        if not file_hosts:
            file_hosts = self.get_hosts_from_file()
            if file_hosts:
                # Hosts specified on command line - clear old nodes, only check these
                print("\n[INFO] Host mode: analyzing only specified hosts")
                self.config.nodes = {}

        # seed-host cluster auto-discovery
        if file_hosts and not self.cluster_name:
            logger.debug("Hosts specified, attempting cluster auto-discovery")

            # Try to discover cluster nodes from the first specified host
            for seed_host in file_hosts:
                # Quick SSH check
                reachable, ssh_user = self.check_ssh_access(seed_host)
                if reachable:
                    # Discover cluster members (returns cluster_name, nodes)
                    _discovered_name, cluster_nodes = self.discover_cluster_nodes(
                        seed_host, ssh_user
                    )
                    # Only use discovered nodes if we found more than what was specified
                    # or if we successfully discovered the cluster
                    if cluster_nodes and len(cluster_nodes) >= len(file_hosts):
                        file_hosts = cluster_nodes
                    elif not cluster_nodes or len(cluster_nodes) < len(file_hosts):
                        # Cluster discovery failed or incomplete, keep original hosts
                        logger.debug("Cluster discovery incomplete, keeping specified hosts")
                    break
                logger.debug("%s not reachable, trying next...", seed_host)

        # ansible inventory
        if not self.skip_ansible and not file_hosts:
            self.discover_ansible_inventory()
            ansible_hosts = self.get_ansible_hosts()

            # Filter by group if specified (shared filter, C11)
            if self.ansible_group:
                filtered_hosts = filter_hosts_by_group(ansible_hosts, self.ansible_group)
                logger.debug(
                    "Filtered to group '%s': %d hosts", self.ansible_group, len(filtered_hosts)
                )
                ansible_hosts = filtered_hosts

            for hostname, info in ansible_hosts.items():
                all_hosts[hostname] = {"ansible_info": info, "sosreport_path": None}

        # merge file/cluster hosts into the candidate map
        for hostname in file_hosts:
            if hostname not in all_hosts:
                all_hosts[hostname] = {"ansible_info": None, "sosreport_path": None}

        # known sosreport paths
        sosreports = self.discover_sosreports()
        for hostname, path in sosreports.items():
            if hostname in all_hosts:
                all_hosts[hostname]["sosreport_path"] = path
            else:
                all_hosts[hostname] = {"ansible_info": None, "sosreport_path": path}
        return all_hosts, file_hosts

    def _check_access_parallel(self, all_hosts: dict) -> None:
        """Probe every candidate host (SSH/Ansible/SOSreport) in a
        thread pool and store the NodeAccess results. Verbatim from
        discover_all."""
        print(f"\n=== Checking access to {len(all_hosts)} hosts (multithreaded) ===")

        with ThreadPoolExecutor(max_workers=self.MAX_WORKERS) as pool:
            futures = {}
            for hostname, info in all_hosts.items():
                future = pool.submit(
                    self.check_node_access,
                    hostname,
                    info.get("ansible_info"),
                    info.get("sosreport_path"),
                )
                futures[future] = hostname

            for future in as_completed(futures):
                hostname = futures[future]
                try:
                    node = future.result()
                    self.config.nodes[hostname] = asdict(node)
                    status = []
                    if node.ssh_reachable:
                        status.append(f"SSH({node.ssh_user})")
                    if node.ansible_reachable:
                        status.append("Ansible")
                    if node.sosreport_path:
                        status.append("SOSreport")
                    machine_id_short = f" [{node.machine_id[:8]}]" if node.machine_id else ""
                    print(
                        f"  {hostname}: {', '.join(status) if status else 'NO ACCESS'}{machine_id_short} "
                        f"-> {node.preferred_method or 'none'}"
                    )
                except Exception as e:
                    print(f"  {hostname}: Error - {e}")

    def _backfill_local_sosreports(self) -> None:
        """Second pass: scan the config directory tree for sosreports
        and attach them to nodes that have none yet (including cluster
        members discovered from those sosreports). Verbatim from
        discover_all."""
        # Scan for SOSreports in subdirectories and update nodes without sosreport_path
        local_sosreports = self.scan_sosreports_recursive(str(self.config_dir))
        if local_sosreports:
            updated_count = 0
            for hostname, node_info in self.config.nodes.items():
                if not node_info.get("sosreport_path") and hostname in local_sosreports:
                    node_info["sosreport_path"] = local_sosreports[hostname]
                    # Set preferred_method to sosreport if no other access method
                    if not node_info.get("preferred_method"):
                        node_info["preferred_method"] = "sosreport"
                    updated_count += 1
            if updated_count > 0:
                print(f"\n  [INFO] Found {updated_count} matching sosreports in subdirectories")

            # Discover cluster nodes from SOSreports and find their sosreports
            discovered_nodes = self._discover_cluster_from_sosreports(local_sosreports)
            if discovered_nodes:
                for hostname, sos_path in discovered_nodes.items():
                    if hostname not in self.config.nodes:
                        node_info = {
                            "hostname": hostname,
                            "sosreport_path": sos_path,
                            "preferred_method": "sosreport",
                            "last_checked": datetime.now().isoformat(),
                        }
                        self.config.nodes[hostname] = node_info
                        print(f"  [CLUSTER] Discovered {hostname} from SOSreport cluster info")

    def _filter_to_selected_cluster(self, file_hosts: list) -> None:
        """When the probes found multiple clusters, prompt for one (or
        all) and filter nodes/clusters accordingly. Verbatim from
        discover_all."""
        # Check if multiple clusters were discovered - prompt for selection
        if len(self.config.clusters) > 1:
            # Build clusters dict in format expected by prompt_cluster_selection
            clusters_for_selection = {}
            for cname, cinfo in self.config.clusters.items():
                if cname == "(unknown)":
                    continue
                cluster_nodes_list = cinfo.get("nodes", [])
                # Map nodes to their info
                nodes_dict = {}
                for node in cluster_nodes_list:
                    if node in self.config.nodes:
                        nodes_dict[node] = self.config.nodes[node].get("sosreport_path", "")
                    else:
                        nodes_dict[node] = ""
                if nodes_dict:
                    clusters_for_selection[cname] = {"nodes": nodes_dict}

            if len(clusters_for_selection) > 1:
                print("\n" + "=" * 63)
                print(" Multiple clusters discovered from hosts")
                print("=" * 63)
                # Default to the cluster containing CLI-specified nodes
                default_cluster = None
                if file_hosts:
                    for cname, cinfo in clusters_for_selection.items():
                        if set(file_hosts) & set(cinfo["nodes"].keys()):
                            default_cluster = cname
                            break
                selected_cluster = self.prompt_cluster_selection(
                    clusters_for_selection, default_cluster=default_cluster
                )

                if selected_cluster is None:
                    print("\n[INFO] Cluster selection cancelled.")
                    sys.exit(0)
                elif selected_cluster != "__all__":
                    # Filter to only selected cluster's nodes
                    selected_nodes = self.config.clusters[selected_cluster].get("nodes", [])
                    filtered_nodes = {
                        n: self.config.nodes[n] for n in selected_nodes if n in self.config.nodes
                    }

                    print(f"\n[INFO] Analyzing cluster '{selected_cluster}' only")
                    print(f"       Nodes: {', '.join(sorted(filtered_nodes.keys()))}")

                    # Remove nodes not in selected cluster
                    self.config.nodes = filtered_nodes
                    # Keep only selected cluster
                    self.config.clusters = {
                        selected_cluster: self.config.clusters[selected_cluster]
                    }

    def discover_all(self) -> AccessConfig:
        """
        Main discovery routine - discovers all access methods using multithreading.

        M2 (five-pillar review): decomposed into per-phase methods, each
        unit-testable in isolation - the monolith had complexity 108
        with six modes in one frame. The sosreport mode may complete
        discovery on its own and returns the finished config; the other
        modes share candidate collection, the access probes, the local
        sosreport backfill and the cluster selection.
        """
        print("=" * 63)
        print("SAP Pacemaker Cluster - Access Discovery")
        print("=" * 63)

        # Handle local mode - running on the cluster node itself
        if self.local_mode:
            return self._discover_local_mode()

        if self.sosreport_dir:
            config = self._discover_sosreport_mode()
            if config is not None:
                return config

        all_hosts, file_hosts = self._collect_host_candidates()

        if not all_hosts:
            print("\nNo hosts discovered. Please provide:")
            print("  - Ansible inventory (ansible.cfg or $ANSIBLE_INVENTORY)")
            print("  - Hosts file (--hosts-file)")
            print("  - SOSreport directory (--sosreport-dir)")
            return self.config

        self._check_access_parallel(all_hosts)
        self._backfill_local_sosreports()
        self._filter_to_selected_cluster(file_hosts)

        self.config.discovery_complete = True
        self.save_config()

        # Print summary
        self._print_summary()

        return self.config

    def _discover_local_mode(self) -> AccessConfig:
        """
        Discovery routine for local mode - running on the cluster node itself.
        The local node uses direct command execution, other nodes use SSH.
        """
        print("\n[INFO] Local mode: running on cluster node")

        # Clear old nodes for fresh discovery
        self.config.nodes = {}

        # Discover cluster nodes locally
        _cluster_name, cluster_nodes = self.discover_cluster_nodes_local()

        if not cluster_nodes:
            print("[ERROR] Could not discover any cluster nodes")
            return self.config

        # Get local hostname
        local_hostname = self.local_hostname or self.get_local_hostname()

        print(f"\n=== Checking access to {len(cluster_nodes)} cluster node(s) ===")

        # Process each node
        for node_name in cluster_nodes:
            if node_name == local_hostname:
                # Local node - use local execution
                node = NodeAccess(hostname=node_name)
                node.last_checked = datetime.now().isoformat()
                node.preferred_method = "local"
                self.config.nodes[node_name] = asdict(node)
                print(f"  {node_name}: LOCAL (this node)")
            else:
                # Remote node - check SSH access
                node = self.check_node_access(node_name, None, None)
                self.config.nodes[node_name] = asdict(node)
                status = []
                if node.ssh_reachable:
                    status.append(f"SSH({node.ssh_user})")
                machine_id_short = f" [{node.machine_id[:8]}]" if node.machine_id else ""
                print(
                    f"  {node_name}: {', '.join(status) if status else 'NO ACCESS'}{machine_id_short} "
                    f"-> {node.preferred_method or 'none'}"
                )

        self.config.discovery_complete = True
        self.save_config()

        # Print summary
        self._print_summary()

        return self.config

    def _print_summary(self):
        """Print discovery summary."""
        print("\n" + "=" * 63)
        print("Discovery Summary")
        print("=" * 63)

        total = len(self.config.nodes)
        local_count = sum(
            1 for n in self.config.nodes.values() if n.get("preferred_method") == "local"
        )
        ssh_count = sum(1 for n in self.config.nodes.values() if n.get("ssh_reachable"))
        ansible_count = sum(1 for n in self.config.nodes.values() if n.get("ansible_reachable"))
        sos_count = sum(1 for n in self.config.nodes.values() if n.get("sosreport_path"))
        no_access = sum(1 for n in self.config.nodes.values() if not n.get("preferred_method"))

        print(f"Total nodes:      {total}")
        if local_count > 0:
            print(f"Local (this node):{local_count}")
        print(f"SSH accessible:   {ssh_count}")
        print(f"Ansible access:   {ansible_count}")
        print(f"SOSreport avail:  {sos_count}")
        print(f"No access:        {no_access}")
        print(f"\nConfig saved to: {self.config_path}")

        if self.config.ansible_inventory_path:
            print(f"Ansible inventory: {self.config.ansible_inventory_path}")
            print(f"  (source: {self.config.ansible_inventory_source})")


def main():
    parser = argparse.ArgumentParser(
        description="Discover access methods to SAP Pacemaker cluster nodes"
    )
    parser.add_argument(
        "--config-dir",
        "-c",
        default="results",
        help="Directory to store configuration (default: ./results)",
    )
    parser.add_argument("--hosts-file", "-H", help="File containing list of hosts (one per line)")
    parser.add_argument(
        "--sosreport-dir",
        "-s",
        help="Directory containing SOSreport archives/directories",
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Force rediscovery (ignore existing config)",
    )
    parser.add_argument(
        "--workers",
        "-w",
        type=int,
        default=10,
        help="Number of parallel workers (default: 10)",
    )
    parser.add_argument(
        "--show-config",
        "-S",
        action="store_true",
        help="Display current configuration and exit",
    )
    parser.add_argument(
        "--delete-config",
        "-D",
        action="store_true",
        help="Delete configuration file to restart investigation",
    )

    args = parser.parse_args()

    config_path = Path(args.config_dir) / AccessDiscovery.CONFIG_FILE

    # Handle show-config action
    if args.show_config:
        show_config(config_path)
        sys.exit(0)

    # Handle delete-config action
    if args.delete_config:
        delete_config(config_path)
        sys.exit(0)

    discovery = AccessDiscovery(
        config_dir=args.config_dir,
        sosreport_dir=args.sosreport_dir,
        hosts_file=args.hosts_file,
        force_rediscover=args.force,
    )
    discovery.MAX_WORKERS = args.workers

    try:
        discovery.discover_all()
        # Show the saved config at the end
        print("\n" + "-" * 63)
        print("Saved Configuration:")
        print("-" * 63)
        show_config(config_path)
    except KeyboardInterrupt:
        print("\nDiscovery interrupted. Saving partial results...")
        discovery.save_config()
        sys.exit(1)


if __name__ == "__main__":
    main()
