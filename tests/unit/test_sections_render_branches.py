"""PDF section render branches not reached by the all-pass fixture
(coverage round 5).

The fixture re-render is a healthy cluster, and test_sections_render.py
drives the main verdicts; these tests cover the conditional blocks a
reviewer only sees on unhealthy or large clusters: long resource and
constraint lists with their truncation notes, ERROR results on a
running cluster, verbose/condensed skipped listings with their reason
grouping, and the standby-node HANA recommendation.
"""

from unittest.mock import MagicMock

import pytest

from sap_cluster_checks.report import sections as S


@pytest.fixture
def pdf():
    p = MagicMock()
    p.get_y.return_value = 10
    return p


def _drawn(pdf):
    """Every string argument passed to any drawing call, joined."""
    parts = []
    for call in pdf.mock_calls:
        for arg in list(call.args) + list(call.kwargs.values()):
            if isinstance(arg, str):
                parts.append(arg)
            elif isinstance(arg, list):
                parts.extend(a for a in arg if isinstance(a, str))
    return "\n".join(parts)


class TestConfiguredResourcesLongLists:
    def _render(self, pdf, constraints=None, stonith=None):
        S._render_configured_resources(
            pdf,
            {
                "resource_config": {
                    "available": True,
                    "resources": {},
                    "constraints": constraints or {},
                    "stonith": stonith or {},
                }
            },
        )
        return _drawn(pdf)

    def test_resource_discovery_list_is_capped_with_a_note(self, pdf):
        rds = [f"resource-discovery=never on node{i}" for i in range(17)]
        text = self._render(pdf, {"resource_discovery": rds})
        assert "Resource Discovery Settings" in text
        assert "node14" in text
        assert "node15" not in text, "only the first 15 entries render"
        assert "... and 2 more" in text

    def test_location_constraints_show_only_resource_lines_capped(self, pdf):
        lines = ["Location Constraints:"] + [
            f"resource 'rsc_SAPHana_{i}' avoids node 'mm' with score INFINITY" for i in range(22)
        ]
        text = self._render(pdf, {"location": lines})
        assert "Location Constraints" in text
        assert "rsc_SAPHana_19" in text
        assert "rsc_SAPHana_20" not in text, "the list stops at 20 resource lines"
        assert "more constraints in full output" in text

    def test_colocation_order_and_stonith_sections(self, pdf):
        text = self._render(
            pdf,
            {
                "colocation": ["colocation vip with promoted"],
                "order": ["order topology then controller"],
            },
            stonith={"devices": ["fence_kubevirt hana2-fence"]},
        )
        assert "Colocation Constraints" in text
        assert "colocation vip with promoted" in text
        assert "Order Constraints" in text
        assert "order topology then controller" in text
        assert "STONITH Devices (from cib.xml)" in text
        assert "fence_kubevirt hana2-fence" in text


class TestCheckResultsBranches:
    def test_errors_on_a_running_cluster_get_the_retrieval_note(self, pdf):
        results = [
            {"check_id": "CHK_X", "status": "ERROR", "severity": "CRITICAL", "message": "boom"}
        ]
        failed, warnings = S._render_check_results(
            pdf, results, cluster_running=True, verbose=False
        )
        text = _drawn(pdf)
        assert "Failed Checks" in text
        assert "data could not be retrieved" in text
        assert "Cluster Not Running" not in text, "the stopped-cluster box is for stopped clusters"
        assert failed == [] and warnings == []

    def test_verbose_lists_every_skipped_check(self, pdf):
        results = [
            {
                "check_id": "CHK_SBD_WATCHDOG",
                "status": "SKIPPED",
                "description": "SBD",
                "message": "gate closed",
            }
        ]
        S._render_check_results(pdf, results, cluster_running=True, verbose=True)
        assert "Skipped Checks (1)" in _drawn(pdf)
        rows = [c for c in pdf.mock_calls if c[0] == "check_result_row"]
        assert any("CHK_SBD_WATCHDOG" in c.args for c in rows)

    def test_condensed_skips_group_their_reasons(self, pdf):
        reasons = [
            "SAP HANA not installed on this node",
            "Not applicable for legacy scale-up",
            "Node excluded from HANA resources (majority maker)",
            "Not applicable for Scale-Out topology",
            "Not applicable here",
            "gate 'sbd_fencing_in_use' is closed",
        ]
        results = [
            {"check_id": f"CHK_{i}", "status": "SKIPPED", "message": msg}
            for i, msg in enumerate(reasons)
        ]
        S._render_check_results(pdf, results, cluster_running=True, verbose=False)
        body = pdf.body_text.call_args.args[0]
        assert body.startswith("Skipped 6 checks (")
        for reason in (
            "SAP HANA not installed",
            "not applicable (legacy scale-up)",
            "not applicable (Majority Maker)",
            "not applicable (cluster type)",
            "not applicable",
        ):
            assert reason in body


class TestHanaNotManagedMaintenance:
    def test_maintenance_state_names_the_exit_command(self, pdf):
        S._render_hana_not_managed_warning(
            pdf,
            {
                "hana_resource_state": "maintenance",
                "hana_db_status": {"db_running": True, "running_nodes": ["hana-03"]},
            },
        )
        text = _drawn(pdf)
        assert "HANA resource is in maintenance mode" in text
        assert "still running (hana-03)" in text
        assert "maintenance=false" in text


class TestClusterNodeList:
    def test_scale_out_marks_the_majority_maker(self, pdf):
        S._render_cluster_configuration(
            pdf,
            {"cluster_type": "Scale-Out", "majority_makers": ["mm1"]},
            ["dc1n1", "dc2n1", "mm1"],
            verbose=False,
        )
        text = _drawn(pdf)
        assert "mm1 (MajorityMaker)" in text
        assert "resource-discovery=never" in text

    def test_scale_up_app_server_excluded_by_constraints(self, pdf):
        # Scale-Up: a constraint-excluded node is an app server, NOT a
        # majority maker - the report must not call it one
        S._render_cluster_configuration(
            pdf,
            {"cluster_type": "Scale-Up", "resource_config": {"hana_excluded_node": "app1"}},
            ["hana-03", "hana-04", "app1"],
            verbose=False,
        )
        text = _drawn(pdf)
        assert "app1 (no HANA resources - excluded by constraints)" in text
        assert "MajorityMaker" not in text
        assert "Note: app1 excluded from SAPHana resources" in text


class TestStandbyHanaRecommendation:
    def test_hana_still_running_on_standby_node(self, pdf):
        failed = [
            {
                "check_id": "CHK_RESOURCE_STATUS",
                "status": "FAILED",
                "message": "HANA still running on standby node hana-04",
            }
        ]
        S._render_recommendations(pdf, failed, [])
        titles = [c.args[1] for c in pdf.recommendation_box.call_args_list]
        assert "HANA Running on Standby Node" in titles
        text = _drawn(pdf)
        assert "pcs node unstandby <node>" in text
        assert "HDB stop" in text
