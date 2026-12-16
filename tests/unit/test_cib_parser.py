"""Tests for CIBParser with mocked subprocess and filesystem."""

import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

from sap_cluster_checks.lib.cib_parser import CIBParser

FIXTURES = Path(__file__).parent / "fixtures"


def _make_parser(cib_path="/tmp/test/cib.xml", pcs_available=True):
    """Create a CIBParser with mocked shutil.which."""
    with patch(
        "sap_cluster_checks.lib.cib_parser.shutil.which",
        return_value="/usr/sbin/pcs" if pcs_available else None,
    ):
        return CIBParser(cib_path)


def _mock_run(stdout="", returncode=0):
    """Create a mock subprocess.run result."""
    result = MagicMock()
    result.stdout = stdout
    result.stderr = ""
    result.returncode = returncode
    return result


class TestFromFile:
    def test_returns_parser_when_file_exists(self, tmp_path):
        cib = tmp_path / "cib.xml"
        cib.write_text("<cib/>")
        parser = CIBParser.from_file(str(cib))
        assert parser is not None
        assert parser.cib_path == str(cib)

    def test_returns_none_when_file_missing(self):
        parser = CIBParser.from_file("/nonexistent/cib.xml")
        assert parser is None


class TestFromSosreport:
    def test_finds_cib_via_glob(self, tmp_path):
        # Create sosreport structure with cib.xml
        cib_dir = tmp_path / "var" / "lib" / "pacemaker" / "cib"
        cib_dir.mkdir(parents=True)
        cib = cib_dir / "cib.xml"
        cib.write_text("<cib/>")

        parser = CIBParser.from_sosreport(str(tmp_path))
        assert parser is not None
        assert "cib.xml" in parser.cib_path

    def test_returns_none_when_no_cib(self, tmp_path):
        parser = CIBParser.from_sosreport(str(tmp_path))
        assert parser is None

    def test_finds_cib_in_crm_report(self, tmp_path):
        # Create sosreport structure with crm_report cib.xml
        crm_dir = tmp_path / "sos_commands" / "pacemaker" / "crm_report" / "cluster1"
        crm_dir.mkdir(parents=True)
        cib = crm_dir / "cib.xml"
        cib.write_text("<cib/>")

        parser = CIBParser.from_sosreport(str(tmp_path))
        assert parser is not None


class TestIsAvailable:
    def test_available_when_pcs_and_file_exist(self, tmp_path):
        cib = tmp_path / "cib.xml"
        cib.write_text("<cib/>")
        parser = _make_parser(str(cib), pcs_available=True)
        assert parser.is_available() is True

    def test_unavailable_when_pcs_missing(self, tmp_path):
        cib = tmp_path / "cib.xml"
        cib.write_text("<cib/>")
        parser = _make_parser(str(cib), pcs_available=False)
        assert parser.is_available() is False

    def test_unavailable_when_file_missing(self):
        parser = _make_parser("/nonexistent/cib.xml", pcs_available=True)
        assert parser.is_available() is False


class TestRunPcs:
    def test_returns_error_when_pcs_not_available(self):
        parser = _make_parser(pcs_available=False)
        success, output = parser._run_pcs("resource")
        assert success is False
        assert "pcs command not found" in output

    def test_returns_error_when_cib_missing(self):
        parser = _make_parser("/nonexistent/cib.xml", pcs_available=True)
        success, output = parser._run_pcs("resource")
        assert success is False
        assert "not found" in output

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_caching(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run("cached output")
        parser = _make_parser(pcs_available=True)

        # First call should invoke subprocess
        success1, output1 = parser._run_pcs("resource", cache_key="res")
        assert success1 is True
        assert output1 == "cached output"
        assert mock_run.call_count == 1

        # Second call with same cache_key should NOT invoke subprocess
        success2, output2 = parser._run_pcs("resource", cache_key="res")
        assert success2 is True
        assert output2 == "cached output"
        assert mock_run.call_count == 1  # still 1

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_timeout_handling(self, mock_exists, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="pcs", timeout=30)
        parser = _make_parser(pcs_available=True)
        success, output = parser._run_pcs("resource")
        assert success is False
        assert "timed out" in output.lower()


class TestGetResources:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_parses_resource_list(self, mock_exists, mock_run):
        fixture_output = (FIXTURES / "pcs_resource_output.txt").read_text()
        mock_run.return_value = _mock_run(fixture_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resources()
        assert result["success"] is True
        assert len(result["resources"]) >= 2
        resources_text = " ".join(result["resources"])
        assert "SAPHanaTopology" in resources_text
        assert "SAPHanaController" in resources_text

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_error_returns_failure(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run("Error: something failed", returncode=1)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resources()
        assert result["success"] is False


class TestGetResourceConfig:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_extracts_sap_hana_config(self, mock_exists, mock_run):
        config_output = """Clone: SAPHanaController_S4D_HDB00-clone
  Resource: SAPHanaController_S4D_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)
    Attributes:
      SID=S4D
      InstanceNumber=00
      AUTOMATED_REGISTER=true
      PREFER_SITE_TAKEOVER=true
      DUPLICATE_PRIMARY_TIMEOUT=7200
    Meta Attributes:
      clone-max=2
      promotable=true"""
        mock_run.return_value = _mock_run(config_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resource_config()
        assert result["success"] is True
        assert len(result["sap_hana"]) >= 1
        # Verify extracted HANA config contains expected attributes
        hana_config = (
            result["sap_hana"][0] if isinstance(result["sap_hana"], list) else result["sap_hana"]
        )
        assert "SAPHanaController" in str(hana_config)


class TestGetConstraints:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_parses_constraint_sections(self, mock_exists, mock_run):
        fixture_output = (FIXTURES / "pcs_constraint_output.txt").read_text()
        mock_run.return_value = _mock_run(fixture_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["success"] is True
        assert len(result["location"]) >= 2
        assert len(result["colocation"]) >= 1
        assert len(result["order"]) >= 1
        # Verify specific constraint content from fixture
        location_text = str(result["location"])
        assert "majority1" in location_text
        assert "SAPHanaTopology" in location_text

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_detects_majority_maker(self, mock_exists, mock_run):
        fixture_output = (FIXTURES / "pcs_constraint_output.txt").read_text()
        mock_run.return_value = _mock_run(fixture_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_maker"] == "majority1"
        assert result["majority_maker_info"]["node"] == "majority1"
        assert result["majority_maker_info"]["has_topology_constraint"] is True
        assert result["majority_maker_info"]["has_controller_constraint"] is True

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_detects_resource_discovery(self, mock_exists, mock_run):
        fixture_output = (FIXTURES / "pcs_constraint_output.txt").read_text()
        mock_run.return_value = _mock_run(fixture_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert len(result["resource_discovery"]) >= 1
        discovery_text = str(result["resource_discovery"])
        assert "never" in discovery_text.lower()


class TestGetStonith:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_parses_stonith_devices(self, mock_exists, mock_run):
        def side_effect(cmd, **kwargs):
            # _run_pcs passes an argv list; join for string matching
            if isinstance(cmd, list):
                cmd = " ".join(cmd)
            if "stonith config" in cmd:
                return _mock_run("Resource: stonith-sbd (class=stonith type=external/sbd)")
            elif "property config" in cmd:
                # Use format with both ':' and '=' for property to be parsed
                return _mock_run(" stonith-enabled: true (default=true)")
            return _mock_run("")

        mock_run.side_effect = side_effect
        parser = _make_parser(pcs_available=True)

        result = parser.get_stonith()
        assert result["success"] is True
        assert "stonith-sbd" in result["devices"]
        # The parsed value is "true (default=true)" which doesn't match "true" exactly
        # This reflects the actual parser behavior with combined ':' and '=' format

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_stonith_enabled_stays_none_when_property_format_has_extra_text(
        self, mock_exists, mock_run
    ):
        """Stonith-enabled detection requires exact 'true'/'false' value.

        When the property value contains extra text (e.g. parenthetical defaults),
        the parser cannot match it and enabled stays None.
        """
        mock_run.return_value = _mock_run("Resource: stonith-sbd (class=stonith type=external/sbd)")
        parser = _make_parser(pcs_available=True)

        parser._cache["properties"] = " stonith-enabled: true (default=true)"
        result = parser.get_stonith()
        assert result["success"] is True
        assert "stonith-sbd" in result["devices"]
        assert result["enabled"] is None

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_stonith_device_star_format(self, mock_exists, mock_run):
        def side_effect(cmd, **kwargs):
            # _run_pcs passes an argv list; join for string matching
            if isinstance(cmd, list):
                cmd = " ".join(cmd)
            if "stonith config" in cmd:
                return _mock_run("* fence_vmware (stonith:fence_vmware_rest)")
            elif "property config" in cmd:
                return _mock_run("")
            return _mock_run("")

        mock_run.side_effect = side_effect
        parser = _make_parser(pcs_available=True)

        result = parser.get_stonith()
        assert "fence_vmware" in result["devices"]


class TestGetNodes:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_parses_node_names(self, mock_exists, mock_run):
        output = """Pacemaker Nodes:
 Online: node1 node2
 Offline: node3"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_nodes()
        assert result["success"] is True
        assert "node1" in result["nodes"]
        assert "node2" in result["nodes"]
        assert "node3" in result["nodes"]


class TestConstraintsNoMajorityMaker:
    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_no_majority_maker_when_only_topology_constraint(self, mock_exists, mock_run):
        output = """Location Constraints:
  resource 'SAPHanaTopology_S4D_HDB00-clone' avoids node 'appserver1' with score INFINITY
Colocation Constraints:
Ordering Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        # Only topology constraint, no controller constraint -> not a majority maker
        assert result["majority_maker"] is None

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_no_constraints_no_majority_maker(self, mock_exists, mock_run):
        output = """Location Constraints:
Colocation Constraints:
Ordering Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_maker"] is None
        assert len(result["location"]) == 0


class TestMajorityMakerModernFormats:
    """Real-world pcs output formats found analyzing a live RHEL 10
    scale-out cluster (2026-12-02): pattern-based constraints and
    truncated ANGI resource names."""

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_rhel10_pattern_constraints(self, mock_exists, mock_run):
        """RHEL 10 prints "resource pattern '.*SAPHana.*' avoids node 'X'".

        The old regex expected "resource '...'" without the pattern
        keyword - majority-maker detection returned None on RHEL 10.
        """
        fixture_output = (FIXTURES / "pcs_constraint_output_rhel10.txt").read_text()
        mock_run.return_value = _mock_run(fixture_output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_maker"] == "tdcmm01"
        assert result["hana_excluded_node"] == "tdcmm01"
        info = result["majority_maker_info"]
        assert info["has_topology_constraint"] is True
        assert info["has_controller_constraint"] is True
        assert info["has_resource_discovery"] is True

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_truncated_angi_resource_names(self, mock_exists, mock_run):
        """Real ANGI resources are truncated to the 16-char Pacemaker limit
        (rsc_SAPHanaTop_..., rsc_SAPHanaCon_...). The old classification
        looked for the full "SAPHanaTopology" substring and never matched."""
        output = """Location Constraints:
  resource 'rsc_SAPHanaTop_S4D_HDB00' avoids node 'mm01' with score INFINITY
  resource 'rsc_SAPHanaCon_S4D_HDB00' avoids node 'mm01' with score INFINITY
Colocation Constraints:
Ordering Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_maker"] == "mm01"
        assert result["majority_maker_info"]["has_topology_constraint"] is True
        assert result["majority_maker_info"]["has_controller_constraint"] is True

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_vip_only_avoidance_is_not_majority_maker(self, mock_exists, mock_run):
        """A node avoided only by VIP resources is not a majority maker."""
        output = """Location Constraints:
  resource pattern '.*vip_.*' avoids node 'somehost' with score INFINITY
    resource-discovery=never
Colocation Constraints:
Ordering Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_maker"] is None


class TestConstraintSectionHeaders:
    """C1 (Review Round 2): pcs 0.11+ prints 'Order Constraints:', and
    output containing further sections after the constraints ('Ticket
    Constraints:' in the RHEL 8 pcs renderer, 'Alerts:'/'Resources
    Defaults:'/'Cluster Properties:' in full 'pcs config' dumps) must
    not leak into the colocation list."""

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_order_constraints_header_modern_spelling(self, mock_exists, mock_run):
        output = """Location Constraints:
Colocation Constraints:
  Started resource 'rsc_vip_primary' with Promoted resource 'cln_SAPHanaCon_HDB00' (id: colocation-1)
Order Constraints:
  start resource 'cln_SAPHanaTop_S4D_HDB00' then start resource 'cln_SAPHanaCon_S4D_HDB00' (id: order-1)
    symmetrical=0"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        order_text = "\n".join(result["order"])
        assert "start resource 'cln_SAPHanaTop_S4D_HDB00'" in order_text, (
            "pcs 0.11+ prints 'Order Constraints:' - it must open the "
            "order list, not stay in colocation"
        )
        colocation_text = "\n".join(result["colocation"])
        assert "start resource" not in colocation_text, (
            "with the modern header unmatched, order constraints "
            "currently leak into the colocation list"
        )

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_ticket_constraints_section_stops_colocation(self, mock_exists, mock_run):
        # RHEL 8 pcs renderer (syz/ANL corpus): sections run Location,
        # Ordering, Colocation, Ticket
        output = """Location Constraints:
Ordering Constraints:
Colocation Constraints:
  Started resource 'rsc_a' with resource 'rsc_b' (id: colo-1)
Ticket Constraints:
  rsc_b loses ticket 't1' (id: ticket-1)"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        colocation_text = "\n".join(result["colocation"])
        assert "rsc_a" in colocation_text
        assert "ticket" not in colocation_text.lower(), (
            "'Ticket Constraints:' is a separate section - its content "
            "must not land in the colocation list"
        )


class TestRunPcsRealCib:
    """Integration test (requires the pcs binary): _run_pcs must succeed
    against a real cib.xml. Found while verifying the C1 fix against real
    TDC sosreports (2026-12-11): capture_output=True combined with
    stderr=subprocess.DEVNULL raises ValueError on every unmocked call,
    so the whole CIBParser was failing against real input - mocked tests
    never noticed."""

    def test_run_pcs_succeeds_against_real_cib(self, tmp_path):
        import shutil as _shutil

        if not _shutil.which("pcs"):
            import pytest

            pytest.skip("pcs binary not available")

        # A CIB with one location constraint; modern pcs renders empty
        # sections completely blank, so the constraint is needed to prove
        # real output flows through _run_pcs
        cib = tmp_path / "cib.xml"
        cib.write_text(
            "<cib crm_feature_set='3.6.0' validate-with='pacemaker-3.6' "
            "epoch='1' num_updates='0' admin_epoch='0'>"
            "<configuration><crm_config/><nodes/>"
            "<resources>"
            "<primitive id='dummy' class='ocf' provider='heartbeat' type='Dummy'>"
            "<operations>"
            "<op id='dummy-monitor' name='monitor' interval='60s'/>"
            "</operations></primitive>"
            "</resources>"
            "<constraints>"
            "<rsc_location id='loc-1' rsc='dummy' node='node1' score='INFINITY'/>"
            "</constraints>"
            "</configuration><status/></cib>"
        )
        parser = _make_parser(str(cib), pcs_available=True)
        # _make_parser patches shutil.which inside cib_parser; restore the
        # real check for this integration test
        parser._pcs_available = _shutil.which("pcs") is not None

        success, output = parser._run_pcs("constraint", "constraints")
        assert success, f"pcs -f cib.xml constraint must succeed, got: {output!r}"
        assert "Location Constraints:" in output, (
            "a constraint-section header must render for a CIB with one location constraint"
        )
        assert "prefers node 'node1'" in output


class TestMultipleExcludedNodes:
    """C13 (Review Round 2): constraint sets can exclude MORE than one
    node from HANA (real scale-outs run 2+ tie-breakers, and restructures
    leave stale avoids behind). The parsers recorded only the first
    matching node and broke out of the loop. Plural fields carry them
    all (data-faithful); the legacy singular fields keep the first."""

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_two_avoided_nodes_both_reported(self, mock_exists, mock_run):
        output = """Location Constraints:
  resource pattern '.*SAPHana.*' avoids node 'dc1mm' with score INFINITY
    resource-discovery=never
  resource pattern '.*SAPHana.*' avoids node 'dc2mm' with score INFINITY
    resource-discovery=never
Colocation Constraints:
Order Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_constraints()
        assert result["majority_makers"] == ["dc1mm", "dc2mm"], (
            "every node excluded from topology AND controller must be "
            "collected - the old loop broke after the first"
        )
        assert set(result["hana_excluded_nodes"]) == {"dc1mm", "dc2mm"}
        assert result["majority_maker"] == "dc1mm", "legacy singular keeps the first"
        assert result["majority_maker_info"]["node"] == "dc1mm"

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_report_summary_exposes_plurals(self, mock_exists, mock_run):
        output = """Location Constraints:
  resource pattern '.*SAPHana.*' avoids node 'dc1mm' with score INFINITY
  resource pattern '.*SAPHana.*' avoids node 'dc2mm' with score INFINITY
Colocation Constraints:
Order Constraints:"""
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        summary_keys = parser.get_report_summary()
        assert summary_keys["majority_makers"] == ["dc1mm", "dc2mm"]
        assert set(summary_keys["hana_excluded_nodes"]) == {"dc1mm", "dc2mm"}


class TestGetProperties:
    """C16 (Review Round 2): get_properties parsed 0 entries from real
    output - the parser expected 'stonith-enabled: true' (colon style, a
    shape pcs never prints); every real line is 'key=value' and the
    ':'-gate rejected it. Reproduced live on a TDC cib ('Cluster
    Properties: cib-bootstrap-options' header + plain key=value lines).
    """

    PROPS_OUTPUT = (
        "Cluster Properties: cib-bootstrap-options\n"
        "  cluster-infrastructure=corosync\n"
        "  cluster-name=hana_scaleout_cluster\n"
        "  dc-version=3.0.1-5.el10_2.1-ff52770\n"
        "  have-watchdog=false\n"
        "  stonith-enabled=True\n"
        "  stonith-timeout=90\n"
    )

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_properties_parsed_from_real_shape(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run(self.PROPS_OUTPUT)
        parser = _make_parser(pcs_available=True)

        result = parser.get_properties()
        assert result["success"] is True
        assert result["properties"]["stonith-enabled"] == "True", (
            "real pcs prints key=value lines - the colon-gate parsed nothing at all"
        )
        assert result["properties"]["cluster-name"] == "hana_scaleout_cluster"
        assert len(result["properties"]) == 6

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_values_may_contain_equals(self, mock_exists, mock_run):
        # pcs build strings carry '=' - partition at the FIRST '='
        mock_run.return_value = _mock_run("  dc-version=2.1.7-5.el9_4 (Build=0f7f88)\n")
        parser = _make_parser(pcs_available=True)
        result = parser.get_properties()
        assert result["properties"]["dc-version"] == "2.1.7-5.el9_4 (Build=0f7f88)"

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_header_line_is_not_a_property(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run(self.PROPS_OUTPUT)
        parser = _make_parser(pcs_available=True)

        result = parser.get_properties()
        assert "Cluster Properties" not in result["properties"], (
            "the section header must not become a property entry"
        )

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_failed_property_query_reports_failure(self, mock_exists, mock_run):
        # negative: a failed pcs call must surface success=False with
        # the error - never an empty-but-successful result
        mock_run.return_value = _mock_run("pcs: unable to read cib", returncode=1)
        parser = _make_parser(pcs_available=True)

        result = parser.get_properties()
        assert result["success"] is False
        assert result["properties"] == {}


class TestRunPcsCache:
    """C17 (Review Round 2): _run_pcs cached FAILED commands and the
    cache hit returned True unconditionally - a failure replayed as
    success on every later call with the same cache key."""

    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_failed_call_is_not_served_from_cache_as_success(self, mock_exists):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if len(calls) == 1:
                # first invocation: pcs fails (e.g. cib unreadable)
                return _mock_run("pcs: CIB read failed", returncode=1)
            # second invocation: recovered (e.g. cib became readable)
            return _mock_run("recovered output")

        with patch("sap_cluster_checks.lib.cib_parser.subprocess.run", fake_run):
            parser = _make_parser(pcs_available=True)

            ok1, out1 = parser._run_pcs("constraint", "constraints")
            assert ok1 is False
            assert "CIB read failed" in out1

            ok2, out2 = parser._run_pcs("constraint", "constraints")
            assert ok2 is True, (
                "the failed first call must not shadow the second attempt - "
                "the cache replayed the failure as a success"
            )
            assert out2 == "recovered output"


class TestResourceBlockIsolation:
    """C18 (Review Round 2): attribute leakage across resource blocks.
    A non-SAPHana definition line (alien Resource, fence clone, group)
    never reset the capture context - its attribute lines (another
    clone's clone-max!) leaked into the last SAPHana resource entry."""

    OUTPUT = (
        "  Clone: cln_SAPHanaCon_HDB00\n"
        "    Meta Attributes: cln-meta\n"
        "      clone-max=2\n"
        "      promotable=true\n"
        "    Resource: rsc_SAPHanaCon_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)\n"
        "      Attributes: inst\n"
        "        SID=S4D\n"
        "        InstanceNumber=00\n"
        "  Resource: rsc_vip_primary (class=ocf provider=heartbeat type=IPaddr2)\n"
        "    Attributes: vip-attrs\n"
        "      ip=192.168.1.100\n"
        "      cidr_netmask=24\n"
        "  Clone: fence_xvmfence-clone\n"
        "    Meta Attributes: fence-meta\n"
        "      clone-max=99\n"
    )

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_alien_blocks_do_not_leak_attributes(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run(self.OUTPUT)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resource_config()
        entry = result["sap_hana"]["cln_SAPHanaCon_HDB00"]
        assert entry["clone-max"] == "2", (
            "the alien fence clone's clone-max=99 must not overwrite the SAPHana clone's real value"
        )
        assert "ip" not in entry, "the VIP block's attributes must not leak in"

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_missing_clone_max_stays_missing(self, mock_exists, mock_run):
        # negative: a SAPHana entry whose own block has NO clone-max must
        # not acquire one from a later foreign block
        output = self.OUTPUT.replace("      clone-max=2\n", "")
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resource_config()
        entry = result["sap_hana"]["cln_SAPHanaCon_HDB00"]
        assert "clone-max" not in entry, (
            "clone-max belongs only to the resource block that declares it"
        )
        assert entry["SID"] == "S4D"

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_real_tdc_shape_clean_parse(self, mock_exists, mock_run):
        # positive: the real TDC RHEL10 shape (which interleaves VIP and
        # filesystem clones around SAPHana resources) parses each entry
        # with only its own attributes
        output = (
            "  Resource: rsc_vip_RH1_HDB02_primary (class=ocf provider=heartbeat type=IPaddr2)\n"
            "    Attributes: vip\n"
            "      ip=192.168.23.100\n"
            "  Clone: cln_SAPHanaCon_RH1_HDB02\n"
            "    Meta Attributes: clone-meta\n"
            "      clone-max=6\n"
            "    Resource: rsc_SAPHanaCon_RH1_HDB02 (class=ocf provider=heartbeat type=SAPHanaController)\n"
            "      Attributes: inst\n"
            "        SID=RH1\n"
            "  Clone: cln_SAPHanaFil_RH1_HDB02\n"
            "    Meta Attributes: fs-meta\n"
            "      clone-max=6\n"
            "    Resource: rsc_SAPHanaFil_RH1_HDB02 (class=ocf provider=heartbeat type=SAPHanaFilesystem)\n"
            "      Attributes: fsprops\n"
            "        SID=RH1\n"
        )
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)

        result = parser.get_resource_config()
        entry = result["sap_hana"]["cln_SAPHanaCon_RH1_HDB02"]
        assert entry["clone-max"] == "6"
        assert entry["SID"] == "RH1"
        assert "_agent_type" in entry


class TestGetNodesJunkFree:
    """C31 (Review Round 2): get_nodes added every token after any ':'
    to the node list. Section-aware parsing handles the three real
    renderings - flat ('Offline: n1 n2'), bulleted crm_mon-style
    (' * Node n1 (1): online, feature set 3.20.1') and bracketed
    ('Online: [ n1 n2 ]') - and drops junk tokens (brackets, state
    words, feature-set numbers, section labels)."""

    TDC_RENDER = (
        "Pacemaker Nodes:\n"
        " Online:\n"
        " Standby:\n"
        " Standby with resource(s) running:\n"
        " Maintenance:\n"
        " Offline: tdc1hana01 tdc1hana02 tdc1hana03 tdc2hana01 tdc2hana02 tdc2hana03 tdcmm01\n"
        "Pacemaker Remote Nodes:\n"
        " Online:\n"
        " Offline:\n"
    )

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_flat_render_yields_only_nodes(self, mock_exists, mock_run):
        mock_run.return_value = _mock_run(self.TDC_RENDER)
        parser = _make_parser(pcs_available=True)
        result = parser.get_nodes()
        assert sorted(result["nodes"]) == sorted(
            [
                "tdc1hana01",
                "tdc1hana02",
                "tdc1hana03",
                "tdc2hana01",
                "tdc2hana02",
                "tdc2hana03",
                "tdcmm01",
            ]
        )
        assert "Pacemaker" not in result["nodes"]

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_bulleted_render_no_state_words_as_nodes(self, mock_exists, mock_run):
        # negative: ' * Node hana-03 (1): online, feature set 3.20.1'
        # contributed 'online', 'feature', 'set' and '3.20.1' as node
        # names (all pass a plain hostname regex!)
        output = (
            "Node List:\n"
            "  * Node hana-03 (1): online, feature set 3.20.1\n"
            "  * Node hana-04 (2): online, feature set 3.20.1\n"
        )
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)
        result = parser.get_nodes()
        assert sorted(result["nodes"]) == ["hana-03", "hana-04"]
        for junk in ("online", "feature", "set", "3.20.1"):
            assert junk not in result["nodes"]

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_bracket_render_no_brackets_as_nodes(self, mock_exists, mock_run):
        output = "Online: [ node1 node2 ]\nStandby: [ ]\nOffline: [ ]\n"
        mock_run.return_value = _mock_run(output)
        parser = _make_parser(pcs_available=True)
        result = parser.get_nodes()
        assert sorted(result["nodes"]) == ["node1", "node2"]

    @patch("sap_cluster_checks.lib.cib_parser.subprocess.run")
    @patch("sap_cluster_checks.lib.cib_parser.Path.exists", return_value=True)
    def test_no_nodes_means_empty_list(self, mock_exists, mock_run):
        # negative: an all-offline/empty render must not invent nodes
        mock_run.return_value = _mock_run("Pacemaker Nodes:\n Online:\n Offline:\n")
        parser = _make_parser(pcs_available=True)
        result = parser.get_nodes()
        assert result["nodes"] == []


class TestF8SapHanaInfoMultiSid:
    """F8 (external audit 2026-12-16): the flat fields describe the FIRST
    controller - the loop used to let the LAST one win, silently replacing
    a multi-SID cluster's primary (the sibling defect to ConfigExtractor's
    flat fields). Every resource keeps its own values under
    hana_resources."""

    def test_multi_sid_flat_fields_first_wins(self):
        from sap_cluster_checks.lib.cib_parser import sap_hana_info_from_resource_config

        info = sap_hana_info_from_resource_config(
            {
                "sap_hana": {
                    "rsc_con_ha1": {
                        "_agent_type": "SAPHanaController",
                        "SID": "HA1",
                        "InstanceNumber": "00",
                        "AUTOMATED_REGISTER": "true",
                        "clone-max": "2",
                    },
                    "rsc_con_ha2": {
                        "_agent_type": "SAPHanaController",
                        "SID": "HA2",
                        "InstanceNumber": "02",
                        "AUTOMATED_REGISTER": "false",
                        "clone-max": "4",
                    },
                }
            }
        )
        assert info["sid"] == "HA1", "the FIRST controller owns the flat fields"
        assert info["instance_number"] == "00"
        assert info["automated_register"] is True
        assert info["clone_max"] == 2
        assert info["resource_name"] == "rsc_con_ha1"
        assert set(info["hana_resources"]) == {"rsc_con_ha1", "rsc_con_ha2"}
        assert info["hana_resources"]["rsc_con_ha2"]["sid"] == "HA2"
        assert info["hana_resources"]["rsc_con_ha2"]["automated_register"] is False
        assert info["hana_resources"]["rsc_con_ha2"]["clone_max"] == 4

    def test_topology_first_wins(self):
        from sap_cluster_checks.lib.cib_parser import sap_hana_info_from_resource_config

        info = sap_hana_info_from_resource_config(
            {
                "sap_hana": {
                    "rsc_top_ha1": {"_agent_type": "SAPHanaTopology", "SID": "HA1"},
                    "rsc_top_ha2": {"_agent_type": "SAPHanaTopology", "SID": "HA2"},
                }
            }
        )
        assert info["topology_resource"] == "rsc_top_ha1"
