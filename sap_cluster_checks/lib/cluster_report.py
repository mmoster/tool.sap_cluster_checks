"""
Unified Cluster Report Data Model

This module defines the ClusterReportData dataclass that captures ALL data
needed for generating consistent reports, regardless of data source
(SSH live, SOSreport, local execution).

Usage:
    from sap_cluster_checks.lib.cluster_report import ClusterReportData

    # Build report data from health check
    report_data = ClusterReportData(
        cluster_name="my_cluster",
        nodes=["node1", "node2"],
        ...
    )

    # Serialize to dict for YAML
    from dataclasses import asdict
    yaml_data = asdict(report_data)

    # Load from YAML
    report_data = ClusterReportData.from_dict(yaml_data)
"""

from datetime import datetime
from typing import Dict, List, Any

from .compat import dataclass, asdict


# Report format version for backwards compatibility
REPORT_VERSION = "1.0.0"


def is_warning_finding_severity(severity) -> bool:
    """Is a FAILED check with this severity a warning, not a failure?

    THE single definition shared by the engine summary, the terminal
    summary and the PDF report (review round 2, C28): the executive
    summary used to count every FAILED status while the report's own
    Failed Checks section filtered WARNING out - the numbers
    contradicted each other in the same document, and INFO-severity
    findings leaked into the Failed list. A FAILED finding with
    WARNING or INFO severity is a warning/informational outcome;
    everything else (CRITICAL by enum definition) is a failure.

    `severity` may be a Severity enum or its string value.
    """
    return str(getattr(severity, "value", severity)).upper() in ("WARNING", "INFO")


def partition_check_findings(results: list) -> dict:
    """Partition report results (dicts with status/severity keys) into
    passed/failed/warnings/errors/skipped lists.

    Same C28 rationale: the PDF check-results section filter and the
    summary counts must come from this one partition or the report
    contradicts itself.
    """
    return {
        "passed": [r for r in results if r.get("status") == "PASSED"],
        "failed": [
            r
            for r in results
            if r.get("status") == "FAILED" and not is_warning_finding_severity(r.get("severity"))
        ],
        "warnings": [
            r
            for r in results
            if r.get("status") == "FAILED" and is_warning_finding_severity(r.get("severity"))
        ],
        "errors": [r for r in results if r.get("status") == "ERROR"],
        "skipped": [r for r in results if r.get("status") == "SKIPPED"],
    }


@dataclass
class ClusterReportData:
    """
    Unified data model for SAP HANA cluster health check reports.

    This dataclass captures ALL data needed to generate consistent reports,
    regardless of whether the data came from:
    - Live SSH access
    - SOSreport analysis
    - Local execution on cluster node
    - Ansible

    The data can be serialized to YAML and later deserialized to regenerate
    reports with full fidelity.
    """

    # =========================================================================
    # METADATA
    # =========================================================================
    version: str = REPORT_VERSION
    timestamp: str = None

    # =========================================================================
    # DATA SOURCE INFORMATION
    # =========================================================================
    data_source: str = "Unknown"  # Human-readable description
    access_method: str = "unknown"  # ssh, sosreport, local, ansible
    used_cib_xml: bool = False  # True if parsed cib.xml (cluster was stopped)
    cluster_running: bool = True  # False if cluster services not running
    hana_resource_state: str = (
        None  # running/partially_running/stopped/disabled/unmanaged/absent/unknown
    )
    hana_db_status: Dict[str, Any] = None  # HANA DB running state, managed flag, SR info

    # =========================================================================
    # CLUSTER INFORMATION
    # =========================================================================
    cluster_name: str = "Unknown"
    # N8 (follow-up review 2026-12-17): the cluster_id travels in the
    # YAML so a re-render (--report / python -m report_generator) can
    # reproduce the writer's filename without guessing from the name
    cluster_id: str = None
    cluster_type: str = "Scale-Up"  # Scale-Up or Scale-Out
    nodes: List[str] = None
    majority_makers: List[str] = None

    # OS/Software versions
    rhel_version: str = None
    pacemaker_version: str = None
    resource_agent: str = None  # e.g. 'resource-agents-sap-hana-0.162.1 (legacy)'

    # =========================================================================
    # SAP HANA CONFIGURATION
    # =========================================================================
    sid: str = None
    instance_number: str = None
    virtual_ip: str = None
    secondary_vip: str = None
    replication_mode: str = None  # sync, syncmem, async
    operation_mode: str = None  # logreplay, delta_datashipping
    secondary_read: bool = None

    # Node configuration
    node1_hostname: str = None
    node1_ip: str = None
    node2_hostname: str = None
    node2_ip: str = None
    sites: List[str] = None
    # Per-node hardware: {node: {cpus, sockets, cores_per_socket,
    # threads_per_core, ram_gib, ip}}
    node_hardware: Dict[str, Any] = None

    # =========================================================================
    # HA PARAMETERS
    # =========================================================================
    prefer_site_takeover: bool = None
    automated_register: bool = None
    duplicate_primary_timeout: int = None
    migration_threshold: int = None

    # =========================================================================
    # RESOURCE CONFIGURATION
    # =========================================================================
    resource_type: str = None  # SAPHana or SAPHanaController
    resource_name: str = None
    topology_resource: str = None
    vip_resource: str = None
    secondary_vip_resource: str = None

    # STONITH/Fencing
    stonith_device: str = None
    stonith_params: Dict[str, Any] = None

    # Full resource configuration from CIB (for detailed report section)
    resource_config: Dict[str, Any] = None

    # =========================================================================
    # INSTALLATION STATUS
    # =========================================================================
    install_status: Dict[str, Any] = None

    # =========================================================================
    # CHECK RESULTS
    # =========================================================================
    results: List[Dict[str, Any]] = None
    summary: Dict[str, Any] = None

    def __post_init__(self):
        """Initialize default values for mutable fields."""
        if self.timestamp is None:
            self.timestamp = datetime.now().isoformat()
        if self.nodes is None:
            self.nodes = []
        if self.majority_makers is None:
            self.majority_makers = []
        if self.sites is None:
            self.sites = []
        if self.node_hardware is None:
            self.node_hardware = {}
        if self.stonith_params is None:
            self.stonith_params = {}
        if self.resource_config is None:
            self.resource_config = {}
        if self.hana_db_status is None:
            self.hana_db_status = {}
        if self.install_status is None:
            self.install_status = {}
        if self.results is None:
            self.results = []
        if self.summary is None:
            self.summary = {}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ClusterReportData":
        """
        Create ClusterReportData from a dictionary (e.g., loaded from YAML).

        Args:
            data: Dictionary containing report data

        Returns:
            ClusterReportData instance
        """
        # Filter to only known fields
        known_fields = set(cls.__annotations__.keys())
        filtered_data = {k: v for k, v in data.items() if k in known_fields}
        return cls(**filtered_data)

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert to dictionary for YAML serialization.

        Returns:
            Dictionary representation suitable for YAML export
        """
        return asdict(self)
