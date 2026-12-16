"""PDF section rendering (improvements plan rev 4, P2 round 2).

report/sections.py sat at 52%: the pure helpers were pinned by earlier
batches, but the render bodies - executive summary verdicts, the
version comparison table, both warning boxes, and the deep cluster
configuration / resources / results / recommendations sections - only
ran for the happy shape in test_report_from_yaml. A FakePDF records
every drawing call, letting each render branch be driven directly; the
end-to-end test then proves the whole pipeline on a rich report.
"""

import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sap_cluster_checks.report import sections as S


@pytest.fixture
def pdf():
    """A recording FakePDF: every drawing call recorded; lenient attrs."""
    p = MagicMock()
    p.get_y.return_value = 10
    yield p
    # p.assert done inline per test


class TestExecutiveSummaryVerdicts:
    """The six verdict branches and their install/maintenance interplay -
    a wrong verdict here misleads the reader before any detail section."""

    def _render(self, pdf, summary, cluster_info=None, install_status=None):
        S._render_executive_summary(
            pdf,
            summary,
            cluster_info or {},
            install_status,
            "clu1",
            ["n1"],
        )
        call_args = pdf.status_badge.call_args[0]
        return call_args[0]

    def test_critical_and_incomplete(self, pdf):
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 3, "failed": 1, "critical_count": 1, "warning_count": 0},
            install_status={"corosync_conf_exists": True, "stonith_configured": None},
        )
        assert verdict == "CRITICAL - INCOMPLETE"

    def test_critical_with_install_complete(self, pdf):
        ok7 = {
            k: True
            for k in (
                "subscription_registered",
                "repos_enabled",
                "packages_installed",
                "pcsd_running",
                "cluster_configured",
                "stonith_configured",
                "hana_resources",
            )
        }
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 3, "failed": 1, "critical_count": 1, "warning_count": 0},
            install_status=ok7,
        )
        assert verdict == "CRITICAL"

    def test_failed_and_incomplete(self, pdf):
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 4, "failed": 1, "critical_count": 0, "warning_count": 0},
            install_status={"corosync_conf_exists": None},
        )
        assert verdict == "FAILED - INCOMPLETE"
        assert "Failed checks and installation incomplete" in str(pdf.cell.call_args_list)

    def test_failed_only_is_needs_attention(self, pdf):
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 4, "failed": 1, "critical_count": 0, "warning_count": 0},
        )
        assert verdict == "NEEDS ATTENTION"

    def test_no_failures_and_unmanaged_hana_is_warning(self, pdf):
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 5, "failed": 0, "critical_count": 0, "warning_count": 0},
            cluster_info={"hana_resource_state": "unmanaged"},
        )
        assert verdict == "WARNING", (
            "a fully passing report on an unmanaged cluster is a warning, "
            "not HEALTHY - the checks passed but Pacemaker is not managing HANA"
        )
        desc_calls = [str(c) for c in pdf.cell.call_args_list]
        assert any("not managed by Pacemaker" in c for c in desc_calls)

    def test_warnings_only(self, pdf):
        # failed == 0, critical == 0, warning findings present: the
        # chain reaches WARNING only past the failed/critical checks
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 2, "failed": 0, "critical_count": 0, "warning_count": 3},
        )
        assert verdict == "WARNING"

    def test_healthy(self, pdf):
        verdict = self._render(
            pdf,
            {"total": 5, "passed": 5, "failed": 0, "critical_count": 0, "warning_count": 0},
        )
        assert verdict == "HEALTHY"


class TestWarnings:
    def test_cluster_not_running_box_live_wording(self, pdf):
        S._render_cluster_not_running_warning(pdf, {"access_method": "ssh"}, cluster_running=False)
        text = str(pdf.cell.call_args_list) + str(pdf.multi_cell.call_args_list)
        assert "Cluster Services Not Running" in text

    def test_cluster_not_running_box_sosreport_wording(self, pdf):
        S._render_cluster_not_running_warning(
            pdf, {"access_method": "sosreport"}, cluster_running=False
        )
        text = str(pdf.cell.call_args_list) + str(pdf.multi_cell.call_args_list)
        assert "SOSreport Was Captured" in text

    def test_no_warning_when_running(self, pdf):
        S._render_cluster_not_running_warning(pdf, {"access_method": "ssh"}, True)
        pdf.rect.assert_not_called()

    def test_hana_unmanaged_shows_management_hint(self, pdf):
        S._render_hana_not_managed_warning(pdf, {"hana_resource_state": "unmanaged"})
        text = str(pdf.multi_cell.call_args_list)
        assert "pcs resource manage" in text

    def test_hana_disabled_box_is_taller_and_shows_enable_hint(self, pdf):
        S._render_hana_not_managed_warning(pdf, {"hana_resource_state": "disabled"})
        rect_calls = pdf.rect.call_args_list
        assert rect_calls[0][0][3] == 36, "disabled gets the taller box"
        assert "pcs resource enable" in str(pdf.multi_cell.call_args_list)

    def test_hana_stopped_with_db_running_mentions_nodes(self, pdf):
        S._render_hana_not_managed_warning(
            pdf,
            {
                "hana_resource_state": "stopped",
                "hana_db_status": {"db_running": True, "running_nodes": ["n1", "n2"]},
            },
        )
        text = str(pdf.multi_cell.call_args_list)
        assert "n1, n2" in text
        assert "still running" in text

    def test_no_hana_warning_for_running_state(self, pdf):
        S._render_hana_not_managed_warning(pdf, {"hana_resource_state": "running"})
        pdf.rect.assert_not_called()

    def test_determine_cluster_running_from_install_status(self):
        assert (
            S._determine_cluster_running(
                {"cluster_running": True, "access_method": "ssh"},
                {"corosync_conf_exists": True, "pacemaker_running": False},
            )
            is False
        )
        assert (
            S._determine_cluster_running(
                {"cluster_running": True, "access_method": "sosreport"},
                {"corosync_conf_exists": True, "pacemaker_running": False},
            )
            is True
        ), "sosreport analysis never second-guesses the capture state"


class TestVersionTable:
    def _valid_check(self):
        return {
            "check_id": "CHK_PACKAGE_CONSISTENCY",
            "details": {
                "version_table": {
                    "pacemaker_version": {"n1": "2.1.7-5.el9", "n2": "2.1.9-1.el9"},
                }
            },
        }

    def test_other_checks_are_ignored(self, pdf):
        S._render_version_table(pdf, {"check_id": "CHK_X", "details": {}})
        pdf.cell.assert_not_called()

    def test_missing_version_table_returns_early(self, pdf):
        S._render_version_table(pdf, {"check_id": "CHK_PACKAGE_CONSISTENCY", "details": {}})
        pdf.cell.assert_not_called()

    def test_table_renders_nodes_and_differs(self, pdf):
        S._render_version_table(pdf, self._valid_check())
        cell_texts = [c.args[2] for c in pdf.cell.call_args_list if len(c.args) >= 3]
        assert "Package" in cell_texts
        assert "pacemaker" in cell_texts, "friendly package name maps"
        assert "n1" in cell_texts and "n2" in cell_texts, "node headers render"

    def test_empty_table_values_and_reference(self, pdf):
        # disjoint node sets across packages: every node header appears,
        # but pkg 'sap-hana-ha' has no version for n2 -> N/A cell
        S._render_version_table(
            pdf,
            {
                "check_id": "CHK_PACKAGE_CONSISTENCY",
                "details": {
                    "version_table": {
                        "saphanasr_version": {"n1": "3.1.2-1.el9"},
                        "sap_hana_ha_version": {"n2": None},
                    }
                },
            },
        )
        cell_texts = [str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) >= 3]
        assert "SAPHanaSR" in cell_texts, "display-name mapping for the SR package"
        assert "not installed" in cell_texts, "None version renders 'not installed'"
        assert "N/A" in cell_texts, (
            "a package missing a node's column renders N/A (nodes are "
            "collected across the whole table)"
        )


class TestEndToEndRichRender:
    def test_full_report_with_rich_data_renders(self, tmp_path, capsys):
        """A ClusterReportData carrying everything the sections know -
        warnings, SR topology, hardware, results with all severities -
        must render through generate_report_from_yaml without an
        exception, into a parseable PDF (pdftotext when available)."""
        if not shutil.which("pdftotext"):
            pytest.skip("pdftotext not available")

        import yaml

        from sap_cluster_checks.report_generator import generate_report_from_yaml

        report = {
            "version": "1.0.0",
            "timestamp": "2026-12-12T10:15:00",
            "cluster_name": "clu1",
            "nodes": ["n1", "n2"],
            "cluster_type": "Scale-Out",
            "majority_makers": ["m1"],
            "data_source": "SSH live check",
            "access_method": "ssh",
            "cluster_running": False,
            "hana_resource_state": "stopped",
            "hana_db_status": {
                "db_running": True,
                "running_nodes": ["n1"],
                "sr_topology": {
                    "sites": [
                        {"name": "DC1", "role": "primary", "hosts": ["n1"]},
                        {"name": "DC2", "role": "secondary", "hosts": ["n2"]},
                    ]
                },
            },
            "sid": "S4D",
            "instance_number": "00",
            "virtual_ip": "192.168.5.231",
            "rhel_version": "RHEL 9.5",
            "pacemaker_version": "2.1.7",
            "resource_agent": "sap-hana-ha-2.3.0 (ANGI)",
            "node1_hostname": "n1",
            "node1_ip": "192.168.5.3",
            "node2_hostname": "n2",
            "node2_ip": "192.168.5.4",
            "stonith_device": "fence_sbd",
            "clone_max": 2,
            "installed_packages": [{"nodes": ["pacemaker 2.1.7"]}],
            "node_hardware": {"n1": {"cpu_count": 16, "ram_gb": 128}},
            "sites": ["DC1", "DC2"],
            "replication_mode": "sync",
            "results": [
                {
                    "check_id": "CHK_A",
                    "node": "n1",
                    "status": "FAILED",
                    "severity": "CRITICAL",
                    "message": "broken",
                    "description": "A",
                },
                {
                    "check_id": "CHK_B",
                    "node": "n1",
                    "status": "FAILED",
                    "severity": "WARNING",
                    "message": "meh",
                    "description": "B",
                },
                {
                    "check_id": "CHK_C",
                    "node": "n1",
                    "status": "ERROR",
                    "message": "no data",
                    "description": "C",
                },
                {
                    "check_id": "CHK_PACKAGE_CONSISTENCY",
                    "node": None,
                    "status": "PASSED",
                    "severity": "INFO",
                    "message": "ok",
                    "description": "pkg",
                    "details": {
                        "version_table": {
                            "pacemaker_version": {"n1": "2.1.7-5.el9", "n2": "2.1.9-1.el9"}
                        }
                    },
                },
            ],
            "summary": {
                "total": 4,
                "passed": 1,
                "failed": 1,
                "warning_count": 1,
                "critical_count": 1,
                "errors": 1,
            },
            "install_status": {"subscription_registered": True},
        }
        report_file = tmp_path / "20261212_101500_clu1.yaml"
        report_file.write_text(yaml.dump(report, default_flow_style=False))

        # NOTE: verbose is the THIRD parameter - as the second positional
        # it lands in output_path and the default-named PDF ends up in
        # the CWD (the stray health_check_report_*.pdf at the repo
        # root came from exactly that). Pass output_path explicitly.
        out_pdf = generate_report_from_yaml(
            str(report_file), output_path=str(tmp_path / "render.pdf"), verbose=True
        )
        assert out_pdf.endswith(".pdf")
        assert Path(out_pdf).parent == tmp_path, "the render lands in tmp, never the repo root"

        import subprocess

        text = subprocess.run(
            ["pdftotext", out_pdf, "-"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        # key surfaces from several section bodies
        assert "Executive Summary" in text
        assert "CRITICAL - INCOMPLETE" in text, (
            "critical=1 with a 1-of-7 install_status is the fixture's honest verdict"
        )
        assert "Cluster Services Not Running" in text
        assert "stopped in Pacemaker" in text
        assert "Version Comparison" in text or "pacemaker" in text
        assert "Health Check Results" in text
        assert "Node 1" in text and "Node 2" in text, (
            "node headings render (role labels from SR topology - C32)"
        )
        assert "(Primary Site)" in text and "(Secondary Site)" in text, (
            "node role labels derived from sr_topology roles"
        )

        # deep surfaces
        assert "SAP HANA Configuration" in text or "SAP HANA" in text
        assert "System Replication" in text or "replication_mode" in text
        assert "Best Practices" in text


class TestDataSourceInfo:
    def test_non_sosreport_renders_no_box(self, pdf):
        S._render_data_source_info(pdf, {"access_method": "ssh"})
        pdf.rect.assert_not_called()

    def test_sosreport_with_stopped_cluster_titles_the_capture_state(self, pdf):
        S._render_data_source_info(
            pdf,
            {"access_method": "sosreport", "used_cib_xml": True, "cluster_running": False},
        )
        text = str(pdf.cell.call_args_list)
        assert "cluster was stopped" in text

    def test_sosreport_regular_titles_offline_data(self, pdf):
        S._render_data_source_info(pdf, {"access_method": "sosreport", "cluster_running": True})
        text = str(pdf.cell.call_args_list)
        assert "offline data" in text


class TestConfiguredResources:
    def _resource_config(self, n_resources=2, sap_hana=None):
        return {
            "available": True,
            "resources": {"list": [f"rsc_{i} (ocf:heartbeat:Dummy)" for i in range(n_resources)]},
            "sap_hana": sap_hana or {},
        }

    def test_requires_available_resource_config(self, pdf):
        S._render_configured_resources(pdf, {"resource_config": {"available": False}})
        pdf.add_page.assert_not_called()

    def test_resource_list_and_sap_hana_attrs_render(self, pdf):
        S._render_configured_resources(
            pdf,
            {
                "resource_config": self._resource_config(
                    sap_hana={"cln_SAPHanaCon": {"clone-max": 2, "SID": "S4D"}}
                )
            },
        )
        text = "".join(str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) >= 3) + str(
            pdf.multi_cell.call_args_list
        )
        assert "rsc_0" in text and "rsc_1" in text, "resource list renders"
        assert "cln_SAPHanaCon" in text, "SAP HANA sub-section renders"
        assert "clone-max=2" in text and "SID=S4D" in text

    def test_more_than_20_resources_truncates(self, pdf):
        S._render_configured_resources(
            pdf, {"resource_config": self._resource_config(n_resources=25)}
        )
        text = "".join(str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) >= 3)
        assert "and 5 more resources" in text


class TestRecommendations:
    def _failed(self, check_id, message="x"):
        return {
            "check_id": check_id,
            "message": message,
            "status": "FAILED",
            "severity": "CRITICAL",
        }

    def test_standby_root_cause_box_when_no_failover(self, pdf):
        # CHK_NODE_STATUS standby (warning-severity) + CHK_PROMOTED_ROLES
        # failure = standby is the root cause -> targeted box + cross-ref
        S._render_recommendations(
            pdf,
            [self._failed("CHK_PROMOTED_ROLES")],
            [{"check_id": "CHK_NODE_STATUS", "message": "nodes in STANDBY", "severity": "WARNING"}],
        )
        text = str(pdf.recommendation_box.call_args_list)
        assert "Standby" in text
        assert "unstandby" in text

    def test_no_failover_without_standby_is_generic(self, pdf):
        S._render_recommendations(pdf, [self._failed("CHK_SITE_ROLES")], [])
        text = str(pdf.recommendation_box.call_args_list)
        assert "No Failover Target" in text, "the generic no-standby box titles correctly"
        assert "standby" in text.lower(), "the advice still mentions the standby cause"

    def test_node_status_box_cross_references_root_cause(self, pdf):
        S._render_recommendations(
            pdf,
            [self._failed("CHK_PROMOTED_ROLES"), self._failed("CHK_NODE_STATUS")],
            [],
        )
        text = str(pdf.recommendation_box.call_args_list)
        assert "root cause" in text

    def test_stonith_hana_clone_boxes(self, pdf):
        S._render_recommendations(
            pdf,
            [
                self._failed("CHK_STONITH_CONFIG"),
                self._failed("CHK_HANA_INSTALLED"),
                self._failed("CHK_CLONE_CONFIG"),
            ],
            [],
        )
        text = str(pdf.recommendation_box.call_args_list)
        assert "Configure STONITH/Fencing" in text
        assert "Install SAP HANA" in text
        assert "SAPHanaTopology" in text, "clone-config box names the agent resources"

    def test_clean_run_renders_the_no_issues_body(self, pdf):
        S._render_recommendations(pdf, [], [])
        text = str(pdf.body_text.call_args_list)
        assert "No critical issues found" in text


class TestBestPracticesAndDocs:
    def test_best_practices_checklist_renders(self, pdf):
        S._render_best_practices(pdf)
        text = "".join(str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) >= 3)
        assert "STONITH/Fencing enabled" in text
        assert "[ ]" in text, "checkbox column renders"
        assert "Backup strategy defined" in text

    def test_doc_references_pick_rhel_major(self, pdf):
        S._render_documentation_references(pdf, {"rhel_version": "RHEL 8.10"})
        text = str(pdf.cell.call_args_list) + str(pdf.multi_cell.call_args_list)
        assert "8" in text


class TestF18NeutralWording:
    """F18 (external audit 2026-12-16): install_status=None means the
    installation was NEVER probed - claiming 'installation complete' is
    false. The wording stays neutral."""

    def _render_description(self, pdf, summary):
        S._render_executive_summary(pdf, summary, {}, None, "clu1", ["n1"])
        descriptions = [str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) > 2]
        return [d for d in descriptions if "issues found" in d or "checks found" in d]

    def test_critical_with_unprobed_install_is_neutral(self, pdf):
        S._render_executive_summary(
            pdf,
            {"total": 5, "passed": 3, "failed": 1, "critical_count": 1, "warning_count": 0},
            {},
            None,
            "clu1",
            ["n1"],
        )
        verdict = pdf.status_badge.call_args[0][0]
        descriptions = [str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) > 2]
        assert verdict == "CRITICAL"
        assert any("Critical issues found" in d for d in descriptions)
        assert not any("installation complete" in d for d in descriptions), (
            "the installation was never probed - the wording must not claim it"
        )

    def test_failed_with_unprobed_install_is_neutral(self, pdf):
        S._render_executive_summary(
            pdf,
            {"total": 5, "passed": 4, "failed": 1, "critical_count": 0, "warning_count": 0},
            {},
            None,
            "clu1",
            ["n1"],
        )
        verdict = pdf.status_badge.call_args[0][0]
        descriptions = [str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) > 2]
        assert verdict == "NEEDS ATTENTION"
        assert any("Failed checks found" in d for d in descriptions)
        assert not any("installation complete" in d for d in descriptions)

    def test_probed_install_keeps_the_complete_wording(self, pdf):
        ok7 = {
            k: True
            for k in (
                "subscription_registered",
                "repos_enabled",
                "packages_installed",
                "pcsd_running",
                "cluster_configured",
                "stonith_configured",
                "hana_resources",
            )
        }
        S._render_executive_summary(
            pdf,
            {"total": 5, "passed": 3, "failed": 1, "critical_count": 1, "warning_count": 0},
            {},
            ok7,
            "clu1",
            ["n1"],
        )
        descriptions = [str(c.args[2]) for c in pdf.cell.call_args_list if len(c.args) > 2]
        assert any("installation complete" in d for d in descriptions), (
            "a probed, complete installation keeps the explicit wording"
        )
