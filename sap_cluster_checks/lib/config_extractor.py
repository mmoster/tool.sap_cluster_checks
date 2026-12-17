"""
Cluster Configuration Extractor

Extracts SAP HANA cluster configuration from pcs config output.
Works with:
- SOSreport: reads sos_commands/pacemaker/pcs_config file
- Offline cluster (SSH): runs pcs -f /var/lib/pacemaker/cib/cib.xml config
- Running cluster: runs pcs config (active configuration)

Output: YAML file with standardized cluster configuration for PDF report generation.
"""

import re
import shlex
import subprocess
from pathlib import Path

from .. import executor
from .cib_parser import pcs_selector_covers
from typing import Dict, Any, Optional, List
from datetime import datetime

import yaml

import logging

logger = logging.getLogger(__name__)


def _int_or_none(raw, what: str):
    """int(raw), or None with a warning naming the value.

    R-6 (re-review 2026-12-17): the clone meta values come from an
    untrusted sosreport; an unguarded int() raised ValueError on one
    odd value and from_sosreport returned None - the ENTIRE extraction
    (SID, VIP, stonith, ...) was lost over a single field. The bad
    field is dropped and reported instead (cib_parser does the same).
    """
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning("config extraction: implausible %s value %r ignored", what, raw)
        return None


# Primary HANA VIP: a vip_/ip_ name segment, no role markers of
# clearly-non-primary IPs (ASCS/ERS/app-server/readonly/secondary).
# Module-level (M2, five-pillar review): the marker list lived inside
# _store_vip_resource.
PRIMARY_EXCLUDE_MARKERS = (
    "ascs",
    "ers",
    "pas_",
    "aas_",
    "readonly",
    "slave",
    "secondary",
    "_sec",
)


def categorize_saphana_resource(res_type: str):
    """THE resource-type categorization (M2, five-pillar review): the
    store dispatch and the clone-type mapping kept two hand-synced
    copies of these conditions. Returns one of 'controller',
    'topology', 'filesystem', 'saphana', 'vip' - or None for unrelated
    agent types."""
    if "SAPHanaController" in res_type:
        return "controller"
    if "SAPHanaTopology" in res_type:
        return "topology"
    if "SAPHanaFilesystem" in res_type:
        return "filesystem"
    if "SAPHana" in res_type and "Controller" not in res_type and "Topology" not in res_type:
        return "saphana"
    if "IPaddr2" in res_type or "IPaddr" in res_type:
        return "vip"
    return None


class ConfigExtractor:
    """Extract cluster configuration from pcs config output."""

    # Default cib.xml location
    DEFAULT_CIB_PATH = "/var/lib/pacemaker/cib/cib.xml"

    def __init__(self):
        self.config = {}
        self._raw_output = ""
        self._source = None

    @classmethod
    def from_sosreport(cls, sosreport_path: str) -> Optional["ConfigExtractor"]:
        """Create extractor from SOSreport directory.

        Args:
            sosreport_path: Path to extracted SOSreport directory

        Returns:
            ConfigExtractor instance or None if pcs_config not found
        """
        sos_path = Path(sosreport_path)  # pylint: disable=redefined-outer-name
        # M1.3: pcs_resource_config is the fallback when the full
        # pcs_config is absent (the legacy parser in sosreport_discovery
        # tried both; both now go through here)
        candidates = [
            sos_path / "sos_commands/pacemaker/pcs_config",
            sos_path / "sos_commands/pacemaker/pcs_resource_config",
        ]
        pcs_config_path = next((c for c in candidates if c.exists()), None)

        if pcs_config_path is None:
            return None

        try:
            # errors=replace: pcs_config comes from an UNTRUSTED sosreport;
            # a non-UTF-8 byte must not kill the run during report
            # assembly, after all checks have already run (B3)
            extractor = cls()  # pylint: disable=redefined-outer-name
            extractor._raw_output = pcs_config_path.read_text(errors="replace")
            extractor._source = f"sosreport:{sosreport_path}"
            extractor._parse_pcs_config()
            return extractor
        except Exception as e:  # noqa: BLE001 - degrade visibly, never crash
            logger.warning("pcs config extraction failed (source=%s): %s", sosreport_path, e)
            return None

    @classmethod
    def from_running_cluster(
        cls, host: str = None, user: str = "root"
    ) -> Optional["ConfigExtractor"]:
        """Create extractor from running cluster.

        Args:
            host: Remote host (None for local)
            user: SSH user for remote access

        Returns:
            ConfigExtractor instance or None if failed
        """
        try:
            if host:
                # Remote: through the unified executor (argv list, strict
                # host keys, sudo prefix for non-root users)
                from .. import executor

                success, output = executor.run_ssh(host, "pcs config", user=user)
                if not success:
                    return None
            else:
                # Local: argv list, no shell
                result = subprocess.run(
                    ["pcs", "config"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if result.returncode != 0:
                    return None
                output = result.stdout

            extractor = cls()  # pylint: disable=redefined-outer-name
            extractor._raw_output = output
            extractor._source = f"running_cluster:{host or 'local'}"
            extractor._parse_pcs_config()
            return extractor
        except Exception as e:  # noqa: BLE001 - B3/E1: degrade visibly, never crash
            logger.warning(
                "pcs config extraction failed (source=running_cluster:%s): %s", host or "local", e
            )
            return None

    @classmethod
    def from_cib_file(cls, cib_path: str) -> Optional["ConfigExtractor"]:
        """Create extractor from a local cib.xml file.

        Runs pcs against the file as an argv list - the cib path derives
        from sosreport extraction names (filesystem input) and must never
        pass through a shell.
        """
        try:
            result = subprocess.run(
                ["pcs", "-f", str(cib_path), "config"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode != 0:
                return None

            extractor = cls()  # pylint: disable=redefined-outer-name
            extractor._raw_output = result.stdout
            extractor._source = f"cib_file:{cib_path}"
            extractor._parse_pcs_config()
            return extractor
        except Exception as e:  # noqa: BLE001 - B3/E1: degrade visibly, never crash
            logger.warning("pcs config extraction failed (source=cib_file:%s): %s", cib_path, e)
            return None

    @classmethod
    def from_ssh_offline(
        cls, host: str, user: str = "root", cib_path: str = None
    ) -> Optional["ConfigExtractor"]:
        """Create extractor from offline cluster via SSH.

        Args:
            host: Remote host
            user: SSH user
            cib_path: Path to cib.xml on remote host

        Returns:
            ConfigExtractor instance or None if failed
        """
        cib_path = cib_path or cls.DEFAULT_CIB_PATH

        try:
            # Remote: through the unified executor. The cib path is quoted
            # inside the remote command string - the remote side executes
            # it through a shell, and the path may contain spaces.
            from .. import executor

            success, output = executor.run_ssh(
                host, f"pcs -f {shlex.quote(str(cib_path))} config", user=user
            )
            if not success:
                return None

            extractor = cls()  # pylint: disable=redefined-outer-name
            extractor._raw_output = output
            extractor._source = f"ssh_offline:{host}"
            extractor._parse_pcs_config()
            return extractor
        except Exception as e:  # noqa: BLE001 - B3/E1: degrade visibly, never crash
            logger.warning("pcs config extraction failed (source=ssh_offline:%s): %s", host, e)
            return None

    def _parse_pcs_config(self):
        """Parse pcs config output and extract all configuration."""
        self.config = {
            "extracted_at": datetime.now().isoformat(),
            "source": getattr(self, "_source", "unknown"),
            "cluster": {},
            "sap_hana": {},
            "resources": {},
            "stonith": {},
            "constraints": {},
            "properties": {},
        }

        self._clone_type_map = {}  # Maps clone name -> resource type category
        self._clone_meta_map = {}  # Clone name -> parsed clone-level meta attributes
        # F8 (external audit 2026-12-16): resource name owning the flat
        # sap_hana fields - the FIRST controller/saphana resource wins
        self._flat_resource_name = None

        self._parse_cluster_info()
        self._parse_resources()
        self._parse_stonith()
        self._parse_constraints()
        self._parse_properties()

    def _parse_cluster_info(self):
        """Extract cluster name and basic info."""
        # Cluster Name: from "Cluster Name:" line
        match = re.search(r"Cluster Name:\s*(\S+)", self._raw_output)
        if match:
            self.config["cluster"]["name"] = match.group(1)

    def _parse_resources(self):
        """Extract SAP HANA and related resources."""
        lines = self._raw_output.split("\n")

        # Track current resource being parsed
        current_clone = None
        current_resource = None
        current_section = None  # 'attributes', 'meta', 'operations'
        pending_vips = []  # Store VIP resources to update IPs later

        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()

            # Detect Clone/Promotable resources
            clone_match = re.match(r"\s*Clone:\s*(\S+)", line)
            if clone_match:
                current_clone = clone_match.group(1)
                current_resource = None
                current_section = None
                i += 1
                continue

            # Detect Group (reset clone context)
            group_match = re.match(r"\s*Group:\s*(\S+)", line)
            if group_match:
                current_clone = None
                current_resource = None
                current_section = None
                i += 1
                continue

            # Detect Resource (standalone or within Clone/Group)
            resource_match = re.match(
                r"\s*Resource:\s*(\S+)\s*\(class=(\S+)\s+(?:provider=(\S+)\s+)?type=(\S+)\)",
                line,
            )
            if resource_match:
                res_name = resource_match.group(1)
                res_class = resource_match.group(2)
                res_provider = resource_match.group(3) or ""
                res_type = resource_match.group(4)

                current_resource = {
                    "name": res_name,
                    "class": res_class,
                    "provider": res_provider,
                    "type": res_type,
                    "clone": current_clone,
                    "attributes": {},
                    "meta_attributes": {},
                    # M2 (review round 2): a never-filled "operations"
                    # list was dead weight here; the Operations: section
                    # STEERING branch stays (it stops operation lines
                    # polluting the instance attributes)
                }

                # Categorize resource (THE shared categorizer)
                category = categorize_saphana_resource(res_type)
                if category == "vip":
                    # Store VIP resource - will update IP when attributes are parsed
                    pending_vips.append(current_resource)
                elif category:
                    self._store_saphana_resource(category, current_resource, current_clone)

                # Record clone-to-type mapping for _parse_clone_meta()
                # (a Filesystem member does not make the clone 'saphana')
                if current_clone and category in ("controller", "saphana", "topology"):
                    self._clone_type_map[current_clone] = (
                        "topology" if category == "topology" else "saphana"
                    )

                current_section = None
                i += 1
                continue

            # Detect Meta Attributes section - MUST be checked before the
            # generic 'Attributes:' branch below: the meta header contains
            # 'Attributes:' as a substring and would otherwise extend the
            # instance-attribute section (C37, Review Round 2)
            if "Meta Attributes:" in stripped:
                if current_resource is None and current_clone:
                    # Clone-level meta attributes
                    self._parse_clone_meta(lines, i, current_clone)
                    current_section = None
                elif current_resource:
                    # Resource-level meta attributes
                    current_section = "meta"
                else:
                    current_section = None
                i += 1
                continue

            # Detect Attributes section (instance attributes)
            if "Attributes:" in stripped and current_resource:
                current_section = "attributes"
                i += 1
                continue

            # Detect Operations section
            if "Operations:" in stripped and current_resource:
                current_section = "operations"
                i += 1
                continue

            # Parse attribute values
            if current_section == "attributes" and current_resource and "=" in stripped:
                attr_match = re.match(r"(\S+)=(.+)", stripped)
                if attr_match:
                    key = attr_match.group(1)
                    value = attr_match.group(2).strip()
                    current_resource["attributes"][key] = value

                    # Extract key SAP HANA attributes (F8: the flat fields
                    # describe the FIRST controller; a second SID's values
                    # stay in sap_hana['resources'][resource name])
                    if self._flat_resource_name == current_resource["name"]:
                        if key == "SID":
                            self.config["sap_hana"]["sid"] = value
                        elif key == "InstanceNumber":
                            self.config["sap_hana"]["instance_number"] = value
                        elif key == "AUTOMATED_REGISTER":
                            self.config["sap_hana"]["automated_register"] = value.lower() == "true"
                        elif key == "PREFER_SITE_TAKEOVER":
                            self.config["sap_hana"]["prefer_site_takeover"] = (
                                value.lower() == "true"
                            )
                        elif key == "DUPLICATE_PRIMARY_TIMEOUT":
                            try:
                                self.config["sap_hana"]["duplicate_primary_timeout"] = int(value)
                            except ValueError:
                                pass

            # Parse resource-level meta attribute values
            elif current_section == "meta" and current_resource and "=" in stripped:
                meta_match = re.match(r"(\S+)=(.+)", stripped)
                if meta_match:
                    current_resource["meta_attributes"][meta_match.group(1)] = meta_match.group(
                        2
                    ).strip()

            i += 1

        # Process pending VIP resources (now that attributes are parsed)
        for vip_resource in pending_vips:
            self._store_vip_resource(vip_resource)

        # Apply stored clone-level meta attributes now that the block scan
        # has filled _clone_type_map: every real pcs layout (RHEL 8
        # through 10) prints the clone's Meta Attributes block BEFORE the
        # enclosed Resource: line, so the clone type is only known after
        # the whole block has been seen. Applying it at parse time always
        # missed and clone_max was never extracted from real configs.
        # F8 (external audit 2026-12-16): only the FLAT-OWNER's clone may
        # write the flat clone fields - a multi-SID cluster has one
        # saphana clone per SID and the old loop let the last one win.
        owner_clone = (
            self.config["sap_hana"]["resources"][self._flat_resource_name]["clone_name"]
            if self._flat_resource_name
            else None
        )
        topology_clone = self.config["sap_hana"].get("topology", {}).get("clone_name")
        for clone_name, clone_meta in self._clone_meta_map.items():
            clone_type = self._clone_type_map.get(clone_name)
            if clone_type == "saphana":
                if clone_name != owner_clone:
                    continue
                if "clone-max" in clone_meta:
                    value = _int_or_none(clone_meta["clone-max"], f"{clone_name} clone-max")
                    if value is not None:
                        self.config["sap_hana"]["clone_max"] = value
                if "promotable" in clone_meta:
                    self.config["sap_hana"]["promotable"] = (
                        clone_meta["promotable"].lower() == "true"
                    )
                if "interleave" in clone_meta:
                    self.config["sap_hana"]["interleave"] = (
                        clone_meta["interleave"].lower() == "true"
                    )
            elif clone_type == "topology":
                if topology_clone and clone_name != topology_clone:
                    continue
                if "clone-max" in clone_meta:
                    value = _int_or_none(clone_meta["clone-max"], f"{clone_name} clone-max")
                    if value is not None:
                        self.config["sap_hana"]["topology_clone_max"] = value

    def _store_saphana_resource(self, res_type: str, resource: dict, clone_name: str):
        """Store SAP HANA resource configuration.

        F8 (external audit 2026-12-16): every SAPHana resource is kept
        under sap_hana['resources'] keyed by resource name, and the flat
        fields describe the FIRST controller - the old last-wins behavior
        silently replaced a multi-SID cluster's primary with the last
        resource (HA1/00 values vanished under HA2/02), so downstream
        checks validated HA1's cluster against HA2's values.
        """
        # Per-resource storage (references to the live dicts - the
        # attributes fill in while parsing continues)
        resources = self.config["sap_hana"].setdefault("resources", {})
        resources[resource["name"]] = {
            "resource_type": resource["type"],
            "clone_name": clone_name,
            "attributes": resource["attributes"],
            "meta_attributes": resource["meta_attributes"],
        }

        # First resource of this type owns the per-type slot
        if res_type not in self.config["sap_hana"]:
            self.config["sap_hana"][res_type] = {
                "resource_name": resource["name"],
                "clone_name": clone_name,
                "type": resource["type"],
                "attributes": resource["attributes"],
                "meta_attributes": resource["meta_attributes"],
            }

        # Set main resource info - the FIRST controller/saphana wins the
        # flat fields
        if res_type in ("controller", "saphana"):
            if not self._flat_resource_name:
                self._flat_resource_name = resource["name"]
                self.config["sap_hana"]["resource_type"] = (
                    "SAPHanaController" if res_type == "controller" else "SAPHana"
                )
                self.config["sap_hana"]["resource_name"] = resource["name"]

    def _store_vip_resource(self, resource: dict):
        """Store VIP resource configuration."""
        if "vips" not in self.config["resources"]:
            self.config["resources"]["vips"] = []

        vip_info = {
            "resource_name": resource["name"],
            "ip": resource["attributes"].get("ip", ""),
            "cidr_netmask": resource["attributes"].get("cidr_netmask", ""),
            "nic": resource["attributes"].get("nic", ""),
        }
        self.config["resources"]["vips"].append(vip_info)

        # Detect SAP HANA VIPs from the resource NAME (C30, review
        # round 2): real clusters name their VIPs vip_<SID>_<INST>,
        # rsc_vip_<SID>_<INST>_primary/_readonly, rsc_ip_<SID>... and
        # vip2_... for the secondary. The old '^vip_<sid>_<digits>$'
        # regex matched NONE of these (even the classic
        # 'vip_S4D_HDB00' failed its pure-digits tail) and
        # sap_hana.virtual_ip was never set on any real cluster.
        sid = self.config["sap_hana"].get("sid", "").lower()
        res_name_lower = resource["name"].lower()

        # Secondary VIP: vip2_<SID> pattern (must contain SID if known)
        is_secondary = "vip2" in res_name_lower
        if is_secondary:
            # If we know SID, verify this VIP is for this SID
            if not sid or sid in res_name_lower:
                self.config["sap_hana"]["secondary_vip"] = vip_info["ip"]
                self.config["sap_hana"]["secondary_vip_resource"] = resource["name"]
            return

        has_vip_token = re.search(r"(?:^|[._-])(?:vip|ip)[_0-9]", res_name_lower)
        # If we know SID, the name must reference it (another SID's VIP
        # never becomes this cluster's primary)
        sid_matches = not sid or sid.lower() in res_name_lower
        if (
            has_vip_token
            and sid_matches
            and not any(m in res_name_lower for m in PRIMARY_EXCLUDE_MARKERS)
        ):
            # First-wins: pcs prints the primary VIP first; a later
            # suffixed VIP (e.g. _readonly) must not overwrite it
            if "virtual_ip" not in self.config["sap_hana"]:
                self.config["sap_hana"]["virtual_ip"] = vip_info["ip"]
                self.config["sap_hana"]["vip_resource"] = resource["name"]

    def _parse_clone_meta(self, lines: List[str], start_idx: int, clone_name: str):
        """Parse clone-level meta attributes."""
        clone_meta = {}
        i = start_idx + 1

        while i < len(lines):
            line = lines[i].strip()
            if not line or line.startswith("Resource:") or line.startswith("Clone:"):
                break

            match = re.match(r"(\S+)=(\S+)", line)
            if match:
                clone_meta[match.group(1)] = match.group(2)
            i += 1

        # Store for deferred application: at this point the clone's type
        # is unknown - every real pcs layout prints the clone's Meta
        # Attributes block BEFORE the enclosed Resource: line that carries
        # the agent type. The block is applied once _parse_resources has
        # filled _clone_type_map (see the end of _parse_resources).
        self._clone_meta_map[clone_name] = clone_meta

    def _parse_stonith(self):
        """Extract STONITH/fencing configuration."""
        lines = self._raw_output.split("\n")

        in_stonith = False
        current_device = None
        # C13 (follow-up review 2026-12-17): with several fence devices
        # every flat key took the LAST device's value. Every device is
        # kept now; the FIRST owns the flat keys (the same first-wins
        # rule as the multi-SID sap_hana flat fields, F8).
        self.config["stonith"].setdefault("devices", [])

        for line in lines:
            stripped = line.strip()

            # Detect STONITH resource
            if "class=stonith" in line:
                match = re.match(r"\s*Resource:\s*(\S+)\s*\(class=stonith\s+type=(\S+)\)", line)
                if match:
                    current_device = {
                        "name": match.group(1),
                        "type": match.group(2),
                        "attributes": {},
                    }
                    self.config["stonith"]["devices"].append(current_device)
                    self.config["stonith"].setdefault("device", match.group(1))
                    self.config["stonith"].setdefault("type", match.group(2))
                    in_stonith = True
                continue

            # Parse STONITH attributes
            if in_stonith and current_device and "=" in stripped:
                # Stop at next section
                if (
                    stripped.startswith("Operations:")
                    or stripped.startswith("Resource:")
                    or stripped.startswith("Clone:")
                ):
                    in_stonith = False
                    continue

                match = re.match(r"(\S+)=(.+)", stripped)
                if match:
                    key = match.group(1)
                    value = match.group(2).strip()
                    current_device["attributes"][key] = value

                    # Extract key STONITH attributes (first device owns
                    # the flat keys - C13)
                    if key == "pcmk_host_map":
                        current_device["pcmk_host_map"] = value
                        # Parse host map into structured format
                        host_map = {}
                        for mapping in value.split(";"):
                            if ":" in mapping:
                                node, target = mapping.split(":", 1)
                                host_map[node.strip()] = target.strip()
                        current_device["host_map"] = host_map
                        self.config["stonith"].setdefault("pcmk_host_map", value)
                        self.config["stonith"].setdefault("host_map", host_map)
                    elif key in ("ip", "username", "ssl", "ssl_insecure", "power_wait"):
                        self.config["stonith"].setdefault(key, value)

    def _parse_constraints(self):
        """Extract location, colocation, and order constraints."""
        lines = self._raw_output.split("\n")

        current_section = None
        constraints = {
            "location": [],
            "colocation": [],
            "order": [],
            "hana_excluded_node": None,  # Node with HANA exclusion constraints
            "majority_maker": None,  # Only set if clone-max >= 4 (Scale-Out)
            # Plural forms (review round 2, C13): more than one node can
            # be excluded from HANA; the legacy singulars keep the first.
            "hana_excluded_nodes": [],
            "majority_makers": [],  # Only set if clone-max >= 4 (Scale-Out)
        }
        # Track which nodes have both SAPHanaTopology AND SAPHanaController exclusion constraints
        nodes_excluded_from_controller = set()
        nodes_excluded_from_topology = set()

        for line in lines:
            stripped = line.strip()

            if stripped.startswith("Location Constraints:"):
                current_section = "location"
                continue
            if stripped.startswith("Colocation Constraints:"):
                current_section = "colocation"
                continue
            # pcs 0.11+ prints 'Order Constraints:', pcs <= 0.10 prints
            # 'Ordering Constraints:' - both spellings must open the order
            # section (C1, Review Round 2)
            if stripped.startswith(("Ordering Constraints:", "Order Constraints:")):
                current_section = "order"
                continue
            # Any other unindented top-level header ends the constraints
            # block: RHEL 10 'pcs config' follows the constraints with
            # 'Alerts:', 'Resources Defaults:', 'Operations Defaults:',
            # 'Cluster Properties:', older renderers with 'Ticket
            # Constraints:' and 'Resources:'. Constraint lines are always
            # indented and carry '=', so they never match this (C1).
            if (
                current_section
                and line
                and not line[0].isspace()
                and "=" not in stripped
                and ":" in stripped
            ):
                current_section = None
                continue

            if current_section and stripped:
                constraints[current_section].append(stripped)

                # Track location constraints that exclude HANA resources from nodes
                if (
                    current_section == "location"
                    and "avoids node" in stripped
                    and "INFINITY" in stripped
                ):
                    match = re.search(
                        r"resource (?:pattern )?'([^']+)'.*avoids node '([^']+)'",
                        stripped,
                    )
                    if match:
                        selector = match.group(1)
                        node = match.group(2)
                        is_pattern = "resource pattern" in stripped

                        def _covers(marker):
                            """Selector semantics shared with CIBParser:
                            handles 16-char truncated ANGI resource names
                            (rsc_SAPHanaCon_*) and pattern selectors like
                            '.*SAPHana.*' (C2, Review Round 2)."""
                            return pcs_selector_covers(selector, marker, is_pattern)

                        # SAPHanaController exclusion (or a generic SAPHana
                        # pattern - filesystem-only avoidance must not count)
                        if _covers("SAPHanaCon") or (
                            _covers("SAPHana")
                            and not _covers("SAPHanaTop")
                            and not _covers("SAPHanaFS")
                            and not _covers("SAPHanaFil")
                        ):
                            nodes_excluded_from_controller.add(node)
                        # SAPHanaTopology exclusion
                        if _covers("SAPHanaTop"):
                            nodes_excluded_from_topology.add(node)

        # A node excluded from BOTH SAPHanaTopology AND SAPHanaController
        # is either an app server (Scale-Up) or majority maker (Scale-Out)
        # The distinction depends on clone-max which is checked here
        excluded_from_both = nodes_excluded_from_controller & nodes_excluded_from_topology
        if excluded_from_both:
            # Collect ALL excluded nodes (review round 2, C13); the
            # legacy singular fields keep the first (sorted) entry
            constraints["hana_excluded_nodes"] = sorted(excluded_from_both)
            constraints["hana_excluded_node"] = sorted(excluded_from_both)[0]
            # Scale-Out only (see the field docstring above): cli.py
            # re-checks the cluster type before promoting this node to a
            # majority maker, but a Scale-Up app server must never be
            # flagged here (C2, Review Round 2). Consumers filter the
            # plural by cluster membership (stale avoids for removed
            # nodes must not surface as phantom majority makers).
            clone_max = self.config["sap_hana"].get("clone_max") or 0
            if clone_max >= 4:
                constraints["majority_makers"] = sorted(excluded_from_both)
                constraints["majority_maker"] = sorted(excluded_from_both)[0]

        self.config["constraints"] = constraints

    def _parse_properties(self):
        """Extract cluster properties."""
        lines = self._raw_output.split("\n")

        in_properties = False
        properties = {}

        for line in lines:
            stripped = line.strip()

            if "Cluster Properties:" in stripped:
                in_properties = True
                continue

            if in_properties:
                # Stop at the next top-level section: pcs >= 0.11 prints
                # 'Resources Defaults:'/'Operations Defaults:' (plural),
                # pcs <= 0.10 'Resource Defaults:'/'Operation Defaults:'
                # (singular). Any other unindented header without '='
                # ('Alerts:', 'Fences:', ...) also ends the block. Property
                # lines are always indented and carry '=', so this cannot
                # truncate the property values (C37, Review Round 2).
                if (
                    line
                    and not line[0].isspace()
                    and "=" not in stripped
                    and not stripped.startswith("Cluster Properties:")
                ):
                    break

                # Parse property=value (default) or property=value
                match = re.match(r"(\S+)=(\S+)(?:\s+\(default\))?", stripped)
                if match:
                    properties[match.group(1)] = match.group(2)

        self.config["properties"] = properties

        # Extract key properties
        if "stonith-enabled" in properties:
            self.config["stonith"]["enabled"] = properties["stonith-enabled"].lower() == "true"

        # Extract versions from dc-version (format: 2.1.9-1.el9-49aab9983)
        dc_version = properties.get("dc-version", "")
        if dc_version:
            # Extract Pacemaker version (first part before -)
            pacemaker_match = re.match(r"(\d+\.\d+\.\d+)", dc_version)
            if pacemaker_match:
                self.config["cluster"]["pacemaker_version"] = pacemaker_match.group(1)

            # Extract RHEL version from el<N> pattern
            rhel_match = re.search(r"\.el(\d+)", dc_version)
            if rhel_match:
                self.config["cluster"]["rhel_version"] = f"RHEL {rhel_match.group(1)}"

    def get_config(self) -> Dict[str, Any]:
        """Return the extracted configuration."""
        return self.config

    def write_yaml(self, output_path: str) -> str:
        """Write configuration to YAML file.

        Args:
            output_path: Path to output YAML file

        Returns:
            Path to written file
        """
        output_path = Path(output_path)

        from .utils import write_protected

        write_protected(
            output_path,
            yaml.dump(
                executor.redact_secrets_deep(self.config),
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True,
            ),
        )

        return str(output_path)
