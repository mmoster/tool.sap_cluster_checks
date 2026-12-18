"""Data model of the rules engine.

CheckStatus, Severity, CheckResult, RuleDefinition, and the
get_rhel_major helper live here so every rules/ module (and only
these) can import them without cycles: engine.py re-exports them for
compatibility, and the mixins in loader/sosreport/execution/scopes/
handlers import from here directly.

Contract: these types are the stable interchange between the YAML
rules, the engine, and the report layer. Field changes are breaking
changes for every consumer.
"""

import re
from enum import Enum
from typing import Any, Dict, Optional

from ..lib.compat import dataclass


class Severity(Enum):
    """Check severity levels."""

    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class CheckStatus(Enum):
    """Check result status."""

    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


@dataclass
class CheckResult:
    """Result of a single health check."""

    check_id: str = None
    description: str = None
    status: CheckStatus = None
    severity: Severity = None
    message: str = None
    details: Dict[str, Any] = None
    node: Optional[str] = None

    def __post_init__(self):
        if self.details is None:
            self.details = {}


@dataclass
class RuleDefinition:
    """Parsed rule definition from YAML."""

    check_id: str = None
    version: str = None
    severity: str = None
    description: str = None
    # Short fix hint from the rule YAML (schema: optional). Serialized
    # into each result of the analysis YAML so the PDF renders it from
    # the file alone - no rule lookup at render time (architecture
    # review 2026-12-18, follow-up: the PDF must not interpret).
    remediation: str = None
    enabled: bool = True
    optional: bool = False  # If True, failures are warnings in non-strict mode
    hana_nodes_only: bool = False  # If True, skip majority maker nodes (no HANA)
    skip_standby: bool = False  # If True, skip nodes in standby (resource not managed)
    source_definitions: Dict[str, Any] = None
    parser: Dict[str, Any] = None
    validation_logic: Dict[str, Any] = None
    topology_filter: Any = None  # str, list of str, or None (all topologies)
    # SAP workload filter (sap_hana / sap_app / list of / None = all):
    # None keeps existing rules running everywhere exactly as before;
    # rules for one workload kind name it (sap_app rules for ASCS/ERS
    # clusters, HANA rules can be stamped sap_hana over time)
    workload_filter: Any = None
    raw_yaml: Dict[str, Any] = None

    def __post_init__(self):
        if self.raw_yaml is None:
            self.raw_yaml = {}


def get_rhel_major(access_config, default=9):
    """Get RHEL major version from an access config (dataclass or dict)."""
    if hasattr(access_config, "clusters"):
        for cluster_info in access_config.clusters.values():
            rv = cluster_info.get("rhel_version", "")
            match = re.search(r"(\d+)", str(rv))
            if match:
                return int(match.group(1))
    elif isinstance(access_config, dict):
        rv = access_config.get("rhel_version", "")
        match = re.search(r"(\d+)", str(rv))
        if match:
            return int(match.group(1))
    return default
