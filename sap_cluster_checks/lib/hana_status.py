"""
SAP Pacemaker Cluster Health Check - HANA Database Status

Mixin class providing HANA database status gathering and
System Replication topology analysis for ClusterHealthCheck.
"""

import logging
import re

logger = logging.getLogger(__name__)


# S-8 (re-review 2026-12-17): one sidadm pattern - three inline copies
# had to stay in sync by hand
SIDADM_RE = re.compile(r"^[a-z0-9]+adm$")


class HanaStatusMixin:
    """Mixin providing HANA status methods for ClusterHealthCheck."""

    def _gather_hana_db_status(self, install_results: list, hana_nodes: dict):
        """
        Gather comprehensive HANA database status and replication info.

        Determines:
        - Whether the HANA database is running on each node
        - Whether HANA is managed by the cluster (resource running) or not
        - Replication status via the appropriate source:
          * DB running + resource running: already gathered by CHK_HANA_SR_STATUS
          * DB running + resource stopped/disabled: hdbnsutil -sr_state (direct)
          * DB NOT running: SAPHanaSR-stateConfiguration (last known config from CIB)

        Results are stored in self._hana_db_status for report generation.
        """
        from ..rules.engine import (
            CheckStatus,
        )  # lazy import to avoid circular dependency

        cluster_running = True
        if self.access_config and hasattr(self.access_config, "clusters"):
            for cinfo in self.access_config.clusters.values():
                if cinfo.get("cluster_running") is False:
                    cluster_running = False
                    break

        hana_resource_active = self._hana_resource_state in (
            "running",
            "partially_running",
        )

        # Determine HANA managed state:
        # Managed = cluster is running AND resource is started/running
        hana_managed = cluster_running and hana_resource_active

        # Find nodes where HANA is installed and their running status
        hana_running_nodes = []
        hana_stopped_nodes = []
        sidadm = None

        for result in install_results:
            if result.status != CheckStatus.PASSED or not result.details:
                continue
            parsed = result.details.get("parsed", {})
            node_sidadm = parsed.get("sidadm")
            if node_sidadm:
                sidadm = node_sidadm  # Keep last valid sidadm for offline queries

            if parsed.get("hana_running") == "yes" and node_sidadm:
                hana_running_nodes.append(
                    {
                        "node": result.node,
                        "sidadm": node_sidadm,
                        "sid": parsed.get("sid"),
                    }
                )
            elif parsed.get("hana_installed") == "HANA_INSTALLED":
                hana_stopped_nodes.append(
                    {
                        "node": result.node,
                        "sidadm": node_sidadm,
                        "sid": parsed.get("sid"),
                    }
                )

        db_running = len(hana_running_nodes) > 0
        running_nodes = [n["node"] for n in hana_running_nodes]
        stopped_nodes = [n["node"] for n in hana_stopped_nodes]

        # Store status for report generation
        self._hana_db_status = {
            "db_running": db_running,
            "hana_managed": hana_managed,
            "running_nodes": running_nodes,
            "stopped_nodes": stopped_nodes,
            "hana_resource_state": self._hana_resource_state,
            "sr_source": None,
            "sr_info": None,
        }

        if db_running:
            print(f"  [INFO] HANA database running on: {', '.join(running_nodes)}")
        else:
            print("  [INFO] HANA database NOT running on any node")

        # Always gather SR topology when DB is running (for the report table)
        if db_running:
            self._query_sr_topology(hana_running_nodes, hana_nodes)

        if hana_managed:
            print(f"  [INFO] HANA is managed by the cluster (resource {self._hana_resource_state})")
            # F-10 (re-review 2026-12-17): sr_source used to be set here
            # unconditionally - the report then named 'hdbnsutil
            # -sr_state' as the source of data that was never retrieved
            # (query failed or DB down). _query_sr_topology sets it only
            # on a successful answer.
            return

        state_detail = {
            "disabled": "resource disabled via target-role=Stopped",
            "stopped": "resource stopped",
            "unmanaged": "resource set to is-managed=false",
            "maintenance": "resource in maintenance mode (maintenance meta attribute set)",
            "absent": "no HANA resource configured",
        }.get(self._hana_resource_state, f"resource {self._hana_resource_state}")
        print(f"  [INFO] HANA is NOT managed by the cluster ({state_detail})")

        # --- Gather replication info for non-managed scenarios ---

        if db_running:
            # Topology already gathered above; add maintenance check result
            self._add_maintenance_sr_result(hana_running_nodes[0]["node"])
        else:
            # DB not running: try offline config queries and global.ini
            self._query_sr_state_configuration(hana_nodes, sidadm)
            self._query_sr_topology_offline(hana_nodes, sidadm)

    def _query_sr_topology(self, hana_running_nodes: list, hana_nodes: dict):
        """Query hdbnsutil -sr_state from running nodes and parse SR topology."""
        for node_info in hana_running_nodes:
            sidadm = node_info["sidadm"]
            node_name = node_info["node"]

            if not SIDADM_RE.match(sidadm):
                self._debug_print(f"Invalid sidadm user: {sidadm}")
                continue

            node_access = hana_nodes.get(node_name, {})
            method = node_access.get("preferred_method", "ssh")
            user = node_access.get("ssh_user")

            sr_cmd = f"su - {sidadm} -c 'hdbnsutil -sr_state' 2>/dev/null"
            self._debug_print(f"Running: {sr_cmd} on {node_name}")

            success, output = self.rules_engine._execute_command_raw(  # pylint: disable=protected-access
                sr_cmd, node_name, method, user
            )

            if success and output and output.strip():
                self._hana_db_status["sr_source"] = "hdbnsutil -sr_state"
                self._hana_db_status["sr_info"] = output.strip()
                topology = parse_sr_topology(output)
                if topology:
                    self._hana_db_status["sr_topology"] = topology
                    print(f"  [OK] SR topology retrieved from {node_name}")
                    return  # Got what we need from one node
                self._debug_print(f"Could not parse SR topology from {node_name}")
            else:
                self._debug_print(f"hdbnsutil query failed on {node_name}")

    def _add_maintenance_sr_result(self, node_name: str):
        """Add a CHK_HANA_SR_STATUS check result for maintenance (not-managed) scenarios."""
        from ..rules.engine import CheckResult, CheckStatus, Severity  # lazy import

        sr_info = self._hana_db_status.get("sr_info") or ""
        self._hana_db_status["sr_source"] = "hdbnsutil -sr_state (direct query)"

        self.check_results.append(
            CheckResult(
                check_id="CHK_HANA_SR_STATUS",
                description="HANA System Replication status (direct query - resource not managed)",
                status=CheckStatus.PASSED,
                severity=Severity.WARNING,
                message=(
                    f"Replication info gathered directly from HANA (NOT via Pacemaker). "
                    f"HANA resource is {self._hana_resource_state}."
                ),
                details={
                    "maintenance_mode": True,
                    "hana_resource_state": self._hana_resource_state,
                    "sr_state_output": sr_info[:1000],
                    "source": "hdbnsutil -sr_state",
                    "note": "HANA is NOT managed by Pacemaker in this state",
                },
                node=node_name,
            )
        )
        # Remove the SKIPPED result we added earlier for CHK_HANA_SR_STATUS
        self.check_results = [
            r
            for r in self.check_results
            if not (
                r.check_id == "CHK_HANA_SR_STATUS"
                and r.status == CheckStatus.SKIPPED
                and "HANA resource is" in (r.message or "")
            )
        ]
        print(f"  [OK] Replication status retrieved from {node_name} (via hdbnsutil)")

    def _query_sr_topology_offline(self, hana_nodes: dict, sidadm: str = None):
        """Parse global.ini from each node to build SR topology when DB is stopped."""
        if not sidadm or not SIDADM_RE.match(sidadm):
            return
        sid = sidadm[:-3].upper()

        sites = []
        for node_name, node_access in hana_nodes.items():
            method = node_access.get("preferred_method", "ssh")
            user = node_access.get("ssh_user")

            ini_cmd = (
                f"su - {sidadm} -c "
                f'\'grep -E "^(mode|site_id|site_name)" '
                f"/usr/sap/{sid}/SYS/global/hdb/custom/config/global.ini' "
                f"2>/dev/null"
            )
            self._debug_print(f"Reading global.ini from {node_name}")

            success, output = self.rules_engine._execute_command_raw(  # pylint: disable=protected-access
                ini_cmd, node_name, method, user
            )

            if success and output:
                site_name = None
                role = None
                for line in output.strip().split("\n"):
                    line = line.strip()
                    if line.startswith("site_name"):
                        site_name = line.split("=", 1)[1].strip()
                    elif line.startswith("mode") and "=" in line:
                        role = line.split("=", 1)[1].strip()
                if site_name:
                    # C38: same role vocabulary as the live parser.
                    # global.ini mode=primary on the takeover site;
                    # sync/async/syncmem on secondaries.
                    if role == "primary":
                        norm_role, replication_mode = "primary", None
                    elif role:
                        norm_role, replication_mode = "secondary", role
                    else:
                        norm_role, replication_mode = "unknown", None
                    # Check if site already in list
                    existing = next((s for s in sites if s["name"] == site_name), None)
                    if existing:
                        if node_name not in existing["hosts"]:
                            existing["hosts"].append(node_name)
                        # First-seen wins for role; keep the strongest
                        # signal (a determined role beats unknown)
                        if existing["role"] == "unknown" and norm_role != "unknown":
                            existing["role"] = norm_role
                            existing["replication_mode"] = replication_mode
                    else:
                        sites.append(
                            {
                                "name": site_name,
                                "role": norm_role,
                                "replication_mode": replication_mode,
                                "op_mode": "",
                                "tier": None,
                                "hosts": [node_name],
                            }
                        )

        if sites:
            # Sort: primary first
            sites.sort(key=lambda s: 0 if s["role"] == "primary" else 1)
            primary = next((s["name"] for s in sites if s["role"] == "primary"), None)
            secondary = next((s["name"] for s in sites if s["role"] != "primary"), None)
            mapping = f"{primary} -> {secondary}" if primary and secondary else None

            self._hana_db_status["sr_topology"] = {
                "mapping": mapping,
                "sites": sites,
            }
            print(f"  [OK] SR topology from global.ini ({len(sites)} site(s))")

    def _query_sr_state_configuration(self, hana_nodes: dict, sidadm: str = None):
        """
        Query last known SR configuration when HANA database is NOT running.

        Tries in order:
        1. hdbnsutil -sr_stateConfiguration (works even when DB is down, requires sidadm)
        2. SAPHanaSR-stateConfiguration (ANGI/sap-hana-ha packages only, not on legacy Scale-Up)
        3. SAPHanaSR-showAttr (ANGI/sap-hana-ha packages only, not on legacy Scale-Up)
        4. crm_mon -A1 (works on all setups including legacy resource-agents-sap-hana)
        """
        # Try on any accessible node
        for node_name, node_access in hana_nodes.items():
            method = node_access.get("preferred_method", "ssh")
            if not method:
                continue
            user = node_access.get("ssh_user")

            # The SR-configuration probe chain (ordered fallbacks).
            # M1.12 (five-pillar review): four hand-synced query blocks
            # became one table - (command, sr_source label, [OK]
            # message); the first probe that answers wins. The hdbnsutil
            # probe needs a valid sidadm; the others run as-is.
            probes = []
            if sidadm and SIDADM_RE.match(sidadm):
                probes.append(
                    (
                        f"su - {sidadm} -c 'hdbnsutil -sr_stateConfiguration' 2>/dev/null",
                        "hdbnsutil -sr_stateConfiguration",
                        "SR configuration retrieved via hdbnsutil",
                    )
                )
            probes.extend(
                [
                    (
                        "SAPHanaSR-stateConfiguration 2>/dev/null",
                        "SAPHanaSR-stateConfiguration (CIB attributes)",
                        "SR configuration retrieved from CIB",
                    ),
                    (
                        "SAPHanaSR-showAttr 2>/dev/null",
                        "SAPHanaSR-showAttr (CIB attributes)",
                        "SR attributes retrieved from CIB",
                    ),
                    (
                        "crm_mon -A1 2>/dev/null | grep -iE 'hana|srmode|sync|site|sra|srah|lss|srr'",
                        "crm_mon -A1 (CIB node attributes)",
                        "SR attributes retrieved from CIB node attributes",
                    ),
                ]
            )
            for sr_cmd, source_label, ok_message in probes:
                self._debug_print(f"Trying: {sr_cmd} on {node_name}")

                success, output = self.rules_engine._execute_command_raw(  # pylint: disable=protected-access
                    sr_cmd, node_name, method, user
                )

                if success and output and output.strip() and "not found" not in output.lower():
                    self._hana_db_status["sr_source"] = source_label
                    self._hana_db_status["sr_info"] = output.strip()
                    print(f"  [OK] {ok_message} via {node_name}")
                    return

        self._debug_print("Could not retrieve SR configuration from any node")


def replication_status_from_results(results) -> dict:
    """Pure: the HANA System Replication status for the report YAML.

    The analysis YAML is the single source of the PDF (and of the
    replication view in --show-config), so the status has to be IN the
    YAML. It is taken from the checks that actually verified it:
    CHK_HANA_SR_DETAIL reports the primary's overall replication status
    (ACTIVE, ERROR, ...) and each secondary's mode. Returns
    {"overall_status", "status_node", "secondary_modes"}; a value that
    no check could determine is None - the renderers show it as 'not
    determinable' (sosreports may lack the HANA data), never as a guess.
    """
    overall = None
    status_node = None
    secondary_modes = {}
    replication_mode = None
    for r in results or []:
        if getattr(r, "check_id", None) != "CHK_HANA_SR_DETAIL":
            continue
        parsed = ((getattr(r, "details", None) or {}).get("parsed")) or {}
        if parsed.get("replication_mode") and replication_mode is None:
            replication_mode = str(parsed["replication_mode"]).lower()
        if parsed.get("sr_overall_status") and overall is None:
            overall = str(parsed["sr_overall_status"]).upper()
            status_node = getattr(r, "node", None)
        if parsed.get("sr_secondary_mode"):
            secondary_modes[getattr(r, "node", "?")] = str(parsed["sr_secondary_mode"]).upper()
    return {
        "overall_status": overall,
        "status_node": status_node,
        "secondary_modes": secondary_modes or None,
        "replication_mode": replication_mode,
    }


_SR_HOOK_XML_RE = re.compile(
    r'name="hana_[A-Za-z0-9]{3}_site_srHook_([A-Za-z0-9_.-]+)"\s+value="([A-Za-z]+)"'
)
_SR_HOOK_TEXT_RE = re.compile(
    r"\bhana_[A-Za-z0-9]{3}_site_srHook_([A-Za-z0-9_.-]+)\s*[:=]\s*\"?([A-Za-z]+)"
)


def parse_cib_sr_hooks(text: str) -> dict:
    """Pure: {site: state} from the srHook attributes in CIB-shaped text.

    The SAPHanaSR / sap-hana-ha HA/DR provider hook writes the
    replication state per site into the CIB (hana_<sid>_site_srHook_<site>
    = PRIM / SOK / SFAIL). Accepts the XML nvpair form (cib.xml) and the
    'name : value' / 'name=value' forms of crm_mon and pcs property
    output. First value per site wins (several files repeat it).
    """
    hooks = {}
    for regex in (_SR_HOOK_XML_RE, _SR_HOOK_TEXT_RE):
        for site, state in regex.findall(text or ""):
            hooks.setdefault(site, state.upper())
    return hooks


_CIB_NODE_RE = re.compile(r'<node\b[^>]*\buname="([^"]+)"[^>]*>(.*?)</node>', re.DOTALL)
_CIB_NODE_ATTR_RE = r'name="hana_[A-Za-z0-9]{{3}}_{attr}"\s+value="([^"]*)"'


def cib_sr_topology(text: str, hooks: dict):
    """Pure: SR topology from CIB node attributes + srHook states, or None.

    Fallback for runs where the database did not answer (sosreport
    analysis): the cib.xml nodes section carries each node's site
    (hana_<sid>_site) and, where set, its replication mode
    (hana_<sid>_srmode); the site role comes from the srHook state
    (PRIM = primary, SOK/SFAIL = secondary). Same shape as
    parse_sr_topology so one renderer serves both. This is the
    cluster's view and can lag the database - the caller labels it.
    """
    sites = {}
    for uname, body in _CIB_NODE_RE.findall(text or ""):
        site = re.search(_CIB_NODE_ATTR_RE.format(attr="site"), body)
        if not site or not site.group(1):
            continue
        srmode = re.search(_CIB_NODE_ATTR_RE.format(attr="srmode"), body)
        entry = sites.setdefault(
            site.group(1), {"name": site.group(1), "hosts": [], "srmode": None}
        )
        if uname not in entry["hosts"]:
            entry["hosts"].append(uname)
        if srmode and srmode.group(1) and not entry["srmode"]:
            entry["srmode"] = srmode.group(1)
    if not sites:
        return None
    rows = []
    for name, entry in sites.items():
        state = (hooks or {}).get(name)
        if state == "PRIM":
            role, mode = "primary", None
        elif state in ("SOK", "SFAIL"):
            role, mode = "secondary", entry["srmode"]
        else:
            role, mode = "unknown", entry["srmode"]
        rows.append(
            {
                "name": name,
                "role": role,
                "replication_mode": mode,
                "op_mode": "",
                "tier": None,
                "hosts": entry["hosts"],
            }
        )
    rows.sort(key=lambda s: 0 if s["role"] == "primary" else 1)
    primary = next((s["name"] for s in rows if s["role"] == "primary"), None)
    secondary = next((s["name"] for s in rows if s["role"] == "secondary"), None)
    return {
        "mapping": f"{primary} -> {secondary}" if primary and secondary else None,
        "sites": rows,
    }


def cib_sr_hook_summary(hooks: dict):
    """Pure: one status word from the per-site srHook states, or None.

    SFAIL on any secondary site wins (replication broken), all
    secondaries SOK reads SOK; a primary-only view (PRIM, no secondary
    state) or no data is not a replication status -> None.
    """
    secondary = [v for v in (hooks or {}).values() if v != "PRIM"]
    if not secondary:
        return None
    if "SFAIL" in secondary:
        return "SFAIL"
    if all(v == "SOK" for v in secondary):
        return "SOK"
    return "/".join(sorted(set(secondary)))


def parse_sr_topology(output: str) -> dict:
    """Pure: parse hdbnsutil -sr_state output into structured topology data.

    Supports multi-target replication (e.g., DC1 -> DC2, DC1 -> DC3).

    Returns dict with:
        mapping: str       - e.g. "DC1 -> DC2, DC1 -> DC3"
        sites: list[dict]  - [{name, role, op_mode, tier, hosts}, ...]
    or None when no sites could be parsed.
    """
    topology = {"mapping": None, "sites": []}

    # Extract all site mapping directions (multi-target has multiple lines)
    # "Mapping: DC1 -> DC2"
    mappings = re.findall(r"^Mapping:\s*(.+?)\s*$", output, re.MULTILINE)
    if mappings:
        topology["mapping"] = ", ".join(m.strip() for m in mappings)

    # Extract host-to-site mappings: "hostname -> [SiteName] hostname"
    host_site_map = {}  # {site_name: [hostname, ...]}
    for hm in re.finditer(r"(\S+)\s+->\s+\[(\S+)\]\s+(\S+)", output):
        site_name = hm.group(2)
        host = hm.group(3)
        if site_name not in host_site_map:
            host_site_map[site_name] = []
        if host not in host_site_map[site_name]:
            host_site_map[site_name].append(host)

    # Extract replication/operation modes per site
    site_repl_mode = {}
    site_op_mode = {}
    for rm in re.finditer(r"Replication mode of (\S+):\s*(\S+)", output):
        site_repl_mode[rm.group(1)] = rm.group(2)
    for om in re.finditer(r"Operation mode of (\S+):\s*(\S+)", output):
        site_op_mode[om.group(1)] = om.group(2)

    # Extract tiers: "Tier of DC1: 1"
    site_tiers = {}
    for tm in re.finditer(r"Tier of (\S+):\s*(\d+)", output):
        site_tiers[tm.group(1)] = int(tm.group(2))

    # Build sites list, ordered by tier (primary first)
    for site_name in sorted(host_site_map, key=lambda s: site_tiers.get(s, 99)):
        # C38 (review round 2): 'role' is the uniform ROLE vocabulary
        # (primary/secondary/unknown) - the raw replication mode from
        # 'Replication mode of <site>' moves to replication_mode.
        # Consumers sort by role == 'primary' and derive secondaries by
        # role != 'primary'; storing 'sync'/'syncmem' in role never
        # labelled a real secondary.
        raw_mode = site_repl_mode.get(site_name)
        if raw_mode == "primary":
            role, replication_mode = "primary", None
        elif raw_mode:
            role, replication_mode = "secondary", raw_mode
        else:
            role, replication_mode = "unknown", None
        op_mode = site_op_mode.get(site_name, "")
        tier = site_tiers.get(site_name)
        hosts = host_site_map[site_name]

        topology["sites"].append(
            {
                "name": site_name,
                "role": role,
                "replication_mode": replication_mode,
                "op_mode": op_mode,
                "tier": tier,
                "hosts": hosts,
            }
        )

    return topology if topology["sites"] else None
