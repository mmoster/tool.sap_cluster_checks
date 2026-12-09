"""Majority-maker node parsing (CHK_MAJORITY_MAKER / CHK_CLUSTER_TYPE).

Pins the parser against the shapes seen in the wild:

- live output echoes 'majority_maker_node=<node>' AND then dumps the raw
  SAPHana location constraints ('avoids node' lines). find_all joined
  marker + constraint lines into one comma string ('ndc1hana03,
  ndc2hana03' on the restructured ndc cluster, 2026-12-09) which then
  entered the report as a single malformed 'majority maker node'.
- SOSreport pcs_config contains avoid constraints for NON-SAPHana
  resources first (rsc_ip_SLAVE1 avoiding removed ndc3hana* nodes);
  only SAPHana constraints may identify a majority maker.

The parser contract after the fix: majority_maker_node is the single
marker value (live); majority_maker_constraint_node is the first
SAPHana avoid (SOSreport fallback). Never a joined multi-node string.
"""

from pathlib import Path

import yaml

RULES_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "tool"
    / "sap_cluster_checks"
    / "rules"
    / "health_checks"
)

# Live CHK_MAJORITY_MAKER output shape: marker echo, then the raw
# constraint dump (captured shape from the restructured ndc cluster)
LIVE_RESTRUCTURED = """=== CLUSTER_NODES ===
1 ndc1hana01 member
2 ndc1hana02 member
3 ndc1hana03 member
4 ndc2hana01 member
5 ndc2hana02 member
=== MAJORITY_MAKER ===
majority_maker_node=ndc1hana03
detection_method=location_constraint
=== HANA_PACKAGES ===
sap-hana-ha-2.3.0-1.el9.x86_64
=== LOCATION_CONSTRAINTS ===
  resource pattern 'rsc_SAPHana*' avoids node 'ndc2hana03' with score INFINITY
  resource pattern 'rsc_SAPHana*' avoids node 'ndc1hana03' with score INFINITY
  resource 'rsc_SAPHanaTopology_RH1_10-clone' avoids node 'ndc1hana03' with score INFINITY
"""

# SOSreport pcs_config shape: non-SAPHana avoids come first and must
# never be picked up (ndc3hana* nodes no longer exist in the cluster)
SOS_PCS_CONFIG = """Location Constraints:
  resource 'rsc_ip_SLAVE1' avoids node 'ndc3hana01' with score INFINITY
  resource 'rsc_ip_SLAVE1' avoids node 'ndc3hana02' with score INFINITY
  resource pattern 'rsc_SAPHana*' avoids node 'ndc2hana03' with score INFINITY
  resource pattern 'rsc_SAPHana*' avoids node 'ndc1hana03' with score INFINITY
Colocation Constraints:
"""

# Classic single-majority-maker shape (dc3mm, pattern constraint)
SOS_CLASSIC_MM = """Location Constraints:
  resource pattern '.*SAPHana.*' avoids node 'dc3mm' with score INFINITY
    resource-discovery=never
"""


def _parser_config(rule_file):
    with open(RULES_DIR / rule_file) as f:
        return yaml.safe_load(f)["parser"]


def _parse(rule_file, output):
    from tool.sap_cluster_checks.rules.engine import RulesEngine

    return RulesEngine()._parse_output(output, _parser_config(rule_file))


def test_live_marker_is_single_value():
    parsed = _parse("CHK_MAJORITY_MAKER.yaml", LIVE_RESTRUCTURED)
    assert parsed["majority_maker_node"] == "ndc1hana03", (
        "the echoed marker must win as a single value; the constraint "
        "dump below it must not be joined into a comma string"
    )


def test_live_constraint_fallback_matches_marker_source():
    parsed = _parse("CHK_MAJORITY_MAKER.yaml", LIVE_RESTRUCTURED)
    assert parsed.get("majority_maker_constraint_node") in (None, "ndc2hana03")


def test_sos_fallback_ignores_non_saphana_avoids():
    parsed = _parse("CHK_MAJORITY_MAKER.yaml", SOS_PCS_CONFIG)
    node = parsed.get("majority_maker_constraint_node")
    assert node is None or node in ("ndc2hana03", "ndc1hana03"), (
        "rsc_ip_SLAVE1 avoiding removed ndc3hana* nodes must never identify a majority maker"
    )


def test_sos_classic_single_majority_maker():
    parsed = _parse("CHK_MAJORITY_MAKER.yaml", SOS_CLASSIC_MM)
    assert parsed.get("majority_maker_constraint_node") == "dc3mm"


def test_cluster_type_rule_same_contract():
    """CHK_CLUSTER_TYPE carries the same parser patterns - same contract."""
    parsed = _parse("CHK_CLUSTER_TYPE.yaml", LIVE_RESTRUCTURED)
    assert parsed["majority_maker_node"] == "ndc1hana03"


# crm_mon -1 -A -n -r output shape (with stopped clones listed): the
# HANA_RESOURCES fallback must surface Controller/Topology clones -
# plain 'crm_mon -1' omits stopped clones entirely, which made the
# topology detection report 'Unknown' on the restructured ndc cluster
# (2026-12-09). The live_cmd now falls back to 'crm_mon -1 -A -n -r'
# (the same form sosreports capture) after pcs resource status/show.
CRM_MON_WITH_STOPPED_CLONES = """=== NODES ===
5
=== HANA_RESOURCES ===
  * Clone Set: rsc_SAPHanaTopology_RH1_10-clone [rsc_SAPHanaTopology_RH1_10]:
    * Stopped: [ ndc1hana01 ndc1hana02 ndc1hana03 ndc2hana01 ndc2hana02 ]
  * Clone Set: rsc_SAPHanaFilesystem_RH1_10-clone [rsc_SAPHanaFilesystem_RH1_10]:
    * Started: [ ndc1hana01 ndc1hana02 ndc2hana01 ndc2hana02 ]
  * Clone Set: rsc_SAPHanaController_RH1_10-clone [rsc_SAPHanaController_RH1_10] (promotable):
    * Stopped: [ ndc1hana01 ndc1hana02 ndc1hana03 ndc2hana01 ndc2hana02 ]
=== CLONE_MAX ===
    clone-max=4
"""


def test_cluster_type_detects_resources_with_stopped_clones():
    parsed = _parse("CHK_CLUSTER_TYPE.yaml", CRM_MON_WITH_STOPPED_CLONES)
    assert parsed.get("saphana_controller"), (
        "stopped SAPHanaController clones must count as HANA resources"
    )
    assert parsed.get("saphana_topology"), (
        "stopped SAPHanaTopology clones must count as HANA resources"
    )
    assert parsed.get("clone_max") == "4"


# glob_topology CIB attribute (finding 23): the SAPHanaTopology RA sets
# hana_<sid>_glob_topology=ScaleOut in the CIB - independent of node
# states, so it corrects the landscape when all secondaries are in
# standby and hdbnsutil under-reports the topology.
CT_WITH_GLOB_TOPOLOGY = """=== NODES ===
5
=== HANA_RESOURCES ===
=== CLONE_MAX ===
=== MAJORITY_MAKER ===
none
=== SR_TOPOLOGY_ATTR ===
sr_topology_attr=ScaleOut
=== HDBNSUTIL_SR_STATE ===
no_sidadm_user
"""


def test_glob_topology_attr_resolves_unknown_landscape():
    parsed = _parse("CHK_CLUSTER_TYPE.yaml", CT_WITH_GLOB_TOPOLOGY)
    assert parsed.get("sr_topology_attr") == "ScaleOut"


def test_glob_topology_marker_absent_parses_none():
    parsed = _parse("CHK_CLUSTER_TYPE.yaml", LIVE_RESTRUCTURED)
    assert parsed.get("sr_topology_attr") is None
