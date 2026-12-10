"""Tests for parse_sr_topology (pure extraction from HanaStatusMixin).

Fixtures are real captured 'hdbnsutil -sr_state' output from the ndc
RHEL 10 scale-out cluster (three nodes per site, DC1 -> DC2).
"""

from sap_cluster_checks.lib.hana_status import parse_sr_topology

# Captured from ndc1hana01 during the Stage 8 consolidation validation
# (consolidation_proofs/stage8-ndc-scaleout.yaml, hana_db_status.sr_info)
NDC_SCALEOUT_SR_STATE = """System Replication State
~~~~~~~~~~~~~~~~~~~~~~~~

online: true

mode: primary
operation mode: primary
site id: 1
site name: DC1

is source system: true
is secondary/consumer system: false
has secondaries/consumers attached: true
is a takeover active: false
is primary suspended: false

Host Mappings:
~~~~~~~~~~~~~~

ndc1hana01 -> [DC2] ndc2hana01
ndc1hana01 -> [DC1] ndc1hana01

ndc1hana03 -> [DC2] ndc2hana03
ndc1hana03 -> [DC1] ndc1hana01

ndc1hana02 -> [DC2] ndc2hana02
ndc1hana02 -> [DC1] ndc1hana02


Site Mappings:
~~~~~~~~~~~~~~
DC1 (primary/primary)
    |---DC2 (syncmem/logreplay_readaccess)

Tier of DC1: 1
Tier of DC2: 2

Replication mode of DC1: primary
Replication mode of DC2: syncmem

Operation mode of DC1: primary
Operation mode of DC2: logreplay_readaccess

Mapping: DC1 -> DC2
"""


def test_ndc_scaleout_mapping():
    topology = parse_sr_topology(NDC_SCALEOUT_SR_STATE)
    assert topology is not None
    assert topology["mapping"] == "DC1 -> DC2"


def test_ndc_scaleout_sites_ordered_by_tier():
    topology = parse_sr_topology(NDC_SCALEOUT_SR_STATE)
    names = [s["name"] for s in topology["sites"]]
    assert names == ["DC1", "DC2"]  # tier 1 (primary) first


def test_ndc_scaleout_primary_site():
    dc1 = parse_sr_topology(NDC_SCALEOUT_SR_STATE)["sites"][0]
    assert dc1["role"] == "primary"
    assert dc1["op_mode"] == "primary"
    assert dc1["tier"] == 1


def test_ndc_scaleout_secondary_site():
    dc2 = parse_sr_topology(NDC_SCALEOUT_SR_STATE)["sites"][1]
    assert dc2["role"] == "syncmem"
    assert dc2["op_mode"] == "logreplay_readaccess"
    assert dc2["tier"] == 2
    assert set(dc2["hosts"]) == {"ndc2hana01", "ndc2hana03", "ndc2hana02"}


def test_multi_target_mapping_lines_join():
    output = NDC_SCALEOUT_SR_STATE.replace(
        "Mapping: DC1 -> DC2", "Mapping: DC1 -> DC2\nMapping: DC1 -> DC3"
    )
    topology = parse_sr_topology(output)
    assert topology["mapping"] == "DC1 -> DC2, DC1 -> DC3"


def test_unparseable_output_returns_none():
    assert parse_sr_topology("some unrelated output\nwithout sr fields") is None
    assert parse_sr_topology("") is None


def test_site_without_mode_defaults():
    output = "Host Mappings:\nh1 -> [SITEA] h2\nTier of SITEA: 1\nMapping: SITEA -> SITEB\n"
    topology = parse_sr_topology(output)
    site = topology["sites"][0]
    assert site["name"] == "SITEA"
    assert site["role"] == "unknown"  # no Replication mode line
    assert site["tier"] == 1
    assert site["hosts"] == ["h2"]


# --------------------------------------------------------------------------
# _add_maintenance_sr_result (C4 regression, review round 2)
# --------------------------------------------------------------------------


def test_add_maintenance_sr_result_survives_failed_sr_query():
    """When hdbnsutil -sr_state failed on every node, sr_info stays
    None; slicing it raised TypeError and aborted the SAP phase
    instead of reporting 'replication info unavailable'."""

    from sap_cluster_checks.lib.hana_status import HanaStatusMixin
    from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity

    host = HanaStatusMixin()
    host._hana_db_status = {"sr_info": None}  # query failed
    host._hana_resource_state = "unmanaged"
    host.check_results = [
        CheckResult(
            check_id="CHK_HANA_SR_STATUS",
            description="d",
            status=CheckStatus.SKIPPED,
            severity=Severity.WARNING,
            message="HANA resource is unmanaged",
        )
    ]

    host._add_maintenance_sr_result("hana-03")  # must not raise

    results = [r for r in host.check_results if r.check_id == "CHK_HANA_SR_STATUS"]
    assert len(results) == 1
    assert results[0].status == CheckStatus.PASSED
    assert results[0].details["sr_state_output"] == ""
    assert results[0].details["maintenance_mode"] is True
