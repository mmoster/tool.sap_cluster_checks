"""
SAP Pacemaker Cluster Health Check - SSH/Ansible Discovery

Mixin class providing SSH, Ansible, and live cluster discovery
methods for AccessDiscovery.
"""

import logging
import os
import re
import socket
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any

import yaml

from .cluster_id import cluster_id_for
from .models import NodeAccess
from .. import executor

logger = logging.getLogger(__name__)


# Node names from 'pcs status nodes': only the words after a status
# label. Splitting every line into words let 'Standby with resource(s)
# running:' contribute the phantom node 'with' (valid hostname shape)
# whenever crm_node -l failed and this fallback ran.
# B1: messages starting like this mean "could not determine" (probe or
# transport failure) - callers must not report the cluster as stopped
def _filter_plausible_hostnames(lines, source: str) -> list:
    """S4 (review round 2): discovery output is remote-controlled - only
    plausible hostnames enter the cluster node list or the saved config.
    THE shared filter (M1.12, five-pillar review): three hand-synced
    copies existed and the rejected-warning had already diverged in
    wording."""
    from ..executor import valid_hostname

    nodes = [n.strip() for n in lines if n.strip() and valid_hostname(n.strip())]
    rejected = [n.strip() for n in lines if n.strip() and not valid_hostname(n.strip())]
    if rejected:
        logger.warning("%s contained implausible node names - excluded: %r", source, rejected)
    return nodes


UNDETERMINABLE_SERVICES_PREFIX = "Could not check service status"

# systemctl is-active states (pacemaker/corosync probes). Output that
# does not carry two of these lines is NOT a service-state answer -
# transport errors, sudo denials and shell noise must not become a
# 'Cluster is NOT running' verdict (F-1, re-review 2026-12-17).
SYSTEMCTL_IS_ACTIVE_STATES = frozenset(
    {"active", "inactive", "failed", "activating", "deactivating", "unknown"}
)


def parse_systemctl_is_active(output: str):
    """Parse 'systemctl is-active <unit> <unit>' output into service states.

    Returns (first_active, second_active) or None when the output is not
    two systemctl state lines. The F6 fix (audit 2026-12-16) achieved this
    with '|| true', which made sudo denials ('sudo: a password is
    required' goes to stderr, stdout stays empty) exit 0 with empty
    output - both services looked 'inactive' and a RUNNING cluster got
    'Cluster is NOT running' plus start advice (C2-6). Without '|| true'
    the stopped cluster exits non-zero again, so the parse validates the
    output instead of trusting the exit code: valid state lines are a
    verdict (even on failure), everything else is undeterminable.
    """
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    if lines[0] not in SYSTEMCTL_IS_ACTIVE_STATES or lines[1] not in SYSTEMCTL_IS_ACTIVE_STATES:
        return None
    return lines[0] == "active", lines[1] == "active"


PCS_STATUS_NODES_FILTER = (
    "sed -nE 's/^[[:space:]]*(Online|Standby|Standby with resource\\(s\\) running|"
    "Maintenance|Offline):[[:space:]]*//p' | tr ' ' '\\n' | grep -v '^$'"
)


def extract_site_names(sites_output: str, sid: str = "") -> List[str]:
    """Extract clean site names from SAPHanaSR-showAttr output.

    The Global line's prim/sec columns are the stable source across
    SAPHanSR versions ("global <cib-update> <dcid> DC1 DC2 S4D ScaleOut"
    -> awk prints "DC1 DC2"). The former Host-table column-position parse
    broke when newer SAPHanSR versions added a score column: $4 became the
    numeric score, which the isdigit filter then discarded - scale-out
    clusters ended up with no sites at all.

    Values are whitespace-split (the Global line is one line), duplicates
    removed preserving order, and non-site tokens (booleans, flags, the
    topology marker, the SID, numeric scores) filtered out.
    """
    sites = []
    for s in sites_output.split():
        if s and s not in [
            "",
            "-",
            "true",
            "false",
            "PREFER",
            "SITE",
            "TAKEOVER",
            "ScaleUp",
            "ScaleOut",
            sid,
        ]:
            if "value=" in s:
                s = s.split("value=")[-1].strip()
            # Nice-to-have (external audit 2026-12-16): key=value attribute
            # tokens and numeric scores are not site names; the old LENGTH
            # cap (<= 20) also dropped legitimate long site names
            if s and "=" not in s and not s.isdigit():
                sites.append(s)
    return list(dict.fromkeys(sites))


class SSHDiscoveryMixin:
    """Mixin providing SSH/Ansible discovery methods for AccessDiscovery."""

    def discover_ansible_inventory(self) -> Optional[str]:
        """
        Discover Ansible inventory location.
        Priority:
        1. $ANSIBLE_INVENTORY environment variable
        2. ansible.cfg inventory = setting
        3. Default /etc/ansible/hosts
        """
        print("\n=== Discovering Ansible Inventory ===")

        # Check environment variable
        env_inventory = os.environ.get("ANSIBLE_INVENTORY")
        if env_inventory and os.path.exists(env_inventory):
            print(f"Found via $ANSIBLE_INVENTORY: {env_inventory}")
            self.config.ansible_inventory_source = "environment"
            self.config.ansible_inventory_path = env_inventory
            return env_inventory

        # Check ansible.cfg files
        for cfg_path in self.ANSIBLE_CFG_LOCATIONS:
            cfg_path = os.path.expanduser(cfg_path)
            if os.path.exists(cfg_path):
                logger.debug("Checking %s", cfg_path)
                try:
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        content = f.read()
                    # Look for inventory = <path> in [defaults] section
                    match = re.search(r"^\s*inventory\s*=\s*(.+?)\s*$", content, re.MULTILINE)
                    if match:
                        inv_path = os.path.expanduser(match.group(1).strip())
                        if os.path.exists(inv_path):
                            print(f"Found via {cfg_path}: {inv_path}")
                            self.config.ansible_inventory_source = cfg_path
                            self.config.ansible_inventory_path = inv_path
                            return inv_path
                except Exception as e:
                    logger.warning("Error reading %s: %s", cfg_path, e)

        # Check default location
        if os.path.exists(self.DEFAULT_ANSIBLE_INVENTORY):
            print(f"Using default: {self.DEFAULT_ANSIBLE_INVENTORY}")
            self.config.ansible_inventory_source = "default"
            self.config.ansible_inventory_path = self.DEFAULT_ANSIBLE_INVENTORY
            return self.DEFAULT_ANSIBLE_INVENTORY

        print("No Ansible inventory found")
        return None

    def get_ansible_hosts(self) -> Dict[str, Dict[str, Any]]:
        """Get hosts from Ansible inventory using ansible-inventory command."""
        print("\n=== Retrieving Ansible Hosts ===")
        hosts = {}

        # M3 (five-pillar review): through the executor - argv list,
        # validated inventory path, E2 stderr on failure, and recorded
        # for the SAP_HC_RECORD corpus (this bypassed everything)
        try:
            success, output = executor.run_ansible_inventory(
                self.config.ansible_inventory_path, timeout=30
            )
            if success:
                inventory = yaml.safe_load(output)
                hosts = self._parse_ansible_inventory(inventory)
                print(f"Found {len(hosts)} hosts in Ansible inventory")
            else:
                logger.warning("ansible-inventory failed: %s", output.strip())
        except FileNotFoundError:
            logger.info("ansible-inventory command not found")
        except ValueError as e:
            # rejected inventory path from the config
            logger.warning("ansible-inventory not run: %s", e)
        except Exception as e:  # noqa: BLE001 - E1-Rest: visible above
            logger.warning("Error getting Ansible hosts: %s", e)

        return hosts

    def _parse_ansible_inventory(
        self, inventory: dict, hosts: dict = None, group_chain: tuple = ()
    ) -> Dict[str, Dict[str, Any]]:
        """Recursively parse Ansible inventory structure.

        Records each host's group chain (nested children groups plus the
        implicit 'all') in info['groups'] - the '--group' filter compares
        against it (review round 2, C11: the filter used to read a
        'groups' key this parser never produced and silently dropped
        every host).
        """
        if hosts is None:
            hosts = {}

        if not isinstance(inventory, dict):
            return hosts

        # Parse 'all' group structure
        if "all" in inventory:
            return self._parse_ansible_inventory(inventory["all"], hosts, ("all",))

        # Parse hosts at current level
        if "hosts" in inventory and isinstance(inventory["hosts"], dict):
            base_chain = group_chain if group_chain else ("all",)
            for hostname, hostvars in inventory["hosts"].items():
                info = hosts.setdefault(hostname, {})
                info["ansible_host"] = (
                    hostvars.get("ansible_host", hostname) if hostvars else hostname
                )
                info["ansible_user"] = hostvars.get("ansible_user") if hostvars else None
                groups = info.setdefault("groups", [])
                for g in base_chain:
                    if g not in groups:
                        groups.append(g)

        # Recursively parse children groups
        if "children" in inventory and isinstance(inventory["children"], dict):
            for group_name, group_data in inventory["children"].items():
                self._parse_ansible_inventory(group_data, hosts, (*group_chain, group_name))

        return hosts

    def get_hosts_from_file(self) -> List[str]:
        """Read hosts from a simple hosts file (one host per line)."""
        hosts = []
        if self.hosts_file and os.path.exists(self.hosts_file):
            print(f"\n=== Reading hosts from {self.hosts_file} ===")
            with open(self.hosts_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        candidate = line.split()[0]  # Take first column
                        # S4/M5: a hosts-file entry must pass the same
                        # plausibility filter as every other hostname
                        # source before it becomes a config key
                        from ..executor import valid_hostname

                        if valid_hostname(candidate):
                            hosts.append(candidate)
                        else:
                            logger.warning("hosts file: implausible hostname %r skipped", candidate)
            print(f"Found {len(hosts)} hosts")
            self.config.hosts_file = self.hosts_file
        return hosts

    def discover_cluster_name(self, host: str, user: str = None) -> Optional[str]:
        """Discover cluster name from a node."""
        ssh_user = user or "root"

        # Commands to try for getting cluster name
        name_commands = [
            "crm_attribute -G -n cluster-name -q 2>/dev/null",
            "pcs property show cluster-name 2>/dev/null | grep cluster-name | awk '{print $2}'",
            "corosync-cmapctl totem.cluster_name 2>/dev/null | cut -d= -f2 | tr -d ' '",
            "grep -oP 'cluster_name:\\s*\\K\\S+' /etc/corosync/corosync.conf 2>/dev/null",
        ]

        for cmd in name_commands:
            try:
                # executor.run_ssh adds the remote 'sudo ' prefix for
                # non-root users (cluster commands need root)
                success, output = executor.run_ssh(
                    host,
                    cmd,
                    user=ssh_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )

                if success and output.strip():
                    cluster_name = output.strip()
                    if cluster_name and cluster_name != "(null)":
                        return cluster_name
            except Exception as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("cluster name command failed: %s", e)
                continue

        return None

    def discover_hana_info(self, host: str, user: str = None, cluster_nodes: list = None) -> dict:
        """
        Discover SAP HANA cluster configuration parameters.

        Returns Ansible-compatible parameters for sap_hana_ha_pacemaker role:
        - Core: sid, instance_number
        - Nodes: node1_fqdn, node1_ip, node2_fqdn, node2_ip
        - VIP: virtual_ip, secondary_vip
        - Cluster: cluster_name, secondary_read
        - Resources: resource_name, topology_resource, vip_resource
        - STONITH: stonith_device, stonith_type
        - Replication: replication_mode, operation_mode, sites
        """
        ssh_user = user or "root"
        hana_info = {}

        # Transport-level probe failures (executor exceptions). A
        # command that runs and exits non-zero (e.g. command-not-found
        # on a legacy node) is NOT a probe failure - only a transport
        # error is. Distinguishing the two matters: an unreachable node
        # used to be indistinguishable from a reachable node without
        # the attribute (E1, review round 2).
        probe_transport_failures = []

        def run_ssh_cmd(cmd: str, target_host: str = None) -> str:
            """Helper to run SSH command and return output."""
            target = target_host or host
            try:
                # executor.run_ssh adds the remote 'sudo ' prefix for
                # non-root users (cluster commands need root)
                success, output = executor.run_ssh(
                    target,
                    cmd,
                    user=ssh_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )
                if success:
                    return output.strip()
                if output and output.strip():
                    # The executor never raises: transport-level
                    # failures (timeout, DNS, auth) return the reason
                    # in the output; a remote command that simply
                    # failed returns empty stdout (its stderr is not
                    # captured). Only the former is a probe failure.
                    probe_transport_failures.append((target, cmd))
                    logger.debug("HANA discovery: SSH transport failed on %s: %s", target, output)
            except Exception as e:  # noqa: BLE001 - the boundary is logged
                probe_transport_failures.append((target, cmd))
                logger.debug("HANA discovery: SSH probe raised on %s: %s", target, e)
            return ""

        # === Core SAP HANA Parameters + Virtual IP Configuration ===
        # Discover resources by agent type (not by name pattern) using pcs resource config.
        # This handles all naming conventions: default (SAPHana_SID_NN),
        # SAP Ansible role (rsc_SAPHana_*, rsc_SAPHanaCon_*), and custom names.
        # TODO: SLES environments use 'crm' instead of 'pcs'. The crm equivalent
        # would be 'crm configure show' which uses a different output format.
        # Updates required to support SLES/crmsh resource detection by agent type.
        pcs_config_output = run_ssh_cmd("pcs resource config 2>/dev/null")

        self._parse_pcs_resource_config(pcs_config_output, hana_info)

        # === Cluster Node Information ===
        nodes = cluster_nodes or []
        if len(nodes) >= 2:
            # Get FQDN for node1
            node1_fqdn = run_ssh_cmd("hostname -f 2>/dev/null || hostname", nodes[0])
            if node1_fqdn:
                hana_info["node1_fqdn"] = node1_fqdn
            hana_info["node1_hostname"] = nodes[0]

            # Get IP for node1
            node1_ip = run_ssh_cmd("hostname -i 2>/dev/null | awk '{print $1}'", nodes[0])
            if node1_ip:
                hana_info["node1_ip"] = node1_ip

            # Get FQDN for node2
            node2_fqdn = run_ssh_cmd("hostname -f 2>/dev/null || hostname", nodes[1])
            if node2_fqdn:
                hana_info["node2_fqdn"] = node2_fqdn
            hana_info["node2_hostname"] = nodes[1]

            # Get IP for node2
            node2_ip = run_ssh_cmd("hostname -i 2>/dev/null | awk '{print $1}'", nodes[1])
            if node2_ip:
                hana_info["node2_ip"] = node2_ip

        # Check if secondary read is enabled (look for second VIP or AUTOMATED_REGISTER)
        auto_reg = run_ssh_cmd(
            "pcs resource config 2>/dev/null | grep -i 'AUTOMATED_REGISTER' | grep -oE 'true|false' | head -1"
        )
        if auto_reg:
            hana_info["automated_register"] = auto_reg.lower() == "true"

        # Check for secondary read (multiple VIPs or specific config)
        hana_info["secondary_read"] = "secondary_vip" in hana_info

        self._probe_stonith(run_ssh_cmd, hana_info)

        # === Cluster Properties ===
        # Get resource-stickiness
        stickiness = run_ssh_cmd(
            "pcs property show 2>/dev/null | grep -i 'resource-stickiness' | grep -oE '[0-9]+' | head -1"
        )
        if stickiness:
            hana_info["resource_stickiness"] = int(stickiness)

        # Get migration-threshold
        migration = run_ssh_cmd(
            "pcs resource config 2>/dev/null | grep -i 'migration-threshold' | grep -oE '[0-9]+' | head -1"
        )
        if migration:
            hana_info["migration_threshold"] = int(migration)

        self._probe_sr_attributes(run_ssh_cmd, hana_info)

        self._collect_node_hardware(run_ssh_cmd, hana_info, cluster_nodes, host)

        if probe_transport_failures:
            # E1 (review round 2): make the unreachable-node case
            # distinguishable from 'reachable node without attributes'
            logger.warning(
                "HANA discovery: %d SSH probe(s) failed on transport level "
                "(first: %s on %s) - the collected parameters may be "
                "missing because the node was unreachable, not unconfigured",
                len(probe_transport_failures),
                probe_transport_failures[0][1],
                probe_transport_failures[0][0],
            )

        return hana_info

    def _parse_pcs_resource_config(self, pcs_config_output: str, hana_info: dict) -> None:
        """The pcs resource config state machine: classify resources by
        agent type (SAPHana(Controller), SAPHanaTopology, IPaddr2 VIPs),
        extract SID/InstanceNumber and the VIP addresses. Verbatim from
        discover_hana_info (M2, five-pillar review).

        NOTE: SLES/crmsh ('crm configure show') is not supported - the
        equivalent would need a different output parser."""
        if pcs_config_output:
            resource_re = re.compile(
                r"\s*Resource:\s*(\S+)\s*\(class=(\S+)\s+(?:provider=(\S+)\s+)?type=(\S+)\)"
            )
            current_res_name = None
            current_res_type = None
            vip_resources = []  # List of {"name": ..., "ip": ...} dicts
            # F-4 follow-up: clone-max lives in the Clone wrapper's meta
            # block (before or after the Resource line, depending on the
            # pcs generation). Tracked per clone block and attributed to
            # the HANA resource inside, so --show-config can apply THE
            # clone-max landscape rule instead of guessing from the agent.
            block_clone_max = None
            block_has_hana = False

            for line in pcs_config_output.split("\n"):
                stripped = line.strip()

                if re.match(r"^\s*(?:Clone|Master|Promotable|Group):", line):
                    block_clone_max = None
                    block_has_hana = False
                    current_res_type = None
                    continue
                clone_max_match = re.match(r"clone-max=(\d+)$", stripped)
                if clone_max_match:
                    block_clone_max = int(clone_max_match.group(1))
                    if block_has_hana:
                        hana_info["clone_max"] = block_clone_max
                    continue

                # Match resource definition lines
                res_match = resource_re.match(line)
                if res_match:
                    current_res_name = res_match.group(1)
                    current_res_type = res_match.group(4)
                    if (
                        "SAPHanaController" in current_res_type
                        or current_res_type in ("SAPHana",)
                        or current_res_type.endswith(":SAPHana")
                    ):
                        block_has_hana = True
                        if block_clone_max is not None:
                            hana_info["clone_max"] = block_clone_max

                    # SAPHana or SAPHanaController resource
                    if "SAPHanaController" in current_res_type or (
                        "SAPHana" in current_res_type
                        and "Controller" not in current_res_type
                        and "Topology" not in current_res_type
                        and "Filesystem" not in current_res_type
                    ):
                        hana_info["resource_name"] = current_res_name
                        if "SAPHanaController" in current_res_type:
                            hana_info["resource_type"] = "SAPHanaController"
                        else:
                            hana_info["resource_type"] = "SAPHana"

                    # SAPHanaTopology resource
                    elif "SAPHanaTopology" in current_res_type:
                        hana_info["topology_resource"] = current_res_name

                    # IPaddr2 or IPaddr resource (VIP candidate)
                    elif "IPaddr2" in current_res_type or "IPaddr" in current_res_type:
                        # IP will be extracted from attributes below
                        vip_resources.append({"name": current_res_name, "ip": None})

                    continue

                # Parse attributes for the current resource
                if current_res_type and "=" in stripped:
                    attr_match = re.match(r"(\S+)=(.+)", stripped)
                    if attr_match:
                        key = attr_match.group(1)
                        value = attr_match.group(2).strip()

                        # Extract SID and InstanceNumber from HANA resources
                        if "SAPHana" in (current_res_type or ""):
                            if key == "SID" and "sid" not in hana_info:
                                hana_info["sid"] = value
                            elif key == "InstanceNumber" and "instance_number" not in hana_info:
                                hana_info["instance_number"] = value

                        # Extract IP from VIP resources
                        if key == "ip" and vip_resources and vip_resources[-1]["ip"] is None:
                            vip_resources[-1]["ip"] = value

            # Assign VIP info from collected resources
            if vip_resources:
                first_vip = vip_resources[0]
                if first_vip["ip"]:
                    hana_info["virtual_ip"] = first_vip["ip"]
                hana_info["vip_resource"] = first_vip["name"]
                if len(vip_resources) > 1:
                    second_vip = vip_resources[1]
                    if second_vip["ip"]:
                        hana_info["secondary_vip"] = second_vip["ip"]
                    hana_info["secondary_vip_resource"] = second_vip["name"]

    def _probe_stonith(self, run_ssh_cmd, hana_info: dict) -> None:
        """STONITH device, type (both pcs output generations, C19) and
        parameters - with the secret-filter (S5: the strictest of the
        executor vocabulary and the legacy 'pass' substring). Verbatim
        from discover_hana_info."""
        # === STONITH/Fencing Configuration ===
        # Get STONITH device name and type
        stonith_name = run_ssh_cmd(
            "pcs stonith status 2>/dev/null | grep -oE '^[[:space:]]*\\*[[:space:]]+[A-Za-z0-9_-]+' | awk '{print $2}' | head -1"
        )
        if stonith_name:
            hana_info["stonith_device"] = stonith_name

        # Get STONITH device type (agent). Both output generations:
        # legacy pcs prints '(stonith:external/sbd)', modern pcs
        # 'Resource: x (class=stonith type=fence_xvm)' - the old grep
        # matched only the legacy token and came up empty on modern
        # clusters (C19, review round 2)
        stonith_type = run_ssh_cmd(
            f"pcs stonith config {stonith_name} 2>/dev/null | "
            f"grep -oE 'stonith:[a-z_]+|type=[a-zA-Z0-9_/.-]+' | head -1"
            if stonith_name
            else "echo ''"
        )
        if stonith_type:
            stonith_type_clean = stonith_type.replace("stonith:", "").replace("type=", "")
            hana_info["stonith_type"] = stonith_type_clean

        # Get fence device parameters (for VMware, Azure, etc.)
        if stonith_name:
            fence_params = run_ssh_cmd(
                f"pcs stonith config {stonith_name} 2>/dev/null | grep -E 'ipaddr|login|passwd|ssl|pcmk_host' | head -5"
            )
            if fence_params:
                params = {}
                for line in fence_params.split("\n"):
                    if "=" in line or ":" in line:
                        # Parse key=value or key: value
                        parts = re.split(r"[=:]", line.strip(), maxsplit=1)
                        if len(parts) == 2:
                            key = parts[0].strip()
                            val = parts[1].strip()
                            # Don't ingest secrets (S5): the UNION of
                            # the executor's secret-key vocabulary
                            # (community, token, api_key, ...) and the
                            # legacy 'pass'-substring filter - the
                            # vocabulary alone regressed on keys like
                            # 'my_passphrase'/'idpass' that the old
                            # filter kept out (security-review catch,
                            # 2026-12-11). Never the intersection: the
                            # strictest of both worlds.
                            from ..executor import is_secret_key

                            if not is_secret_key(key) and "pass" not in key.lower():
                                params[key] = val
                if params:
                    hana_info["stonith_params"] = params

    def _probe_sr_attributes(self, run_ssh_cmd, hana_info: dict) -> None:
        """System replication attributes: mode, operation mode, sites
        (Global-line columns), PREFER_SITE_TAKEOVER,
        DUPLICATE_PRIMARY_TIMEOUT. Verbatim from discover_hana_info."""
        # === SAP HANA System Replication ===
        # Get replication mode from SAPHanaSR
        repl_mode = run_ssh_cmd(
            "SAPHanaSR-showAttr 2>/dev/null | grep -oE 'sync|syncmem|async' | head -1"
        )
        if repl_mode:
            hana_info["replication_mode"] = repl_mode

        # Get operation mode
        op_mode = run_ssh_cmd(
            "SAPHanaSR-showAttr 2>/dev/null | grep -oE 'logreplay|delta_datashipping' | head -1"
        )
        if op_mode:
            hana_info["operation_mode"] = op_mode

        # Get site names from the SAPHanaSR Global line (prim/sec columns).
        # Column-position parsing of the Host table broke when newer
        # SAPHanSR versions added a score column; the Global line keeps
        # prim/sec at the same position across versions.
        sites_output = run_ssh_cmd(
            "SAPHanaSR-showAttr 2>/dev/null | awk '/^global/ {print $4, $5}'"
        )
        if not sites_output:
            # Try alternative: get from pcs resource config
            sid = hana_info.get("sid", "")
            if sid:
                sites_output = run_ssh_cmd(
                    "pcs resource config 2>/dev/null | grep -oE 'PREFER_SITE_TAKEOVER|site=[A-Za-z0-9]+' | grep -oE '[A-Z][A-Z0-9]+' | sort -u | head -2"
                )
        if sites_output:
            sites = extract_site_names(sites_output, sid=hana_info.get("sid", ""))
            if sites:
                hana_info["sites"] = sites
                if len(sites) >= 1:
                    hana_info["site1_name"] = sites[0]
                if len(sites) >= 2:
                    hana_info["site2_name"] = sites[1]

        # Get PREFER_SITE_TAKEOVER
        prefer_takeover = run_ssh_cmd(
            "pcs resource config 2>/dev/null | grep -i 'PREFER_SITE_TAKEOVER' | grep -oE 'true|false' | head -1"
        )
        if prefer_takeover:
            hana_info["prefer_site_takeover"] = prefer_takeover.lower() == "true"

        # Get DUPLICATE_PRIMARY_TIMEOUT
        dup_timeout = run_ssh_cmd(
            "pcs resource config 2>/dev/null | grep -i 'DUPLICATE_PRIMARY_TIMEOUT' | grep -oE '[0-9]+' | head -1"
        )
        if dup_timeout:
            hana_info["duplicate_primary_timeout"] = int(dup_timeout)

    def _collect_node_hardware(
        self, run_ssh_cmd, hana_info: dict, cluster_nodes: list, host: str
    ) -> None:
        """Per-node hardware (CPU count, RAM, primary IP) via lscpu,
        /proc/meminfo and hostname -I (no root needed). Verbatim from
        discover_hana_info."""
        # Collect node hardware (CPU count, RAM, primary IP) per cluster
        # node. lscpu, /proc/meminfo, and hostname -I need no root
        # privileges (see the RHEL CPU and RAM inspection guide). Skipped
        # when the module is unavailable (should not happen).
        try:
            from ..lib.node_hardware import collect_via_ssh
        except ImportError:
            collect_via_ssh = None
        if collect_via_ssh is not None:
            hw_nodes = cluster_nodes if cluster_nodes else [host]
            node_hardware = {}
            for hw_node in hw_nodes:
                hardware = collect_via_ssh(lambda cmd, target=hw_node: run_ssh_cmd(cmd, target))
                if hardware:
                    node_hardware[hw_node] = hardware
            if node_hardware:
                hana_info["node_hardware"] = node_hardware

    def get_local_hostname(self) -> str:
        """Get the local hostname (short form)."""
        # M3: through the executor (argv list, stderr on failure,
        # recorded); fixed trusted argv, so no shell is involved anyway
        try:
            success, output = executor.run_local(["hostname", "-s"], timeout=5)
            if success and output.strip():
                return output.strip()
            logger.debug("local hostname probe failed: %s", output.strip())
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("local hostname fallback probe failed: %s", e)
        # Fallback to socket
        return socket.gethostname().split(".")[0]

    def check_cluster_services_running(self, host: str = None, user: str = None) -> tuple:
        """
        Check if cluster services (pacemaker/corosync) are running.
        Returns tuple: (pacemaker_running, corosync_running, service_status_message)
        """
        if host:
            # Remote check via SSH
            ssh_user = user or "root"
            # executor.run_ssh adds the remote 'sudo ' prefix for non-root
            # users (cluster commands need root)
            # F6 (external audit 2026-12-16): systemctl is-active exits
            # non-zero when NO unit is active, so the fully-stopped
            # cluster looked like a transport failure and landed in the
            # B1 'could not check' branch. F-1 (re-review 2026-12-17):
            # the '|| true' answer to that made sudo denials exit 0 with
            # empty output - a RUNNING cluster read as 'NOT running'.
            # The command keeps its natural exit code now and
            # parse_systemctl_is_active decides verdict vs undeterminable
            # from the output itself: transport failures still exit
            # 255/timeout, sudo denials yield empty stdout.
            cmd = "systemctl is-active pacemaker corosync 2>/dev/null"
            try:
                success, output = executor.run_ssh(
                    host,
                    cmd,
                    user=ssh_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )
                # B1: only parseable systemctl output is a verdict; a
                # transport failure's error text, a sudo denial's empty
                # stdout and other noise must not count units as
                # 'inactive' (a healthy cluster would get start advice).
                parsed = parse_systemctl_is_active(output)
                if parsed is None:
                    logger.debug("service status probe on %s returned no states: %s", host, output)
                    return (
                        False,
                        False,
                        f"Could not check service status on {host}: {output.strip()}",
                    )
                pacemaker_active, corosync_active = parsed
            except Exception as e:  # noqa: BLE001 - undeterminable, reason kept
                logger.debug("service status probe failed on %s: %s", host, e)
                return (False, False, f"Could not check service status on {host}: {e}")
        else:
            # Local check (hardcoded trusted pipeline) - same F-1
            # semantics as the SSH branch above
            try:
                success, output = executor.run_local_shell(
                    "systemctl is-active pacemaker corosync 2>/dev/null",
                    timeout=5,
                )
                parsed = parse_systemctl_is_active(output)
                if parsed is None:
                    logger.debug("local service status probe returned no states: %s", output)
                    return (
                        False,
                        False,
                        f"Could not check service status locally: {output.strip()}",
                    )
                pacemaker_active, corosync_active = parsed
            except Exception as e:  # noqa: BLE001 - undeterminable, reason kept
                logger.debug("local service status probe failed: %s", e)
                return (False, False, f"Could not check service status locally: {e}")

        if pacemaker_active and corosync_active:
            return (True, True, "Cluster services running")
        if not pacemaker_active and not corosync_active:
            return (
                False,
                False,
                "Cluster is NOT running (pacemaker and corosync are stopped)",
            )
        if not pacemaker_active:
            return (False, corosync_active, "Pacemaker is NOT running")
        return (pacemaker_active, False, "Corosync is NOT running")

    def get_nodes_from_corosync_conf(self, host: str = None, user: str = None) -> List[str]:
        """
        Get cluster nodes from /etc/corosync/corosync.conf (static config).
        This works even when cluster services are not running.
        """
        nodes = []
        if host:
            # Remote read via SSH
            ssh_user = user or "root"
            # executor.run_ssh adds the remote 'sudo ' prefix for non-root
            # users (cluster commands need root)
            cmd = "cat /etc/corosync/corosync.conf 2>/dev/null"
            try:
                success, content = executor.run_ssh(
                    host,
                    cmd,
                    user=ssh_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )
                if not success:
                    return nodes
            except Exception as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("remote corosync.conf read failed: %s", e)
                return nodes
        else:
            # Local read
            try:
                corosync_conf = Path("/etc/corosync/corosync.conf")
                if corosync_conf.exists():
                    content = corosync_conf.read_text(encoding="utf-8")
                else:
                    return nodes
            except Exception as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("local corosync.conf read failed: %s", e)
                return nodes

        # Parse corosync.conf for node names
        # Look for ring0_addr or name in nodelist section
        name_matches = re.findall(r"^\s*name:\s*(\S+)", content, re.MULTILINE)
        if name_matches:
            nodes = name_matches
        else:
            ring_matches = re.findall(r"ring0_addr:\s*(\S+)", content)
            if ring_matches:
                nodes = ring_matches

        # S4 (review round 2): the content is remote-controlled - only
        # plausible hostnames enter the saved config
        return _filter_plausible_hostnames(nodes, "corosync.conf")

    def discover_cluster_nodes_local(self) -> tuple:
        """
        Discover cluster members by running commands locally.
        Returns tuple: (cluster_name, list of cluster node hostnames)
        """
        cluster_nodes = []
        cluster_name = None
        cluster_running = True

        print("\n=== Discovering Cluster (local mode) ===")

        # Get local hostname
        self.local_hostname = self.get_local_hostname()
        print(f"  Local hostname: {self.local_hostname}")

        # Check if cluster services are running
        pacemaker_up, corosync_up, status_msg = self.check_cluster_services_running()
        if status_msg.startswith(UNDETERMINABLE_SERVICES_PREFIX):
            # B1: probe/transport failure - no verdict about the cluster
            cluster_running = False
            print(f"\n  \u26a0\ufe0f  WARNING: {status_msg}")
            print("     Falling back to static configuration (no verdict about the cluster state)")
            print("     Check SSH access to the node, then rerun.\n")
        elif not pacemaker_up or not corosync_up:
            cluster_running = False
            print(f"\n  \u26a0\ufe0f  WARNING: {status_msg}")
            print("     Cluster commands will fail - falling back to static configuration")
            print("     To start the cluster: pcs cluster start --all\n")

        # Get cluster name locally
        name_commands = [
            "crm_attribute -G -n cluster-name -q 2>/dev/null",
            "pcs property show cluster-name 2>/dev/null | grep cluster-name | awk '{print $2}'",
            "corosync-cmapctl totem.cluster_name 2>/dev/null | cut -d= -f2 | tr -d ' '",
            "grep -oP 'cluster_name:\\s*\\K\\S+' /etc/corosync/corosync.conf 2>/dev/null",
        ]

        for cmd in name_commands:
            try:
                # Hardcoded trusted discovery pipelines
                success, output = executor.run_local_shell(cmd, timeout=self.SSH_TIMEOUT)
                if success and output.strip():
                    name = output.strip()
                    if name and name != "(null)":
                        cluster_name = name
                        print(f"  Cluster name: {cluster_name}")
                        break
            except Exception as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("local cluster name command failed: %s", e)
                continue

        # Discover cluster nodes locally
        discovery_commands = [
            # Pacemaker commands (work on RHEL)
            "crm_node -l | awk '{print $2}'",
            f"pcs status nodes | {PCS_STATUS_NODES_FILTER}",
            "corosync-cmapctl -b nodelist.node | grep 'ring0_addr' | cut -d= -f2 | tr -d ' '",
        ]

        for cmd in discovery_commands:
            try:
                # Hardcoded trusted discovery pipelines
                success, output = executor.run_local_shell(cmd, timeout=self.SSH_TIMEOUT)
                if success and output.strip():
                    # S4 (review round 2): the output is
                    # remote-controlled - only plausible hostnames
                    # enter the cluster node list (the shared filter)
                    nodes = _filter_plausible_hostnames(
                        output.strip().split("\n"), "Node discovery output"
                    )
                    if nodes:
                        cluster_nodes = nodes
                        logger.debug("Found cluster nodes via: %s...", cmd[:40])
                        print(
                            f"  Found {len(cluster_nodes)} cluster node(s): {', '.join(cluster_nodes)}"
                        )
                        break
            except Exception as e:
                logger.debug("Command failed: %s", e)
                continue

        if not cluster_nodes:
            # Try static fallback from corosync.conf
            static_nodes = self.get_nodes_from_corosync_conf()
            if static_nodes:
                cluster_nodes = static_nodes
                if not cluster_running:
                    print(
                        f"  Found {len(cluster_nodes)} node(s) from corosync.conf: {', '.join(cluster_nodes)}"
                    )
                else:
                    print(
                        f"  Found {len(cluster_nodes)} cluster node(s) (static): {', '.join(cluster_nodes)}"
                    )
            else:
                if not cluster_running:
                    print(
                        "  Could not discover cluster nodes (cluster not running, no corosync.conf)"
                    )
                else:
                    print("  Could not discover cluster nodes locally")
                print(f"  Using {self.local_hostname} as only node")
                cluster_nodes = [self.local_hostname]

        # Extract cluster configuration
        cluster_config = {}
        if not cluster_running:
            # Stopped cluster: extract from local cib.xml (same logic as SOSreport)
            print("  Extracting configuration from cib.xml (cluster stopped)...")
            cluster_config = self.extract_cluster_config_from_cib(None)
            if cluster_config:
                sid = cluster_config.get("sid", "")
                vip = cluster_config.get("virtual_ip", "")
                if sid:
                    print(
                        f"  SAP HANA SID: {sid}, Instance: {cluster_config.get('instance_number', 'N/A')}"
                    )
                if vip:
                    print(f"  Virtual IP: {vip}")
                if cluster_config.get("stonith_device"):
                    print(f"  STONITH Device: {cluster_config.get('stonith_device')}")

        # Store cluster info (keyed by the unique cluster_id - the
        # multi-cluster work instruction 2026-12-17: the bare name is
        # only a display field)
        if cluster_name:
            cluster_data = {
                "cluster_name": cluster_name,
                "cluster_id": cluster_id_for(cluster_name, cluster_nodes),
                "nodes": cluster_nodes,
                "cluster_running": cluster_running,
                "discovered_from": self.local_hostname,
                "discovered_at": datetime.now().isoformat(),
            }
            # Add config from cib.xml if available
            if cluster_config:
                cluster_data.update(cluster_config)
            self.config.clusters[cluster_data["cluster_id"]] = cluster_data

        return cluster_name, cluster_nodes

    def discover_cluster_nodes(self, seed_host: str, user: str = None) -> tuple:
        """
        Discover cluster members by connecting to a seed node and querying the cluster.
        Tries multiple methods: crm_node, pcs status, corosync-cmapctl.
        Returns tuple: (cluster_name, list of cluster node hostnames)
        """
        ssh_user = user or "root"
        cluster_nodes = []
        cluster_name = None
        cluster_running = True

        print(f"\n=== Discovering Cluster from {seed_host} ===")

        # Check if cluster services are running on the seed host
        pacemaker_up, corosync_up, status_msg = self.check_cluster_services_running(
            seed_host, ssh_user
        )
        if status_msg.startswith(UNDETERMINABLE_SERVICES_PREFIX):
            # B1: probe/transport failure - no verdict about the cluster
            cluster_running = False
            print(f"\n  \u26a0\ufe0f  WARNING: {status_msg}")
            print("     Falling back to static configuration (no verdict about the cluster state)")
            print("     Check SSH access to the node, then rerun.\n")
        elif not pacemaker_up or not corosync_up:
            cluster_running = False
            print(f"\n  \u26a0\ufe0f  WARNING: {status_msg}")
            print("     Cluster commands will fail - falling back to static configuration")
            print("     To start the cluster: pcs cluster start --all\n")

        # First get cluster name
        cluster_name = self.discover_cluster_name(seed_host, ssh_user)
        if cluster_name:
            print(f"  Cluster name: {cluster_name}")
        else:
            logger.debug("Could not determine cluster name")

        # Commands to try for discovering cluster nodes (RHEL)
        discovery_commands = [
            # crm_node (Pacemaker command)
            "crm_node -l | awk '{print $2}'",
            # pcs status (RHEL primary method)
            f"pcs status nodes | {PCS_STATUS_NODES_FILTER}",
            # corosync-cmapctl
            "corosync-cmapctl -b nodelist.node | grep 'ring0_addr' | cut -d= -f2 | tr -d ' '",
        ]

        for cmd in discovery_commands:
            try:
                # executor.run_ssh adds the remote 'sudo ' prefix for
                # non-root users (cluster commands need root)
                success, output = executor.run_ssh(
                    seed_host,
                    cmd,
                    user=ssh_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )

                if success and output.strip():
                    # S4 (review round 2): the output is
                    # remote-controlled - only plausible hostnames
                    # enter the cluster node list (the shared filter)
                    nodes = _filter_plausible_hostnames(
                        output.strip().split("\n"), "Node discovery output"
                    )
                    if nodes:
                        cluster_nodes = nodes
                        logger.debug("Found cluster nodes via: %s...", cmd[:40])
                        print(
                            f"  Found {len(cluster_nodes)} cluster node(s): {', '.join(cluster_nodes)}"
                        )
                        break
            except Exception as e:
                logger.debug("Command failed: %s", e)
                continue

        if not cluster_nodes:
            # Try static fallback from corosync.conf on the remote host
            static_nodes = self.get_nodes_from_corosync_conf(seed_host, ssh_user)
            if static_nodes:
                cluster_nodes = static_nodes
                if not cluster_running:
                    print(
                        f"  Found {len(cluster_nodes)} node(s) from corosync.conf: {', '.join(cluster_nodes)}"
                    )
                else:
                    print(
                        f"  Found {len(cluster_nodes)} cluster node(s) (static): {', '.join(cluster_nodes)}"
                    )
            else:
                if not cluster_running:
                    print(
                        "  Could not discover cluster nodes (cluster not running, no corosync.conf)"
                    )
                else:
                    print(f"  Could not discover cluster nodes from {seed_host}")
                print(f"  Using {seed_host} as only node")
                cluster_nodes = [seed_host]

        # Discover SAP HANA info
        hana_info = {}
        if cluster_running:
            # Running cluster: use pcs commands via SSH
            hana_info = self.discover_hana_info(seed_host, ssh_user, cluster_nodes)
        else:
            # Stopped cluster: extract from cib.xml (same logic as SOSreport)
            # First try to copy cib.xml from remote and parse locally
            print("  Extracting configuration from cib.xml (cluster stopped)...")
            tmp_path = None
            try:
                import tempfile

                with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
                    tmp_path = tmp.name

                # Copy cib.xml from remote node
                success, _output = executor.run_scp(
                    seed_host,
                    "/var/lib/pacemaker/cib/cib.xml",
                    tmp_path,
                    user=ssh_user,
                    timeout=30,
                )
                if success:
                    # Parse the cib.xml
                    from ..lib.cib_parser import (
                        CIBParser,
                        sap_hana_info_from_resource_config,
                    )

                    parser = CIBParser.from_file(tmp_path)
                    if parser and parser.is_available():
                        cib_config = parser.get_resource_config()
                        if cib_config.get("success"):
                            # Shared consumer mapping (review round 2,
                            # C15): this path once consumed a flat
                            # 'sid'/'attributes' shape the producer never
                            # emits and silently extracted nothing.
                            hana_info.update(sap_hana_info_from_resource_config(cib_config))

                        # Get STONITH
                        stonith_config = parser.get_stonith()
                        if stonith_config.get("devices"):
                            hana_info["stonith_device"] = stonith_config["devices"][0]

                        # VIPs are NOT available from get_resource_config
                        # (no vips key in the producer form); the
                        # pcs-config based VIP extraction only exists in
                        # sosreport mode.
            except Exception as e:
                logger.warning("Could not extract cib.xml config: %s", e)
                # Fall back to discover_hana_info which may get partial info
                hana_info = self.discover_hana_info(seed_host, ssh_user, cluster_nodes)
            finally:
                # Always remove the scp'd cib.xml - it lives in /tmp and
                # carries the cluster's fence configuration
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError as e:  # noqa: BLE001 - E1-Rest: visible below
                        logger.debug("cib tmp file cleanup failed: %s", e)

        if hana_info:
            sid = hana_info.get("sid", "")
            inst = hana_info.get("instance_number", "")
            vip = hana_info.get("virtual_ip", "")
            if sid:
                print(f"  SAP HANA SID: {sid}, Instance: {inst}")
            if vip:
                print(f"  Virtual IP: {vip}")

        # Store cluster info (keyed by the unique cluster_id - the
        # multi-cluster work instruction 2026-12-17: the bare name is
        # only a display field)
        if cluster_name:
            cluster_data = {
                "cluster_name": cluster_name,
                "cluster_id": cluster_id_for(cluster_name, cluster_nodes),
                "nodes": cluster_nodes,
                "cluster_running": cluster_running,
                "discovered_from": seed_host,
                "discovered_at": datetime.now().isoformat(),
            }
            # Add HANA info if discovered
            if hana_info:
                cluster_data.update(hana_info)
            self.config.clusters[cluster_data["cluster_id"]] = cluster_data

        return cluster_name, cluster_nodes

    def _is_port_open(self, hostname: str, port: int = 22, timeout: float = 2) -> bool:
        """Fast TCP port check. Returns True if port is open, False otherwise."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                return sock.connect_ex((hostname, port)) == 0
        except (socket.gaierror, OSError):
            return False

    def check_ssh_access(self, hostname: str, user: str = None) -> tuple:
        """Check SSH access to a host. Returns (reachable, user)."""
        # Fast pre-check: verify SSH port is open before attempting login.
        # If port check fails, still try SSH - the host may be reachable via
        # ~/.ssh/config (ProxyJump, tunnel, HostName alias) which raw sockets
        # don't see.
        port_open = self._is_port_open(hostname)
        if not port_open:
            logger.debug(
                "%s: port 22 not directly open, trying SSH (may use ssh_config proxy)", hostname
            )

        users_to_try = [user] if user else ["root", os.environ.get("USER", "root")]

        for try_user in users_to_try:
            if try_user is None:
                continue
            try:
                success, output = executor.run_ssh(
                    hostname,
                    "echo ok",
                    user=try_user,
                    connect_timeout=self.SSH_TIMEOUT,
                    timeout=self.SSH_TIMEOUT + 2,
                )
                if success and "ok" in output:
                    return True, try_user
                # E2 spirit: the failure reason IS the diagnostic - the
                # old [:60] cut hid it exactly when --debug was used to
                # find out why access fails (user report, 2026-12-15)
                logger.debug("SSH %s@%s failed: %s", try_user, hostname, output.strip())
            except Exception as e:
                # E1/T7 (review round 2): the executor turns ordinary
                # connection failures into (False, reason) tuples - an
                # EXCEPTION here is never an ordinary 'host down' (it
                # was corpus drift in the replay harness, a tool bug in
                # the field) and was debug-invisible, which let a probe
                # bug masquerade as 'node unreachable'
                logger.warning("SSH probe to %s@%s raised unexpectedly: %s", try_user, hostname, e)

        return False, None

    def get_machine_id(self, hostname: str, user: str = None) -> Optional[str]:
        """Get the machine ID from a remote host via SSH."""
        ssh_user = user or "root"
        try:
            success, output = executor.run_ssh(
                hostname,
                "cat /etc/machine-id 2>/dev/null || hostid",
                user=ssh_user,
                connect_timeout=self.SSH_TIMEOUT,
                timeout=self.SSH_TIMEOUT + 2,
            )
            if success and output.strip():
                return output.strip()[:32]  # machine-id is 32 chars
        except Exception as e:
            logger.warning("machine-id probe on %s raised unexpectedly: %s", hostname, e)
        return None

    def get_machine_id_ansible(self, hostname: str) -> Optional[str]:
        """Get the machine ID from a remote host via Ansible."""
        # M3: through the executor - the host is config-controlled and
        # is validated now (a leading dash used to become an ansible
        # option); banner stripping, E2 stderr and recording included
        try:
            success, output = executor.run_ansible(
                hostname,
                "cat /etc/machine-id 2>/dev/null || hostid",
                timeout=30,
                inventory=self.config.ansible_inventory_path,
            )
            if success and output.strip():
                return output.strip()[:32]
        except ValueError as e:
            logger.debug("machine-id ansible probe rejected: %s", e)
        except Exception as e:  # noqa: BLE001 - E1-Rest: visible above
            logger.debug("Failed to get machine-id via Ansible from %s: %s", hostname, e)
        return None

    def get_machine_id_sosreport(self, sosreport_path: str) -> Optional[str]:
        """Get the machine ID from a SOSreport."""
        try:
            sos_path = Path(sosreport_path)
            machine_id_file = sos_path / "etc/machine-id"
            if machine_id_file.exists():
                return machine_id_file.read_text().strip()[:32]
        except Exception as e:
            logger.debug("Failed to get machine-id from SOSreport: %s", e)
        return None

    def check_ansible_access(self, hostname: str) -> bool:
        """Check Ansible access to a host using ansible ping."""
        # M3: through the executor - validated host and inventory,
        # E2 stderr, and the recording the corpus was missing
        try:
            success, output = executor.run_ansible(
                hostname,
                None,
                module="ping",
                timeout=15,
                inventory=self.config.ansible_inventory_path,
            )
            return bool(success and "SUCCESS" in output)
        except ValueError as e:
            # rejected host/inventory from the config: no ansible access
            logger.debug("ansible ping to %s rejected: %s", hostname, e)
            return False
        except Exception as e:  # noqa: BLE001 - E1-Rest: visible above
            logger.debug("ansible ping to %s failed: %s", hostname, e)
            return False

    def check_node_access(
        self, hostname: str, ansible_info: dict = None, sosreport_path: str = None
    ) -> NodeAccess:
        """Check all access methods for a single node (thread-safe)."""
        node = NodeAccess(hostname=hostname)
        node.last_checked = datetime.now().isoformat()

        # Check SSH access (preferred)
        ssh_user = ansible_info.get("ansible_user") if ansible_info else None
        ssh_host = ansible_info.get("ansible_host", hostname) if ansible_info else hostname
        node.ssh_reachable, node.ssh_user = self.check_ssh_access(ssh_host, ssh_user)

        # If SSH is reachable, get the machine ID for verification
        if node.ssh_reachable:
            node.machine_id = self.get_machine_id(ssh_host, node.ssh_user)

        # Check Ansible access
        if ansible_info:
            node.ansible_host = ansible_info.get("ansible_host")
            node.ansible_user = ansible_info.get("ansible_user")
            if not node.ssh_reachable:  # Only check Ansible if SSH failed
                node.ansible_reachable = self.check_ansible_access(hostname)
                # Get machine ID via Ansible if SSH failed
                if node.ansible_reachable:
                    node.machine_id = self.get_machine_id_ansible(hostname)

        # Record SOSreport path
        if sosreport_path:
            node.sosreport_path = sosreport_path
            # Try to get machine ID from SOSreport
            if not node.machine_id:
                node.machine_id = self.get_machine_id_sosreport(sosreport_path)

        # Determine preferred access method. Live SSH is preferred whenever
        # reachable (user rule): a -s run is a discovery starting point and
        # the fallback for unreachable nodes, not a lock to offline data.
        # --offline forces archive-only analysis for historical SOSreports
        # where live data would mix timeframes.
        if getattr(self, "force_offline", False) and sosreport_path:
            node.preferred_method = "sosreport"
        elif node.ssh_reachable:
            node.preferred_method = "ssh"
        elif node.ansible_reachable:
            node.preferred_method = "ansible"
        elif node.sosreport_path:
            node.preferred_method = "sosreport"

        return node
