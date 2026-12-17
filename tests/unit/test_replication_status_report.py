"""HANA System Replication status in the report (user decisions 2026-12-17).

- The replication status must be visible: it is stored in the analysis
  YAML (the single source of the PDF and of --show-config).
- Source hierarchy: the database's own answer (CHK_HANA_SR_DETAIL /
  hdbnsutil) first; without it, the HA/DR hook's srHook attributes in the
  CIB - the cluster's view, which may lag the database, labeled as such.
- Values no source determined read 'not determinable' (sosreports may
  lack the HANA data) - never hidden, never guessed.
"""

import shutil
import subprocess

import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock

from sap_cluster_checks.lib.hana_status import (
    cib_sr_hook_summary,
    cib_sr_topology,
    parse_cib_sr_hooks,
    replication_status_from_results,
)
from sap_cluster_checks.report import sections as S

# Shapes as captured in the real s4_doc_clus sosreport (crm_report cib.xml)
CIB_XML = """
<crm_config><cluster_property_set id="SAPHanaSR">
  <nvpair id="a" name="hana_s4d_site_srHook_DC1" value="PRIM"/>
  <nvpair id="b" name="hana_s4d_site_srHook_DC2" value="SOK"/>
</cluster_property_set></crm_config>
<nodes>
  <node id="1" uname="s4hana12"><instance_attributes id="n1">
    <nvpair id="c" name="hana_s4d_vhost" value="s4hana12"/>
    <nvpair id="d" name="hana_s4d_site" value="DC1"/>
  </instance_attributes></node>
  <node id="2" uname="s4hana13"><instance_attributes id="n2">
    <nvpair id="e" name="hana_s4d_site" value="DC2"/>
    <nvpair id="f" name="hana_s4d_srmode" value="sync"/>
  </instance_attributes></node>
</nodes>
"""


class TestCibParsers:
    def test_sr_hooks_from_cib_xml(self):
        assert parse_cib_sr_hooks(CIB_XML) == {"DC1": "PRIM", "DC2": "SOK"}

    def test_sr_hooks_from_pcs_and_crm_mon_text(self):
        text = "hana_rh1_site_srHook_SITE2: SFAIL\nhana_rh1_site_srHook_SITE1=PRIM\n"
        assert parse_cib_sr_hooks(text) == {"SITE2": "SFAIL", "SITE1": "PRIM"}

    def test_summary(self):
        assert cib_sr_hook_summary({"DC1": "PRIM", "DC2": "SOK"}) == "SOK"
        assert cib_sr_hook_summary({"DC1": "PRIM", "DC2": "SFAIL"}) == "SFAIL"
        assert cib_sr_hook_summary({"DC1": "PRIM"}) is None, "primary-only is no SR status"
        assert cib_sr_hook_summary({}) is None

    def test_topology_from_node_attributes_and_hooks(self):
        topo = cib_sr_topology(CIB_XML, parse_cib_sr_hooks(CIB_XML))
        assert topo["mapping"] == "DC1 -> DC2"
        by_name = {s["name"]: s for s in topo["sites"]}
        assert by_name["DC1"]["role"] == "primary" and by_name["DC1"]["hosts"] == ["s4hana12"]
        assert by_name["DC2"]["role"] == "secondary"
        assert by_name["DC2"]["replication_mode"] == "sync"

    def test_topology_without_site_attributes_is_none(self):
        assert cib_sr_topology("<nodes></nodes>", {}) is None


class TestReplicationStatusFromResults:
    def _r(self, node, parsed):
        return SimpleNamespace(check_id="CHK_HANA_SR_DETAIL", node=node, details={"parsed": parsed})

    def test_primary_status_and_secondary_mode(self):
        status = replication_status_from_results(
            [
                self._r("hana-04", {"sr_secondary_mode": "sync", "replication_mode": "sync"}),
                self._r("hana-03", {"sr_overall_status": "active"}),
            ]
        )
        assert status["overall_status"] == "ACTIVE"
        assert status["status_node"] == "hana-03"
        assert status["secondary_modes"] == {"hana-04": "SYNC"}
        assert status["replication_mode"] == "sync"

    def test_nothing_verified_is_none(self):
        status = replication_status_from_results([])
        assert status["overall_status"] is None
        assert status["replication_mode"] is None


class TestReplicationOverview:
    def test_database_source_wins(self):
        info = {
            "replication_mode": "sync",
            "operation_mode": "logreplay",
            "hana_db_status": {
                "sr_source": "hdbnsutil -sr_state",
                "sr_topology": {
                    "mapping": "SITE1 -> SITE2",
                    "sites": [
                        {
                            "name": "SITE1",
                            "role": "primary",
                            "op_mode": "primary",
                            "hosts": ["hana-03"],
                        },
                        {
                            "name": "SITE2",
                            "role": "secondary",
                            "replication_mode": "sync",
                            "op_mode": "logreplay",
                            "hosts": ["hana-04"],
                        },
                    ],
                },
                "replication_status": {
                    "overall_status": "ACTIVE",
                    "status_node": "hana-03",
                    "cib_status": "SFAIL",
                },
            },
        }
        o = S.replication_overview(info)
        assert o["overall_status"] == "ACTIVE (primary hana-03)", "the DB answer wins over CIB"
        assert o["mapping"] == "SITE1 -> SITE2"
        assert o["source"] == "hdbnsutil -sr_state"
        assert o["sites"][1]["replication_mode"] == "sync"
        assert o["sites"][1]["op_mode"] == "logreplay"

    def test_cib_fallback_is_labeled_as_cluster_view(self):
        hooks = parse_cib_sr_hooks(CIB_XML)
        info = {
            "hana_db_status": {
                "replication_status": {
                    "overall_status": None,
                    "cib_sr_hook": hooks,
                    "cib_status": cib_sr_hook_summary(hooks),
                    "cib_topology": cib_sr_topology(CIB_XML, hooks),
                    "cib_source": "CIB srHook attributes (sosreport s4hana12)",
                }
            }
        }
        o = S.replication_overview(info)
        assert o["overall_status"].startswith("SOK (cluster view: CIB srHook")
        assert "may lag the database" in o["overall_status"]
        assert o["mapping"] == "DC1 -> DC2 (cluster view: CIB attributes)"
        assert o["source"] == "CIB srHook attributes (sosreport s4hana12)"
        assert S.node_role_label("s4hana12", info) == "(Primary Site)"
        assert S.node_role_label("s4hana13", info) == "(Secondary Site)"

    def test_no_data_reads_not_determinable(self):
        o = S.replication_overview({"hana_db_status": {}})
        for key in ("overall_status", "mapping", "replication_mode", "operation_mode", "source"):
            assert o[key] == S.NOT_DETERMINABLE, key
        assert o["sites"] == []


def _drawn(pdf):
    parts = []
    for call in pdf.mock_calls:
        for arg in list(call.args) + list(call.kwargs.values()):
            if isinstance(arg, str):
                parts.append(arg)
            elif isinstance(arg, dict):
                parts.extend(f"{k}: {v}" for k, v in arg.items())
    return "\n".join(parts)


class TestPdfSection:
    def test_section_renders_not_determinable_instead_of_hiding(self):
        """A HANA cluster whose DB probe never ran (sosreport analysis)
        still gets the section - 'not determinable', not 'Database
        Running: No' and not a missing section."""
        pdf = MagicMock()
        pdf.get_y.return_value = 10
        S._render_hana_db_status(pdf, {"hana_db_status": {"replication_status": {}}})
        out = _drawn(pdf)
        assert "System Replication" in out
        assert "Database Running: not determinable" in out
        assert "Managed by Cluster: not determinable" in out
        assert "Replication Status: not determinable" in out
        assert "Per-site replication data: not determinable" in out
        assert "Database Running: No" not in out

    def test_site_table_has_both_mode_columns(self):
        pdf = MagicMock()
        pdf.get_y.return_value = 10
        S._render_hana_db_status(
            pdf,
            {
                "hana_db_status": {
                    "db_running": True,
                    "hana_managed": True,
                    "running_nodes": ["hana-03"],
                    "sr_topology": {
                        "mapping": "SITE1 -> SITE2",
                        "sites": [
                            {
                                "name": "SITE2",
                                "role": "secondary",
                                "replication_mode": "sync",
                                "op_mode": "logreplay",
                                "hosts": ["hana-04"],
                            },
                        ],
                    },
                }
            },
        )
        out = _drawn(pdf)
        assert "Replication Mode" in out and "Operation Mode" in out
        assert "sync" in out and "logreplay" in out


class TestC27PageHeaderAnalysisDate:
    def test_header_shows_the_analysis_date(self):
        """C27 (follow-up review): the page header showed the RENDER
        date while the body showed the analysis date - a re-rendered
        PDF contradicted itself. The header uses the same derivation
        (compact format for its narrow cell)."""
        from sap_cluster_checks.report.sections import analysis_date_label

        info = {"timestamp": "2026-10-05T14:30:00"}
        assert analysis_date_label(info, fmt="%Y-%m-%d %H:%M") == "2026-10-05 14:30", (
            "the header date is the ANALYSIS date, not now()"
        )

    def test_header_falls_back_on_garbage_timestamp(self):
        from datetime import datetime

        from sap_cluster_checks.report.sections import analysis_date_label

        label = analysis_date_label(
            {"timestamp": "not-a-date"},
            now=lambda: datetime(2026, 12, 17, 12, 0),
            fmt="%Y-%m-%d %H:%M",
        )
        assert label == "2026-12-17 12:00", "a garbage timestamp falls back to now"


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="poppler pdftotext not installed")
class TestC27PdfHeaderEndToEnd:
    def test_rendered_pdf_header_carries_the_analysis_date(self, tmp_path):
        """C27 end to end, through the single PDF path: render a saved
        analysis YAML whose timestamp is months old and read the PDF
        text back - the page header must carry the ANALYSIS date, not
        the render date."""
        pytest.importorskip("fpdf")
        from sap_cluster_checks.report_generator import generate_report_from_yaml

        yaml_file = tmp_path / "20261005_143000_old_cluster_hc_deadbeef.yaml"
        yaml_file.write_text(
            "version: '2.0'\n"
            "timestamp: '2026-10-05T14:30:00'\n"
            "cluster_name: old_cluster\n"
            "cluster_id: old_cluster-deadbeef\n"
            "nodes: [n1]\n"
            "results: []\n"
            "summary: {total: 0, passed: 0, failed: 0, skipped: 0, errors: 0,"
            " critical_count: 0, warning_count: 0}\n"
        )
        out = generate_report_from_yaml(str(yaml_file))
        text = subprocess.run(
            ["pdftotext", "-layout", out, "-"], capture_output=True, text=True, check=True
        ).stdout
        assert "2026-10-05 14:30" in text, (
            "the page header must show the analysis date (compact format)"
        )
        assert "old_cluster" in text
