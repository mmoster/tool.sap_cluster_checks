"""Tests for site-name extraction from SAPHanaSR-showAttr output.

The Global line is the stable source across SAPHanSR versions. Found
analyzing a live scale-out cluster (2026-12-02): the former Host-table
$4 parse read the score column on current SAPHanSR releases, producing
no sites for scale-out clusters.
"""

from sap_cluster_checks.access.ssh_discovery import extract_site_names


class TestExtractSiteNames:
    def test_global_line_prim_sec(self):
        """awk '/^global/ {print $4, $5}' output: the two sites, one line."""
        assert extract_site_names("DC1 DC2") == ["DC1", "DC2"]

    def test_global_line_rhel10_scaleout(self):
        """Real Global line from a RHEL 10 scale-out cluster (SAPHanSR 2.00.089):
        global 0.2371.0 1 DC1 DC2 S4D ScaleOut -> awk prints prim/sec."""
        assert extract_site_names("DC1 DC2") == ["DC1", "DC2"]
        assert extract_site_names("SITE1 SITE2") == ["SITE1", "SITE2"]

    def test_filters_scores_and_markers(self):
        """Host-table garbage (numeric scores, topology markers, SID) must
        not leak in as site names."""
        assert extract_site_names("150 140 ScaleOut S4D", sid="S4D") == []
        assert extract_site_names("100 80", sid="S4D") == []

    def test_deduplicates(self):
        assert extract_site_names("DC1 DC2 DC1") == ["DC1", "DC2"]

    def test_empty(self):
        assert extract_site_names("") == []
        assert extract_site_names("   ") == []


class TestSiteNameFilterShape:
    """Nice-to-have (external audit 2026-12-16): the old length cap
    (<= 20 chars) dropped legitimate long site names; key=value
    attribute tokens are filtered explicitly instead."""

    def test_long_site_name_is_kept(self):
        assert extract_site_names("Datacenter-Frankfurt-North-01 DC2") == [
            "Datacenter-Frankfurt-North-01",
            "DC2",
        ]

    def test_key_value_attribute_tokens_are_filtered(self):
        assert extract_site_names("srmode=sync DC1", sid="S4D") == ["DC1"]

    def test_value_prefix_still_extracts(self):
        assert extract_site_names("site=value=DC1", sid="S4D") == ["DC1"]
