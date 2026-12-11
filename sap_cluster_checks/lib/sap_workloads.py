"""SAP workload classification.

THE extension seam for SAP application server (ASCS/ERS) clusters: a
cluster carries a SET of SAP workloads, not one kind - the RHEL
cost-optimized S/4HANA architecture manages HANA system replication AND
ASCS/ERS instances in ONE pacemaker cluster.

Workload kinds:
- sap_hana: SAPHana/SAPHanaController/SAPHanaTopology resource agents
  (ANGI and legacy generations)
- sap_app: SAP application server instances managed by the
  resource-agents-sap package - SAPInstance (ASCS/ERS/PAS/AAS and other
  instance types) and SAPStartSrv resources (RHEL for SAP Solutions,
  'Configuring HA clusters to manage SAP NetWeaver or S/4HANA
  application server instances')

Detection runs on pcs resource-config text (live, sosreport, or the
engine's cached resource summary); the agent type= patterns are stable
across RHEL 8/9/10 renderings.
"""

import re
from typing import Optional, Set

# Workload kinds (schema values for workload_filter)
WORKLOAD_SAP_HANA = "sap_hana"
WORKLOAD_SAP_APP = "sap_app"
WORKLOAD_KINDS = (WORKLOAD_SAP_HANA, WORKLOAD_SAP_APP)

# Agent type= patterns in pcs resource config output. The SAP HANA
# agents match SAPHana* but NOT the SAPInstance/SAPStartSrv family;
# the app-family marker uses the agent type only (a HANA cluster also
# has /usr/sap mounts - filesystems must not classify it as sap_app).
_HANA_AGENT_RE = re.compile(r"type=(?:ocf:heartbeat:)?SAPHana(?:Controller|Topology|Filesystem)?\b")
_APP_AGENT_RE = re.compile(r"type=(?:ocf:heartbeat:)?(?:SAPInstance|SAPStartSrv)\b")


def detect_workloads(resource_config_text: Optional[str]) -> Set[str]:
    """Return the set of SAP workloads this cluster carries.

    Pure function on pcs resource-config text; tolerant of garbage and
    missing input (a cluster without SAP resources is no SAP workload -
    the rules engine treats an empty set as 'no workload filter applies
    to rules that ask for one').
    """
    if not isinstance(resource_config_text, str) or not resource_config_text:
        return set()

    workloads: Set[str] = set()
    if _HANA_AGENT_RE.search(resource_config_text):
        workloads.add(WORKLOAD_SAP_HANA)
    if _APP_AGENT_RE.search(resource_config_text):
        workloads.add(WORKLOAD_SAP_APP)
    return workloads
