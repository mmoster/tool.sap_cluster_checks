"""Tests for RulesEngine._detect_cluster_type()."""

from sap_cluster_checks.rules.engine import (
    RulesEngine,
    RuleDefinition,
    CheckStatus,
    Severity,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.handlers.detection"


def _parsed(**overrides):
    """Build a parsed data dict with sensible defaults for a Scale-Up cluster."""
    defaults = {
        "node_count": "2",
        "saphana_resource": None,
        "saphana_controller": "SAPHanaController_S4D_HDB00",
        "saphana_topology": None,
        "majority_maker": None,
        "majority_maker_node": None,
        "qdevice": None,
        "clone_max": "2",
        "site_hosts_count": None,
        "sidadm_user": None,
        "hdbnsutil_failed": None,
    }
    defaults.update(overrides)
    return defaults


def _detect(parsed, rule=None):
    """Helper: call _detect_cluster_type on a fresh engine."""
    engine = RulesEngine()
    if rule is None:
        rule = RuleDefinition(
            check_id="CHK_CLUSTER_TYPE",
            description="Detect cluster type",
            severity="INFO",
        )
    return engine._detect_cluster_type(rule, parsed, "node1")


class TestScaleUp:
    def test_basic_scale_up(self):
        result = _detect(_parsed())
        assert result.status == CheckStatus.PASSED
        assert result.details["cluster_type"] == "Scale-Up"
        assert "Scale-Up" in result.message

    def test_scale_up_with_legacy_saphana_resource(self):
        result = _detect(
            _parsed(
                saphana_resource="SAPHana_S4D_HDB00",
                saphana_controller=None,
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"

    def test_scale_up_with_app_server(self):
        """Scale-Up with 3 nodes where one has HANA exclusion constraints (app server)."""
        result = _detect(
            _parsed(
                node_count="3",
                majority_maker="has_constraint",
                majority_maker_node="appserver1",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert "app server" in result.message

    def test_scale_up_default_clone_max(self):
        """When clone_max is not available, defaults to 2 (Scale-Up)."""
        result = _detect(_parsed(clone_max=None))
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["clone_max"] == 2

    def test_scale_up_topology_only(self):
        """SAPHanaTopology alone (no SAPHana/Controller) should detect Scale-Up."""
        result = _detect(
            _parsed(
                saphana_resource=None,
                saphana_controller=None,
                saphana_topology="SAPHanaTopology_S4D_HDB00",
                clone_max="2",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert "Scale-Up" in result.message


class TestScaleOut:
    def test_basic_scale_out(self):
        result = _detect(
            _parsed(
                node_count="5",
                majority_maker="has_constraint",
                majority_maker_node="mm1",
                clone_max="4",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is True
        assert "Scale-Out" in result.message

    def test_scale_out_large_cluster(self):
        result = _detect(
            _parsed(
                node_count="7",
                majority_maker="has_constraint",
                majority_maker_node="mm1",
                clone_max="6",
                site_hosts_count="3",
                sidadm_user="s4dadm",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["hdbnsutil_confirms_scaleout"] is True
        assert "verified" in result.message
        assert "3 HANA instances per site" in result.message

    def test_scale_out_without_mm_or_qdevice(self):
        """Scale-Out without MM or qdevice is noted but not a WARNING."""
        result = _detect(
            _parsed(
                node_count="4",
                clone_max="4",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is False
        assert result.details["has_qdevice"] is False
        assert "no majority maker or quorum device" in result.message.lower()

    def test_scale_out_hdbnsutil_failed(self):
        result = _detect(
            _parsed(
                node_count="5",
                majority_maker="has_constraint",
                majority_maker_node="mm1",
                clone_max="4",
                hdbnsutil_failed="command not found",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert "could not verify" in result.message.lower()

    def test_scale_out_hdbnsutil_shows_single_host(self):
        result = _detect(
            _parsed(
                node_count="5",
                majority_maker="has_constraint",
                majority_maker_node="mm1",
                clone_max="4",
                site_hosts_count="1",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert "WARNING" in result.message
        assert "only 1 HANA instance" in result.message


class TestNoHanaResources:
    def test_no_resources_no_nodes(self):
        result = _detect(
            _parsed(
                node_count=None,
                saphana_controller=None,
                clone_max=None,
            )
        )
        assert result.details["cluster_type"] == "Not detected"

    def test_single_node(self):
        result = _detect(
            _parsed(
                node_count="1",
                saphana_controller=None,
                clone_max=None,
            )
        )
        assert result.details["cluster_type"] == "Single Node"

    def test_nodes_but_no_hana(self):
        result = _detect(
            _parsed(
                node_count="3",
                saphana_controller=None,
                clone_max=None,
            )
        )
        assert result.details["cluster_type"] == "Unknown"
        assert "no SAP HANA resources" in result.message


class TestCustomResourceNames:
    """Resource detection should work with custom names (detected by agent type)."""

    def test_custom_named_controller_detected(self):
        """rsc_SAPHanaCon_RH1_HDB02 detected via type string SAPHanaController."""
        result = _detect(
            _parsed(
                saphana_controller="SAPHanaController):  Promoted",  # type-based match
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["has_saphana_controller"] is True

    def test_custom_named_topology_detected(self):
        """rsc_SAPHanaTop_RH1_HDB02 detected via type string SAPHanaTopology."""
        result = _detect(
            _parsed(
                saphana_controller=None,
                saphana_topology="SAPHanaTopology):  Started",  # type-based match
                clone_max="2",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["has_saphana_controller"] is False

    def test_custom_named_both_resources_detected(self):
        """Custom names with both Controller and Topology → valid Scale-Up."""
        result = _detect(
            _parsed(
                saphana_controller="SAPHanaController",  # any truthy string works
                saphana_topology="SAPHanaTopology",
                clone_max="2",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["has_saphana_controller"] is True

    def test_custom_named_scale_out(self):
        """Custom-named resources in Scale-Out configuration."""
        result = _detect(
            _parsed(
                node_count="5",
                saphana_controller="SAPHanaController",
                saphana_topology="SAPHanaTopology",
                clone_max="4",
                majority_maker="has_constraint",
                majority_maker_node="mmnode",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is True


class TestEdgeCases:
    def test_invalid_node_count(self):
        result = _detect(_parsed(node_count="abc"))
        assert result.details["node_count"] == 0
        assert result.details["cluster_type"] == "Scale-Up"

    def test_invalid_clone_max_defaults_to_2(self):
        result = _detect(_parsed(clone_max="abc"))
        assert result.details["clone_max"] == 2
        assert result.details["cluster_type"] == "Scale-Up"

    def test_majority_maker_literal_none_string_not_treated_as_detected(self):
        """The string 'none' should NOT count as having a majority maker."""
        result = _detect(
            _parsed(
                node_count="5",
                majority_maker="none",
                majority_maker_node="none",
                clone_max="4",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is False

    def test_result_is_always_passed(self):
        """Detection checks always return PASSED status."""
        result = _detect(
            _parsed(
                node_count=None,
                saphana_controller=None,
                clone_max=None,
            )
        )
        assert result.status == CheckStatus.PASSED
        assert result.severity == Severity.INFO


class TestInferredFromHanaTopology:
    """Tests for hdbnsutil-based inference when no CIB HANA resources exist."""

    def test_scale_out_inferred(self):
        """Multi-host-per-site hdbnsutil data → Scale-Out inference."""
        result = _detect(
            _parsed(
                node_count="5",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count="2",
                sidadm_user="s4dadm",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["inferred_from_hana_topology"] is True
        assert "Scale-Out configuration" in result.message
        assert "2 hosts per site" in result.message

    def test_scale_up_inferred(self):
        """Single-host-per-site hdbnsutil data → Scale-Up inference."""
        result = _detect(
            _parsed(
                node_count="2",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count="1",
                sidadm_user="s4dadm",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["inferred_from_hana_topology"] is True
        assert "Scale-Up configuration" in result.message
        assert "2 cluster nodes" in result.message

    def test_large_scale_out_inferred(self):
        """3 hosts per site → Scale-Out inference."""
        result = _detect(
            _parsed(
                node_count="7",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count="3",
                sidadm_user="s4dadm",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["inferred_from_hana_topology"] is True
        assert "3 hosts per site" in result.message

    def test_no_hdbnsutil_data_remains_unknown(self):
        """No hdbnsutil data at all → still Unknown."""
        result = _detect(
            _parsed(
                node_count="3",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count=None,
            )
        )
        assert result.details["cluster_type"] == "Unknown"
        assert "no SAP HANA resources" in result.message
        assert "inferred_from_hana_topology" not in result.details

    def test_hdbnsutil_failed_remains_unknown(self):
        """hdbnsutil ran but failed → still Unknown (host count is 0)."""
        result = _detect(
            _parsed(
                node_count="2",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count=None,
                hdbnsutil_failed="command not found",
            )
        )
        assert result.details["cluster_type"] == "Unknown"
        assert "inferred_from_hana_topology" not in result.details

    def test_normal_detection_no_inferred_flag(self):
        """Normal CIB-based detection does NOT set inferred_from_hana_topology."""
        result = _detect(_parsed())
        assert result.details["cluster_type"] == "Scale-Up"
        assert "inferred_from_hana_topology" not in result.details

    def test_single_node_ignores_hdbnsutil(self):
        """Single-node cluster stays 'Single Node' even if hdbnsutil data exists."""
        result = _detect(
            _parsed(
                node_count="1",
                saphana_resource=None,
                saphana_controller=None,
                clone_max=None,
                site_hosts_count="2",
                sidadm_user="s4dadm",
            )
        )
        assert result.details["cluster_type"] == "Single Node"
        assert "inferred_from_hana_topology" not in result.details


class TestQdevice:
    """Quorum device is independent of majority maker and works in any topology."""

    def test_scale_up_with_qdevice(self):
        """Scale-Up with quorum device configured."""
        result = _detect(_parsed(qdevice="qdevice"))
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["has_qdevice"] is True
        assert "quorum device" in result.message.lower()

    def test_scale_up_without_qdevice(self):
        """Scale-Up without quorum device - no mention of qdevice."""
        result = _detect(_parsed())
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["has_qdevice"] is False
        assert "quorum device" not in result.message.lower()

    def test_scale_out_with_qdevice_no_mm(self):
        """Scale-Out with quorum device but no majority maker - valid config."""
        result = _detect(
            _parsed(
                node_count="4",
                clone_max="4",
                qdevice="qdevice",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is False
        assert result.details["has_qdevice"] is True
        assert "quorum device" in result.message.lower()
        # Should NOT warn about missing MM when qdevice is present
        assert "no majority maker" not in result.message.lower()

    def test_scale_out_with_mm_and_qdevice(self):
        """Scale-Out with both majority maker and quorum device."""
        result = _detect(
            _parsed(
                node_count="5",
                clone_max="4",
                majority_maker="has_constraint",
                majority_maker_node="mm1",
                qdevice="qdevice",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["has_majority_maker"] is True
        assert result.details["has_qdevice"] is True
        # MM takes precedence in message
        assert "majority maker" in result.message.lower()

    def test_qdevice_not_treated_as_majority_maker(self):
        """qdevice alone should NOT set has_majority_maker to True."""
        result = _detect(
            _parsed(
                node_count="4",
                clone_max="4",
                qdevice="qdevice",
                majority_maker=None,
                majority_maker_node=None,
            )
        )
        assert result.details["has_majority_maker"] is False
        assert result.details["has_qdevice"] is True


class TestHdbnsutilEdgeParsing:
    """Edge paths of the hdbnsutil -sr_state read in type detection."""

    def test_non_numeric_site_hosts_count_is_ignored(self):
        """'N/A' or garbage in site_hosts_count must not crash detection -
        it degrades to hdbnsutil_host_count 0."""
        result = _detect(
            _parsed(
                site_hosts_count="not-a-number",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert result.details["hdbnsutil_host_count"] == 0
        assert result.details["hdbnsutil_confirms_scaleout"] is False

    def test_standby_secondary_with_glob_topology_scaleout(self):
        """hdbnsutil from a standby secondary sees only itself (host_count
        1); the glob_topology CIB attribute corrects a false Scale-Up."""
        result = _detect(
            _parsed(
                saphana_resource=None,
                saphana_controller=None,
                saphana_topology=None,
                node_count="4",
                site_hosts_count="1",
                sr_topology_attr="scaleout",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert result.details["inferred_from_hana_topology"] is True
        assert "glob_topology" in result.message

    def test_all_secondaries_standby_with_glob_topology_scaleout(self):
        """No hdbnsutil data at all (site_hosts_count absent): the
        glob_topology attribute alone still identifies scale-out."""
        result = _detect(
            _parsed(
                saphana_resource=None,
                saphana_controller=None,
                saphana_topology=None,
                node_count="4",
                site_hosts_count=None,
                sr_topology_attr="scaleout",
            )
        )
        assert result.details["cluster_type"] == "Scale-Out"
        assert "glob_topology" in result.message

    def test_all_secondaries_standby_without_attr_is_unknown(self):
        result = _detect(
            _parsed(
                saphana_resource=None,
                saphana_controller=None,
                saphana_topology=None,
                node_count="4",
                site_hosts_count=None,
            )
        )
        assert result.details["cluster_type"] == "Unknown"

    def test_standby_secondary_without_attr_stays_scale_up(self):
        """host_count 1 without the scaleout attribute: Scale-Up inferred
        from topology, no false scale-out."""
        result = _detect(
            _parsed(
                saphana_resource=None,
                saphana_controller=None,
                saphana_topology=None,
                node_count="3",
                site_hosts_count="1",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"


class TestScaleUpExtraNodeMessages:
    def test_extra_node_without_constraints_is_additional(self):
        result = _detect(
            _parsed(
                node_count="3",
                clone_max="2",
                majority_maker=None,
                majority_maker_node=None,
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert "additional node(s)" in result.message

    def test_fewer_nodes_than_clone_max_is_plain_message(self):
        """node_count 1 with clone_max 2: no extra-node phrasing."""
        result = _detect(
            _parsed(
                node_count="1",
                clone_max="2",
            )
        )
        assert result.details["cluster_type"] == "Scale-Up"
        assert "additional node" not in result.message
        assert "app server" not in result.message


class TestUnreadableCountsAreVisible:
    """R2 (review): parse fallbacks default visibly in the debug log."""

    def test_unreadable_clone_max_assumes_scale_up_and_logs(self, caplog):
        import logging

        with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.rules.handlers.detection"):
            r = _detect(_parsed(clone_max="two", node_count="x"))
        assert r.details["cluster_type"] == "Scale-Up"
        assert "unreadable clone-max 'two', assuming 2 (Scale-Up)" in caplog.text
        assert "unreadable node count 'x'" in caplog.text
