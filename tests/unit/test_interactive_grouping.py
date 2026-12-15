"""Tests for the interactive-startup grouping logic (humble-object).

group_nodes_by_cluster and get_cluster_name_from_sosreport were a
nested helper and inline logic inside the 290-line interactive_startup;
they are now module-level and testable without a terminal.
"""

from sap_cluster_checks.lib.interactive import (
    get_cluster_name_from_sosreport,
    group_nodes_by_cluster,
)


def _make_sosreport(tmp_path, cluster_name):
    sos = tmp_path / f"sosreport-{cluster_name}"
    (sos / "etc/corosync").mkdir(parents=True)
    (sos / "etc/corosync/corosync.conf").write_text(
        f"totem {{\n  cluster_name: {cluster_name}\n}}\n"
    )
    return sos


class TestGetClusterNameFromSosreport:
    def test_corosync_conf(self, tmp_path):
        sos = _make_sosreport(tmp_path, "s4_doc_clus")
        assert get_cluster_name_from_sosreport(str(sos)) == "s4_doc_clus"

    def test_falls_back_to_pcs_status(self, tmp_path):
        sos = tmp_path / "sosreport-pcs"
        (sos / "sos_commands/pacemaker").mkdir(parents=True)
        (sos / "sos_commands/pacemaker/pcs_status").write_text(
            "Cluster name: S4H-R94B-Clu\n\nCluster Summary:\n"
        )
        assert get_cluster_name_from_sosreport(str(sos)) == "S4H-R94B-Clu"

    def test_no_cluster_info(self, tmp_path):
        sos = tmp_path / "empty"
        sos.mkdir()
        assert get_cluster_name_from_sosreport(str(sos)) is None

    def test_missing_path(self, tmp_path):
        assert get_cluster_name_from_sosreport(str(tmp_path / "nope")) is None

    def test_startup_shares_the_discovery_implementation(self, tmp_path):
        """V3: one implementation for discovery and startup - the
        startup now also gets the crm_mon fallback it lacked."""
        from sap_cluster_checks.access.sosreport_discovery import (
            read_cluster_name_from_sosreport,
        )

        assert get_cluster_name_from_sosreport is read_cluster_name_from_sosreport
        crm = tmp_path / "sos_commands" / "pacemaker" / "crm_mon_-1"
        crm.parent.mkdir(parents=True)
        crm.write_text("Cluster s4hc status\n")
        assert get_cluster_name_from_sosreport(str(tmp_path)) == "s4hc"


class TestGroupNodesByCluster:
    def test_sosreport_detection_wins(self, tmp_path):
        sos = _make_sosreport(tmp_path, "detected_cluster")
        nodes_config = {"node1": {"sosreport_path": str(sos)}, "node2": {}}
        clusters_config = {"configured": {"nodes": ["node1", "node2"]}}
        result = group_nodes_by_cluster(["node1", "node2"], nodes_config, clusters_config)
        assert result == {"detected_cluster": ["node1"], "configured": ["node2"]}

    def test_configured_clusters_absorb_nodes(self):
        nodes_config = {"n1": {}, "n2": {}, "n3": {}}
        clusters_config = {
            "clusA": {"nodes": ["n1", "n2"]},
            "clusB": {"nodes": ["n3"]},
        }
        result = group_nodes_by_cluster(["n1", "n2", "n3"], nodes_config, clusters_config)
        assert result == {"clusA": ["n1", "n2"], "clusB": ["n3"]}

    def test_unassigned_nodes_land_in_unknown(self):
        result = group_nodes_by_cluster(["orphan1", "orphan2"], {"orphan1": {}, "orphan2": {}}, {})
        assert result == {"(unknown)": ["orphan1", "orphan2"]}

    def test_unknown_placeholder_config_cluster_is_skipped(self):
        # The "(unknown)" entry in clusters_config must not pre-seed the bucket
        nodes_config = {"n1": {}}
        clusters_config = {"(unknown)": {"nodes": ["n1"]}}
        result = group_nodes_by_cluster(["n1"], nodes_config, clusters_config)
        assert result == {"(unknown)": ["n1"]}

    def test_node_not_in_existing_nodes_is_ignored(self):
        # configured cluster lists a node that is not among existing nodes
        nodes_config = {"n1": {}}
        clusters_config = {"clusA": {"nodes": ["n1", "ghost"]}}
        result = group_nodes_by_cluster(["n1"], nodes_config, clusters_config)
        assert result == {"clusA": ["n1"]}

    def test_empty_inputs(self):
        assert group_nodes_by_cluster([], {}, {}) == {}
