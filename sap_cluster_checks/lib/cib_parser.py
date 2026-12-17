"""
CIB (Cluster Information Base) Parser

Unified library for parsing cluster configuration from cib.xml.
Works with both:
- Live clusters where cluster is stopped but cib.xml exists
- SOSreport analysis

Usage:
    from lib.cib_parser import CIBParser

    # From SOSreport
    parser = CIBParser.from_sosreport('/path/to/sosreport')

    # From live system cib.xml
    parser = CIBParser.from_file('/var/lib/pacemaker/cib/cib.xml')

    # Get resources, constraints, etc.
    resources = parser.get_resources()
    constraints = parser.get_constraints()
    config = parser.get_full_config()

Requires: pcs package installed locally (dnf install pcs)
"""

import re
import logging
import subprocess
import shutil
from pathlib import Path
from typing import Dict, Any, Optional, Tuple

logger = logging.getLogger(__name__)


def pcs_selector_covers(selector: str, marker: str, is_pattern: bool) -> bool:
    """Does a constraint's selector cover a resource matching `marker`?

    Shared by CIBParser.get_constraints and ConfigExtractor's constraint
    parsing so both apply identical selector semantics. Named constraints
    use substring matching; pattern constraints are regexes tested against
    the marker. Markers use the truncated ANGI forms (SAPHanaTop/
    SAPHanaCon/SAPHanaFil) which are prefixes of the full agent names, so
    both truncated (16-char Pacemaker resource name limit) and full names
    match.
    """
    if is_pattern:
        try:
            return bool(re.search(selector, marker))
        except re.error:
            # S-9: an invalid selector regex must not vanish - logged
            # with the offending pattern, fail-closed below
            logger.debug("pcs selector: invalid regex %r ignored", selector)
            return False
    return marker in selector


def sap_hana_info_from_resource_config(cib_config: Dict[str, Any]) -> Dict[str, Any]:
    """Map get_resource_config() output to the flat cluster-config fields.

    THE single consumer mapping for CIBParser.get_resource_config
    (review round 2, C15): sap_hana is keyed by resource name and each
    entry carries '_agent_type' plus raw key=value attributes (SID=,
    InstanceNumber=, clone-max=, ...). extract_cluster_config_from_cib
    (sosreport/local stopped cluster) and the remote scp path in
    ssh_discovery both go through here so the producer/consumer shapes
    cannot drift apart again - the remote path once consumed a flat
    'sid'/'attributes' form the producer never emitted and silently
    extracted nothing.
    """
    info: Dict[str, Any] = {}
    for res_name, res_attrs in (cib_config.get("sap_hana") or {}).items():
        if not isinstance(res_attrs, dict):
            continue
        agent_type = res_attrs.get("_agent_type") or ""
        if agent_type == "SAPHanaTopology":
            # F8 (external audit 2026-12-16): first topology wins the flat
            # field - the loop used to let the last one win
            info.setdefault("topology_resource", res_name)
        elif agent_type in ("SAPHana", "SAPHanaController"):
            # F8: every resource keeps its own values; the FIRST
            # controller wins the flat fields (the loop used to let the
            # last one win, silently replacing a multi-SID cluster's
            # primary)
            try:
                per_clone_max = int(res_attrs["clone-max"]) if res_attrs.get("clone-max") else None
            except ValueError:
                # S-9: untrusted CIB value - named, not swallowed
                logger.debug(
                    "cib: implausible clone-max %r on %s ignored",
                    res_attrs.get("clone-max"),
                    res_name,
                )
                per_clone_max = None
            info.setdefault("hana_resources", {})[res_name] = {
                "resource_type": agent_type,
                "sid": res_attrs.get("SID"),
                "instance_number": res_attrs.get("InstanceNumber"),
                "clone_max": per_clone_max,
                "automated_register": (
                    res_attrs["AUTOMATED_REGISTER"].lower() == "true"
                    if res_attrs.get("AUTOMATED_REGISTER")
                    else None
                ),
            }
            if "sid" in info:
                continue  # flat fields already owned by an earlier controller
            info["resource_name"] = res_name
            info["resource_type"] = agent_type
            info["sid"] = res_attrs.get("SID")
            info["instance_number"] = res_attrs.get("InstanceNumber")
            clone_max = res_attrs.get("clone-max")
            if clone_max:
                try:
                    info["clone_max"] = int(clone_max)
                except ValueError:
                    logger.debug("cib: implausible clone-max %r ignored", clone_max)
            if res_attrs.get("AUTOMATED_REGISTER"):
                info["automated_register"] = res_attrs["AUTOMATED_REGISTER"].lower() == "true"
            if res_attrs.get("PREFER_SITE_TAKEOVER"):
                info["prefer_site_takeover"] = res_attrs["PREFER_SITE_TAKEOVER"].lower() == "true"
            if res_attrs.get("DUPLICATE_PRIMARY_TIMEOUT"):
                try:
                    info["duplicate_primary_timeout"] = int(res_attrs["DUPLICATE_PRIMARY_TIMEOUT"])
                except ValueError:
                    logger.debug(
                        "cib: implausible DUPLICATE_PRIMARY_TIMEOUT %r ignored",
                        res_attrs["DUPLICATE_PRIMARY_TIMEOUT"],
                    )
    return info


class CIBParser:
    """Parser for Pacemaker CIB (cib.xml) files."""

    # Default cib.xml location on live systems
    DEFAULT_CIB_PATH = "/var/lib/pacemaker/cib/cib.xml"

    # SOSreport paths to search for cib.xml
    SOSREPORT_CIB_PATTERNS = [
        "sos_commands/pacemaker/crm_report/*/cib.xml",
        "var/lib/pacemaker/cib/cib.xml",
    ]

    def __init__(self, cib_path: str):
        """Initialize with path to cib.xml file.

        Args:
            cib_path: Full path to cib.xml file
        """
        self.cib_path = cib_path
        self._pcs_available = shutil.which("pcs") is not None
        self._cache: Dict[str, Any] = {}

    @classmethod
    def from_file(cls, cib_path: str) -> Optional["CIBParser"]:
        """Create parser from a specific cib.xml file path.

        Args:
            cib_path: Path to cib.xml file

        Returns:
            CIBParser instance or None if file doesn't exist
        """
        if Path(cib_path).exists():
            return cls(cib_path)
        return None

    @classmethod
    def from_sosreport(cls, sosreport_path: str) -> Optional["CIBParser"]:
        """Create parser from a SOSreport directory.

        Args:
            sosreport_path: Path to extracted SOSreport directory

        Returns:
            CIBParser instance or None if cib.xml not found
        """
        sos_path = Path(sosreport_path)

        for pattern in cls.SOSREPORT_CIB_PATTERNS:
            matches = list(sos_path.glob(pattern))
            if matches:
                return cls(str(matches[0]))

        return None

    @classmethod
    def from_live_system(cls) -> Optional["CIBParser"]:
        """Create parser from live system's cib.xml.

        Returns:
            CIBParser instance or None if cib.xml doesn't exist
        """
        return cls.from_file(cls.DEFAULT_CIB_PATH)

    def is_available(self) -> bool:
        """Check if parser can execute pcs commands."""
        return self._pcs_available and Path(self.cib_path).exists()

    def _run_pcs(self, subcommand: str, cache_key: str = None) -> Tuple[bool, str]:
        """Run a pcs command against the cib.xml file.

        Args:
            subcommand: pcs subcommand (e.g., 'resource', 'constraint')
            cache_key: Optional key for caching results

        Returns:
            Tuple of (success, output)
        """
        if cache_key and cache_key in self._cache:
            return True, self._cache[cache_key]

        if not self._pcs_available:
            return False, "pcs command not found. Install with: dnf install pcs"

        if not Path(self.cib_path).exists():
            return False, f"cib.xml not found: {self.cib_path}"

        # Argv list: the cib path derives from sosreport extraction names
        # (filesystem input) and must never pass through a shell
        argv = ["pcs", "-f", str(self.cib_path)] + subcommand.split()

        try:
            # capture_output captures stdout AND stderr; passing an
            # explicit stderr= alongside it raises ValueError in
            # subprocess.run, which made every real (unmocked) pcs call
            # fail with "stdout and stderr arguments may not be used with
            # capture_output" (found verifying the C1 fix against real TDC
            # sosreports, 2026-12-11 - mocked tests never execute this).
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            output = result.stdout.strip()

            # M3 (five-pillar review): pcs rejects malformed CIBs with
            # the reason on stderr - the consumers used to store an
            # empty/generic error instead ('Error parsing CIB')
            if result.returncode != 0 and not output:
                output = (result.stderr or "").strip() or "pcs failed (no stderr)"

            # C17 (review round 2): cache SUCCESSFUL outputs only. The
            # cache hit above returns True unconditionally, so caching a
            # failed call replayed its error output as a success on
            # every later call with the same key.
            if cache_key and result.returncode == 0:
                self._cache[cache_key] = output

            return result.returncode == 0, output

        except subprocess.TimeoutExpired:
            return False, "Command timed out"
        except Exception as e:
            return False, str(e)

    def get_resources(self) -> Dict[str, Any]:
        """Get cluster resources.

        Returns:
            Dict with:
            - success: bool
            - resources: list of resource names/types
            - raw_output: full pcs output
            - clones: list of clone resources
            - primitives: list of primitive resources
        """
        result = {
            "success": False,
            "resources": [],
            "clones": [],
            "primitives": [],
            "raw_output": "",
        }

        success, output = self._run_pcs("resource", "resources")
        if not success:
            result["error"] = output
            return result

        result["success"] = True
        result["raw_output"] = output

        for line in output.split("\n"):
            line = line.strip()
            if line.startswith("*"):
                resource = line.lstrip("* ").strip()
                result["resources"].append(resource)

                if "Clone Set:" in line or "(promotable)" in line:
                    result["clones"].append(resource)
                elif "(ocf:" in line or "(stonith:" in line:
                    result["primitives"].append(resource)

        return result

    def get_resource_config(self) -> Dict[str, Any]:
        """Get detailed resource configuration.

        Returns:
            Dict with:
            - success: bool
            - raw_output: full pcs resource config output
            - sap_hana: SAP HANA specific config if found
        """
        result = {"success": False, "raw_output": "", "sap_hana": {}}

        success, output = self._run_pcs("resource config", "resource_config")
        if not success:
            result["error"] = output
            return result

        result["success"] = True
        result["raw_output"] = output

        # Extract SAP HANA configuration
        import re

        lines = output.split("\n")
        current_resource = None
        current_agent_type = None

        for i, line in enumerate(lines):
            stripped = line.strip()

            # Definition lines (Clone:/Resource:/Group:) delimit resource
            # blocks. Only trigger on Clone:/Resource: definition lines, not
            # on Meta Attributes/Operations lines that reference the
            # resource name.
            if stripped.startswith(("Clone:", "Resource:", "Group:")):
                is_saphana_block = "SAPHana" in line and "Filesystem" not in stripped
                if not is_saphana_block:
                    # C18 (review round 2): a NON-SAPHana definition line
                    # (alien resource, fence clone, group) ends the
                    # previous SAPHana block. Without the reset, the
                    # foreign block's attribute lines - e.g. another
                    # clone's clone-max - leaked into the last SAPHana
                    # entry and corrupted its config.
                    current_resource = None
                    current_agent_type = None
                elif stripped.startswith("Clone:"):
                    # Clone definition - set current_resource, type comes later
                    current_resource = stripped.split(":")[1].strip().split()[0]
                    current_agent_type = None
                elif stripped.startswith("Resource:"):
                    # Resource definition - get agent type from type= parameter
                    type_match = re.search(r"type=(SAPHana\w*)", line)
                    if type_match and "Filesystem" not in type_match.group(1):
                        t = type_match.group(1)
                        if "Topology" in t:
                            current_agent_type = "SAPHanaTopology"
                        elif "Controller" in t:
                            current_agent_type = "SAPHanaController"
                        else:
                            current_agent_type = "SAPHana"
                        # Keep clone name if already set (attributes span both levels)
                        if current_resource is None:
                            current_resource = stripped.split(":")[1].strip().split()[0]
                        # Update agent type on existing entry
                        if current_resource in result["sap_hana"]:
                            result["sap_hana"][current_resource]["_agent_type"] = current_agent_type

            # Extract key attributes
            if current_resource and "=" in line:
                line = line.strip()
                if any(
                    attr in line
                    for attr in [
                        "SID=",
                        "InstanceNumber=",
                        "AUTOMATED_REGISTER=",
                        "PREFER_SITE_TAKEOVER=",
                        "DUPLICATE_PRIMARY_TIMEOUT=",
                        "clone-max=",
                        "promotable=",
                    ]
                ):
                    if current_resource not in result["sap_hana"]:
                        result["sap_hana"][current_resource] = {"_agent_type": current_agent_type}

                    # Parse key=value
                    if "=" in line:
                        parts = line.split("=", 1)
                        if len(parts) == 2:
                            key = parts[0].strip()
                            value = parts[1].strip()
                            result["sap_hana"][current_resource][key] = value

        return result

    def get_constraints(self) -> Dict[str, Any]:
        """Get cluster constraints.

        Returns:
            Dict with:
            - success: bool
            - raw_output: full pcs constraint output
            - location: location constraints
            - colocation: colocation constraints
            - order: order constraints
            - resource_discovery: resource-discovery settings with context
            - majority_maker: identified majority maker node (if any)
            - majority_maker_info: details about majority maker constraints
        """
        result = {
            "success": False,
            "raw_output": "",
            "location": [],
            "colocation": [],
            "order": [],
            "resource_discovery": [],
            "majority_maker": None,
            "majority_maker_info": {},
            # Plural forms (review round 2, C13): more than one node can
            # be excluded from HANA (2+ tie-breakers, stale avoids from
            # restructures). The legacy singulars keep the first entry.
            "majority_makers": [],
            "hana_excluded_nodes": [],
        }

        success, output = self._run_pcs("constraint", "constraints")
        if not success:
            result["error"] = output
            return result

        result["success"] = True
        result["raw_output"] = output

        sections, resource_discovery, mm_constraints = self._scan_constraints(output)
        result["location"] = sections["location"]
        result["colocation"] = sections["colocation"]
        result["order"] = sections["order"]
        result["resource_discovery"] = resource_discovery
        self._detect_majority_makers(result, mm_constraints)

        return result

    def _scan_constraints(self, output: str) -> tuple:
        """Scan pcs constraint output: section state machine (both pcs
        spellings, C1), resource-discovery contexts, and the majority-
        maker constraint tracking. Returns (sections dict,
        resource_discovery list, mm_constraints dict). Verbatim from
        get_constraints (M2, five-pillar review).

        NOTE: config_extractor._parse_constraints keeps a sibling copy
        of the section machine (different collection shapes) - sharing
        it is the remaining M1.3 follow-up."""
        sections = {"location": [], "colocation": [], "order": []}
        resource_discovery = []
        current_section = None
        previous_line = ""

        # Track majority maker constraints per node
        # A majority maker must have constraints avoiding:
        # 1. SAPHanaTopology (required)
        # 2. SAPHanaController OR SAPHana (required)
        # resource-discovery=never is optional but recommended
        mm_constraints = {}  # node -> {'topology': bool, 'controller': bool, 'resource_discovery': bool}

        for line in output.split("\n"):
            line_stripped = line.strip()

            # Detect sections. pcs 0.11+ prints 'Order Constraints:',
            # pcs <= 0.10 prints 'Ordering Constraints:' - both spellings
            # are accepted (C1, Review Round 2). This parser re-renders
            # cib.xml through the locally installed pcs, so the spelling
            # follows the workstation's pcs version, not the cluster's.
            if line_stripped.startswith("Location Constraints:"):
                current_section = "location"
            elif line_stripped.startswith("Colocation Constraints:"):
                current_section = "colocation"
            elif line_stripped.startswith(("Ordering Constraints:", "Order Constraints:")):
                current_section = "order"
            elif (
                current_section
                and line
                and not line[0].isspace()
                and "=" not in line_stripped
                and ":" in line_stripped
            ):
                # Any other unindented top-level header ('Ticket
                # Constraints:' in the pcs constraint renderer; 'Alerts:',
                # 'Resources Defaults:', 'Cluster Properties:' when a full
                # 'pcs config' dump reaches this parser) ends the current
                # constraint section. Constraint lines are always indented
                # and carry no bare ':' part, so they never hit this.
                current_section = None
            elif line_stripped and current_section:
                # Add to appropriate section
                if current_section == "location":
                    sections["location"].append(line_stripped)
                elif current_section == "colocation":
                    sections["colocation"].append(line_stripped)
                elif current_section == "order":
                    sections["order"].append(line_stripped)

            # Track resource-discovery settings with context (previous line has node info)
            if "resource-discovery=never" in line.lower():
                # Previous line contains the node: "resource 'X' avoids node 'nodename'"
                context = f"{previous_line} | {line_stripped}"
                resource_discovery.append(context)

                # Extract node name and resource for majority maker detection
                match = re.search(r"avoids node '([^']+)'", previous_line)
                if match:
                    node = match.group(1)
                    if node not in mm_constraints:
                        mm_constraints[node] = {
                            "topology": False,
                            "controller": False,
                            "resource_discovery": True,
                        }
                    else:
                        mm_constraints[node]["resource_discovery"] = True

            # Check for location constraints that avoid a node (with or without resource-discovery)
            # Pattern: resource 'X' avoids node 'nodename' with score INFINITY
            # RHEL 10 pcs prints pattern-based constraints as
            # "resource pattern '.*SAPHana.*' avoids node 'X'"; older
            # versions print "resource 'rsc_name' avoids node 'X'".
            if current_section == "location" and "avoids node" in line_stripped:
                is_pattern = "resource pattern" in line_stripped
                match = re.search(
                    r"resource (?:pattern )?'([^']+)'.*avoids node '([^']+)'",
                    line_stripped,
                )
                if match:
                    selector = match.group(1)
                    node = match.group(2)

                    if node not in mm_constraints:
                        mm_constraints[node] = {
                            "topology": False,
                            "controller": False,
                            "resource_discovery": False,
                        }

                    def _covers(marker):
                        """Does this constraint's selector cover a resource
                        matching the marker? Semantics shared with
                        ConfigExtractor via pcs_selector_covers (see its
                        docstring for the truncation and pattern rules)."""
                        return pcs_selector_covers(selector, marker, is_pattern)

                    # Check if this is a SAPHanaTopology constraint
                    if _covers("SAPHanaTop"):
                        mm_constraints[node]["topology"] = True

                    # Check if this is a SAPHanaController or SAPHana constraint
                    # (filesystem avoidance alone must not count)
                    if _covers("SAPHanaCon") or (
                        _covers("SAPHana")
                        and not _covers("SAPHanaTop")
                        and not _covers("SAPHanaFS")
                        and not _covers("SAPHanaFil")
                    ):
                        mm_constraints[node]["controller"] = True

            previous_line = line_stripped
        return sections, resource_discovery, mm_constraints

    def _detect_majority_makers(self, result: dict, mm_constraints: dict) -> None:
        """Identify hana-excluded nodes from the scanned constraints
        (all matches, C13; the legacy singulars keep the first).
        Verbatim from get_constraints."""
        # Identify nodes excluded from both SAPHanaTopology AND
        # SAPHanaController. These are majority makers (Scale-Out,
        # clone-max>=4) or app servers (Scale-Up) - the actual
        # determination depends on clone-max, checked at a higher level.
        # Collect ALL of them (review round 2, C13): real scale-outs run
        # 2+ tie-breakers, and the old loop broke after the first match.
        for node, constraints in mm_constraints.items():
            if constraints["topology"] and constraints["controller"]:
                result["hana_excluded_nodes"].append(node)
                result["majority_makers"].append(node)  # Consumers must check clone-max
                if result["majority_maker"] is None:
                    result["hana_excluded_node"] = node
                    result["majority_maker"] = node  # Legacy field - first match
                    result["majority_maker_info"] = {
                        "node": node,
                        "has_topology_constraint": constraints["topology"],
                        "has_controller_constraint": constraints["controller"],
                        "has_resource_discovery": constraints["resource_discovery"],
                    }

    def get_properties(self) -> Dict[str, Any]:
        """Get cluster properties.

        Returns:
            Dict with:
            - success: bool
            - raw_output: full pcs property output
            - properties: dict of property name -> value
        """
        result = {"success": False, "raw_output": "", "properties": {}}

        success, output = self._run_pcs("property config", "properties")
        if not success:
            result["error"] = output
            return result

        result["success"] = True
        result["raw_output"] = output

        # C16 (review round 2): real pcs prints 'key=value' lines under
        # a 'Cluster Properties: <id>' header - the old parser expected
        # the colon style ('stonith-enabled: true') that pcs never emits
        # and the ':'-gate rejected every real property line.
        for line in output.split("\n"):
            stripped = line.strip()
            if not stripped or stripped.startswith("Cluster Properties:"):
                continue
            if "=" in stripped:
                key, _, value = stripped.partition("=")
                result["properties"][key.strip()] = value.strip()

        return result

    def get_stonith(self) -> Dict[str, Any]:
        """Get STONITH/fencing configuration.

        Returns:
            Dict with:
            - success: bool
            - raw_output: full pcs stonith output
            - devices: list of STONITH devices
            - enabled: whether STONITH is enabled
        """
        result = {"success": False, "raw_output": "", "devices": [], "enabled": None}

        # Get STONITH config
        success, output = self._run_pcs("stonith config", "stonith_config")
        if success:
            result["success"] = True
            result["raw_output"] = output

            import re

            for line in output.split("\n"):
                line = line.strip()
                # Extract just the device name from "Resource: device_name (class=stonith ...)"
                if line.startswith("Resource:"):
                    match = re.match(r"Resource:\s*(\S+)", line)
                    if match:
                        result["devices"].append(match.group(1))
                elif line.startswith("*"):
                    # Handle "* device_name" format
                    match = re.match(r"\*\s*(\S+)", line)
                    if match:
                        result["devices"].append(match.group(1))

        # Get STONITH enabled status from properties
        props = self.get_properties()
        if props["success"]:
            stonith_enabled = props["properties"].get("stonith-enabled", "")
            if stonith_enabled.lower() == "true":
                result["enabled"] = True
            elif stonith_enabled.lower() == "false":
                result["enabled"] = False

        return result

    def get_nodes(self) -> Dict[str, Any]:
        """Get cluster nodes status.

        Returns:
            Dict with:
            - success: bool
            - raw_output: full pcs status nodes output
            - nodes: list of node names
        """
        result = {"success": False, "raw_output": "", "nodes": []}

        success, output = self._run_pcs("status nodes", "nodes")
        if not success:
            result["error"] = output
            return result

        result["success"] = True
        result["raw_output"] = output

        # Parse node names, section-aware (C31, review round 2): the
        # old parser added every token after ANY ':' - bulleted
        # ' * Node n (1): online, feature set 3.20.1' lines contributed
        # the state words and feature-set numbers as node names, and
        # bracketed lists contributed '[' and ']'. Three real shapes:
        # flat ('Offline: n1 n2'), bulleted crm_mon-style, bracketed.
        from ..executor import valid_hostname

        seen = set()
        nodes = []
        for line in output.split("\n"):
            stripped = line.strip()
            if not stripped:
                continue
            # bulleted crm_mon-style: ' * Node <name> (<id>): <state>...'
            m = re.match(r"\**\s*Node\s+(\S+)\s+\(\d+\):", stripped)
            if m:
                name = m.group(1)
                if valid_hostname(name) and name not in seen:
                    seen.add(name)
                    nodes.append(name)
                continue
            if ":" not in stripped:
                continue
            head, tail = stripped.split(":", 1)
            # only node-section labels contribute (Online/Standby -
            # including 'Standby with resource(s) running' - plus
            # Offline/Maintenance); label-only headers like
            # 'Pacemaker Nodes:' never carry node names
            if head.startswith(("Online", "Offline", "Standby", "Maintenance")):
                for token in tail.split():
                    token = token.strip("[]()")
                    if valid_hostname(token) and token not in seen:
                        seen.add(token)
                        nodes.append(token)

        result["nodes"] = nodes

        return result

    def get_full_config(self) -> Dict[str, Any]:
        """Get complete cluster configuration.

        Returns:
            Dict combining all configuration sections
        """
        return {
            "cib_path": self.cib_path,
            "pcs_available": self._pcs_available,
            "resources": self.get_resources(),
            "resource_config": self.get_resource_config(),
            "constraints": self.get_constraints(),
            "properties": self.get_properties(),
            "stonith": self.get_stonith(),
            "nodes": self.get_nodes(),
        }

    def get_report_summary(self) -> Dict[str, Any]:
        """Get configuration summary suitable for PDF report.

        Returns:
            Dict with formatted data for report generation
        """
        config = self.get_full_config()

        summary = {
            "available": config["resources"].get("success", False),
            "source": self.cib_path,
            "resources": {
                "total": len(config["resources"].get("resources", [])),
                "clones": len(config["resources"].get("clones", [])),
                "primitives": len(config["resources"].get("primitives", [])),
                "list": config["resources"].get("resources", []),
                "raw": config["resources"].get("raw_output", ""),
            },
            "constraints": {
                "location": config["constraints"].get("location", []),
                "colocation": config["constraints"].get("colocation", []),
                "order": config["constraints"].get("order", []),
                "resource_discovery": config["constraints"].get("resource_discovery", []),
                "raw": config["constraints"].get("raw_output", ""),
            },
            "sap_hana": config["resource_config"].get("sap_hana", {}),
            "stonith": {
                "enabled": config["stonith"].get("enabled"),
                "devices": config["stonith"].get("devices", []),
                "raw": config["stonith"].get("raw_output", ""),
            },
            "properties": config["properties"].get("properties", {}),
            # Node excluded from HANA resources (app server in Scale-Up, majority maker in Scale-Out)
            "hana_excluded_node": config["constraints"].get("hana_excluded_node"),
            "majority_maker": config["constraints"].get(
                "majority_maker"
            ),  # Legacy - check clone-max
            "majority_maker_info": config["constraints"].get("majority_maker_info", {}),
            # Plural forms (review round 2, C13) - consumers filter by
            # cluster membership (stale avoids for removed nodes)
            "majority_makers": list(config["constraints"].get("majority_makers", [])),
            "hana_excluded_nodes": list(config["constraints"].get("hana_excluded_nodes", [])),
        }

        return summary
