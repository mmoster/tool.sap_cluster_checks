"""Report-level majority maker assembly (C13, Review Round 2).

The parsers now expose plural fields (majority_makers /
hana_excluded_nodes). The report assembly takes the plurals but filters
by cluster membership: real restructures leave stale avoids behind for
removed nodes (the ndc capture avoids the removed ndc2hana03), and those
must not surface as phantom majority makers. Scale-Up excluded nodes are
app servers, not majority makers - the existing gate stays.
"""

from sap_cluster_checks.cli import ClusterHealthCheck


class TestMajorityMakersFromResourceConfig:
    def _call(self, resource_config, cluster_type="Scale-Out", node_list=None):
        return ClusterHealthCheck._majority_makers_from_resource_config(
            resource_config, cluster_type, node_list or []
        )

    def test_plural_collected(self):
        rc = {"majority_makers": ["dc1mm", "dc2mm"]}
        assert self._call(rc, node_list=["dc1mm", "dc2mm", "dc1hana01"]) == [
            "dc1mm",
            "dc2mm",
        ]

    def test_stale_avoids_of_removed_nodes_filtered(self):
        # ndc shape: constraints still avoid the removed ndc2hana03
        rc = {"majority_makers": ["ndc1hana03", "ndc2hana03"]}
        assert self._call(
            rc, node_list=["ndc1hana01", "ndc1hana02", "ndc1hana03", "ndc2hana01", "ndc2hana02"]
        ) == ["ndc1hana03"], (
            "avoids for nodes no longer in the cluster must not surface as phantom majority makers"
        )

    def test_legacy_singular_still_scored(self):
        rc = {"majority_maker": "dc1mm"}  # consumers before the plural existed
        assert self._call(rc, node_list=["dc1mm", "x"]) == ["dc1mm"]

    def test_scale_up_excluded_nodes_are_app_servers(self):
        rc = {"majority_makers": ["appserver1"]}
        assert self._call(rc, cluster_type="Scale-Up", node_list=["appserver1"]) == []

    def test_empty_node_list_keeps_unfiltered(self):
        # No membership known (edge: no access config): data-faithful pass
        rc = {"majority_makers": ["dc1mm", "dc2mm"]}
        assert self._call(rc, node_list=[]) == ["dc1mm", "dc2mm"]
