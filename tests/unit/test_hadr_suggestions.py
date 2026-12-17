"""HADR fix suggestions (C39, Review Round 2).

The missing-provider-file fix recommended the legacy Scale-Up package
(resource-agents-sap-hana) for legacy SCALE-OUT clusters too - whose
provider files ship in resource-agents-sap-hana-scaleout. Installing
the suggested package would not restore the missing files on RHEL 8/9
scale-out systems.
"""

from sap_cluster_checks.lib.hadr_provider.models import ArchType, Topology
from sap_cluster_checks.lib.hadr_provider.suggestions import (
    generate_fix_for_missing_provider_file,
)


def test_legacy_scale_out_recommends_scaleout_package():
    desc, cmd = generate_fix_for_missing_provider_file(
        "/usr/lib64/sad_oci_ra.so", ArchType.LEGACY, Topology.SCALE_OUT
    )
    assert "resource-agents-sap-hana-scaleout" in desc, (
        "on a legacy Scale-Out cluster the provider files come from the "
        "-scaleout package; suggesting resource-agents-sap-hana leaves "
        "the files missing"
    )
    assert "resource-agents-sap-hana-scaleout" in cmd


def test_legacy_scale_up_recommends_scale_up_package():
    desc, cmd = generate_fix_for_missing_provider_file(
        "/usr/lib64/sad_oci_ra.so", ArchType.LEGACY, Topology.SCALE_UP
    )
    assert "resource-agents-sap-hana-scaleout" not in desc
    assert "resource-agents-sap-hana" in cmd


def test_angi_topology_independent():
    # negative pin: ANGI always recommends sap-hana-ha
    for topo in (Topology.SCALE_UP, Topology.SCALE_OUT):
        desc, cmd = generate_fix_for_missing_provider_file("/x", ArchType.ANGI, topo)
        assert "sap-hana-ha" in cmd


def test_validator_passes_topology_to_suggestion():
    # the validator must hand the expected topology through to the
    # package choice. S-2 (re-review 2026-12-17): behavior test - the
    # source scan could not prove it; a SCALE_OUT cluster with missing
    # provider files must get the -scaleout package (C39), and a
    # SCALE_UP one the plain package.
    from sap_cluster_checks.lib.hadr_provider.config_matrix import get_expected_config
    from sap_cluster_checks.lib.hadr_provider.models import ActualConfig
    from sap_cluster_checks.lib.hadr_provider.validator import HadrValidator

    for topology, pkg in (
        (Topology.SCALE_OUT, "resource-agents-sap-hana-scaleout"),
        # trailing \n = exact package match ('resource-agents-sap-hana'
        # alone would also match the -scaleout name)
        (Topology.SCALE_UP, "resource-agents-sap-hana\n"),
    ):
        expected = get_expected_config(9, topology, ArchType.LEGACY, "s4d")
        actual = ActualConfig(node="na1", sid="s4d", sidadm="s4dadm")
        findings = HadrValidator()._validate_provider_files(actual, expected)
        assert findings, "missing provider files are CRITICAL findings"
        assert all(pkg in f.fix_command for f in findings), (
            f"{topology}: the fix installs the topology-matching package"
        )


class TestCaseInsensitiveGlobalIni:
    """C5 (Review Round 2): HANA global.ini section names and keys are
    case-insensitive (the validator's _ci_get documents that design),
    but the collector's section filter matched 'ha_dr_provider_' with
    startswith() - an admin's [HA_DR_PROVIDER_HANASR] section was
    discarded entirely, and uppercase keys (PROVIDER= ...) never
    matched the validator's lower-case reads."""

    GLOBAL_INI_UPPER = (
        "[HA_DR_PROVIDER_HANASR]\n"
        "PROVIDER = HanaSR\n"
        "PATH = /usr/share/sap-hana-ha/\n"
        "EXECUTION_ORDER = 1\n"
        "[TRACE]\n"
        "HA_DR_HANASR = info\n"
    )

    def test_uppercase_sections_and_keys_are_collected(self):
        from sap_cluster_checks.lib.hadr_provider.collector import _parse_ini_sections

        sections = _parse_ini_sections(self.GLOBAL_INI_UPPER)
        names = [n.lower() for n in sections]
        assert any(n.startswith("ha_dr_provider_") for n in names), (
            "the uppercase [HA_DR_PROVIDER_*] section was discarded - "
            "HANA section names are case-insensitive by design"
        )
        assert "trace" in names, "the uppercase [TRACE] section must parse too"
        hook_name = next(s for s in sections if s.lower().startswith("ha_dr_provider_"))
        hook_section = sections[hook_name]
        assert hook_section.get("provider") == "HanaSR", (
            "keys are documented case-insensitive - PROVIDER must be readable as 'provider'"
        )
        assert hook_section.get("execution_order") == "1"

    def test_lowercase_sections_still_parse(self):
        # regression: the canonical shape keeps working
        from sap_cluster_checks.lib.hadr_provider.collector import _parse_ini_sections

        sections = _parse_ini_sections(
            "[ha_dr_provider_hanasr]\nprovider = HanaSR\nexecution_order = 1\n"
        )
        assert sections["ha_dr_provider_hanasr"]["provider"] == "HanaSR"
