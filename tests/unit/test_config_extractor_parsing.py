"""ConfigExtractor constraint/meta/property parsing against real pcs shapes.

Review Round 2 backlog, Batch 1 (parsing family):

- C1: pcs 0.11+ prints 'Order Constraints:' (not 'Ordering Constraints:').
      On RHEL 10 'pcs config' the constraint block is followed by further
      unindented top-level sections ('Alerts:', 'Resources Defaults:',
      'Operations Defaults:', 'Cluster Properties:') which must not leak
      into the constraint lists.
- C2: constraint selectors use 16-char truncated ANGI resource names
      (rsc_SAPHanaCon_*) or regex patterns ('.*SAPHana.*'); literal
      'SAPHanaController' substring checks never fire on those.
      constraints['majority_maker'] is documented as 'only set if
      clone-max >= 4 (Scale-Out)' but was never set at all.
- C37: a resource's 'Meta Attributes:' header contains the substring
      'Attributes:' and must not open the instance-attribute section;
      property parsing must stop at the plural 'Resources Defaults:'.

The RHEL 10 fixture is a trimmed capture from the TDC scale-out cluster
(sosreport-tdc1hana01, 2026-12-11): 6 HANA nodes, clone-max=6, majority
maker tdcmm01 avoided by '.*SAPHana.*' and '.*vip_.*' patterns.
"""

from pathlib import Path

from sap_cluster_checks.lib.config_extractor import ConfigExtractor

FIXTURES = Path(__file__).parent / "fixtures"


def _extract(pcs_config_text):
    """Run ConfigExtractor over a pcs config text via its sosreport path."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        pcs_dir = Path(tmp) / "sos_commands" / "pacemaker"
        pcs_dir.mkdir(parents=True)
        (pcs_dir / "pcs_config").write_text(pcs_config_text)
        extractor = ConfigExtractor.from_sosreport(tmp)
        assert extractor is not None, "from_sosreport must find the pcs_config file"
        return extractor.get_config()


def _extract_fixture(name):
    return _extract((FIXTURES / name).read_text())


# Inline: 16-char truncated named selectors (12-char ANGI agent names are
# cut to SAPHanaCon/SAPHanaTop by the Pacemaker 16-char resource limit)
TRUNCATED_SELECTORS = """Cluster Name: rh1_clu
Corosync Nodes:
 ndc1hana01 ndc1hana02 ndc1hana03
Pacemaker Nodes:
 ndc1hana01 ndc1hana02 ndc1hana03

Resources:
  Clone: cln_SAPHanaCon_RH1_HDB02
    Meta Attributes: cln_SAPHanaCon_RH1_HDB02-meta_attributes
      clone-max=3
    Resource: rsc_SAPHanaCon_RH1_HDB02 (class=ocf provider=heartbeat type=SAPHanaController)
      Attributes: rsc_SAPHanaCon_RH1_HDB02-instance_attributes
        SID=RH1
        InstanceNumber=02
  Clone: cln_SAPHanaTop_RH1_HDB02
    Meta Attributes: cln_SAPHanaTop_RH1_HDB02-meta_attributes
      clone-max=3
    Resource: rsc_SAPHanaTop_RH1_HDB02 (class=ocf provider=heartbeat type=SAPHanaTopology)
      Attributes: rsc_SAPHanaTop_RH1_HDB02-instance_attributes
        SID=RH1
        InstanceNumber=02

Location Constraints:
  resource 'rsc_SAPHanaCon_RH1_HDB02' avoids node 'ndc1hana03' with score INFINITY
  resource 'rsc_SAPHanaTop_RH1_HDB02-cluster' avoids node 'ndc1hana03' with score INFINITY
Colocation Constraints:
Ordering Constraints:
"""

# Inline: properties section followed by the modern plural defaults
# section - the boundary case the singular-only stop condition misses
PROPS_BEFORE_PLURAL_DEFAULTS = """Cluster Name: mixed_layout

Cluster Properties:
  no-quorum-policy=stop
  stonith-enabled=true
  dc-version=2.1.7-5.2.el9_4-0f7f88312
  cluster-infrastructure=corosync

Resources Defaults:
  Meta Attrs: rsc_defaults-meta_attributes
    migration-threshold=5000
    resource-stickiness=1000

Operations Defaults:
  Meta Attrs: op_defaults-meta_attributes
    timeout=600
"""

# Inline: scale-up cluster (clone-max=2) with an app-server node avoided
# by full-name selectors - excluded node detected, but no majority maker
SCALE_UP_APP_SERVER = """Cluster Name: ha1_clu
Corosync Nodes:
 node1 node2 appserver1
Pacemaker Nodes:
 node1 node2 appserver1

Resources:
  Clone: cln_SAPHanaTop_HA1_00
    Meta Attributes: cln_SAPHanaTop_HA1_00-meta_attributes
      clone-max=2
    Resource: rsc_SAPHanaTop_HA1_00 (class=ocf provider=heartbeat type=SAPHanaTopology)
      Attributes: rsc_SAPHanaTop_HA1_00-instance_attributes
        SID=HA1
        InstanceNumber=00
  Clone: cln_SAPHanaCon_HA1_00
    Meta Attributes: cln_SAPHanaCon_HA1_00-meta_attributes
      clone-max=2
    Resource: rsc_SAPHanaCon_HA1_00 (class=ocf provider=heartbeat type=SAPHanaController)
      Attributes: rsc_SAPHanaCon_HA1_00-instance_attributes
        SID=HA1
        InstanceNumber=00
        AUTOMATED_REGISTER=true
        PREFER_SITE_TAKEOVER=true
        DUPLICATE_PRIMARY_TIMEOUT=7200

Location Constraints:
  resource 'cln_SAPHanaTopology_HA1_00-clone' avoids node 'appserver1' with score INFINITY
  resource 'cln_SAPHanaController_HA1_00-clone' avoids node 'appserver1' with score INFINITY
Colocation Constraints:
Ordering Constraints:
"""


class TestOrderConstraintSections:
    def test_rhel10_order_header_lands_in_order_list(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        order = config["constraints"]["order"]
        order_text = "\n".join(order)
        assert "start resource 'cln_SAPHanaTop_S4D_HDB00'" in order_text, (
            "pcs 0.11+ prints 'Order Constraints:' - the order constraint "
            "must be classified into constraints['order']"
        )
        assert "symmetrical=0" in order_text, (
            "order constraint sub-attributes belong to the order list"
        )

    def test_rhel10_order_not_flooded_into_colocation(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        colocation_text = "\n".join(config["constraints"]["colocation"])
        assert "start resource" not in colocation_text, (
            "order constraints must not land in the colocation list on RHEL 10 pcs output"
        )

    def test_rhel10_later_sections_do_not_flood_colocation(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        # Everything after 'Colocation Constraints:' in the RHEL 10 layout:
        # order constraints, Alerts, Resources Defaults, Operations
        # Defaults, and Cluster Properties content.
        all_constraints = "\n".join(
            config["constraints"]["location"]
            + config["constraints"]["colocation"]
            + config["constraints"]["order"]
        )
        assert "alert_uptime_threshold" not in all_constraints, (
            "Alerts: section content must not leak into the constraints"
        )
        assert "migration-threshold" not in all_constraints, (
            "Resources Defaults: content must not leak into the constraints"
        )
        assert "cluster-infrastructure" not in all_constraints, (
            "Cluster Properties: content must not leak into the constraints"
        )

    def test_legacy_ordering_header_still_parsed(self):
        # pcs <= 0.10 spelling (fixture from the legacy-format corpus)
        config = _extract_fixture("pcs_constraint_output.txt")
        order_text = "\n".join(config["constraints"]["order"])
        assert len(config["constraints"]["order"]) >= 1 and order_text.strip(), (
            "the legacy 'Ordering Constraints:' header must keep working"
        )


class TestMajorityMakerConstraints:
    def test_tdc_scale_out_pattern_constraints(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        constraints = config["constraints"]
        assert config["sap_hana"]["clone_max"] == 6, (
            "every real pcs layout prints the clone's Meta Attributes "
            "block BEFORE the enclosed Resource: line - clone-max must "
            "still be extracted once the clone type is known"
        )
        assert constraints["hana_excluded_node"] == "tdcmm01", (
            "'.*SAPHana.*' pattern avoids must classify as "
            "SAPHanaTopology AND SAPHanaController exclusions"
        )
        assert constraints["majority_maker"] == "tdcmm01", (
            "in a clone-max=6 scale-out the excluded node is the majority "
            "maker; the field is documented as 'only set if clone-max >= 4'"
        )

    def test_scale_up_excluded_node_is_not_majority_maker(self):
        config = _extract(SCALE_UP_APP_SERVER)
        constraints = config["constraints"]
        assert config["sap_hana"]["clone_max"] == 2
        assert constraints["hana_excluded_node"] == "appserver1", (
            "full-name selectors keep working for legacy output"
        )
        assert constraints["majority_maker"] is None, (
            "a clone-max=2 scale-up excluded node is an app server, not a majority maker"
        )

    def test_truncated_named_selectors_classified(self):
        config = _extract(TRUNCATED_SELECTORS)
        assert config["constraints"]["hana_excluded_node"] == "ndc1hana03", (
            "16-char truncated resource names (rsc_SAPHanaCon_...) must be "
            "recognized as SAPHanaController/SAPHanaTopology exclusions"
        )


class TestResourceMetaAttributes:
    def test_resource_meta_not_in_instance_attributes(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        controller = config["sap_hana"]["controller"]
        assert "priority" not in controller["attributes"], (
            "'Meta Attributes:' contains the substring 'Attributes:' - the "
            "meta header must not extend the instance-attribute section, "
            "so priority=100 must not appear in instance attributes"
        )
        # the real instance attributes are still there
        assert controller["attributes"]["SID"] == "S4D"
        assert controller["attributes"]["AUTOMATED_REGISTER"] == "false"

    def test_resource_meta_attributes_stored(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        controller = config["sap_hana"]["controller"]
        assert controller["meta_attributes"].get("priority") == "100", (
            "resource meta attributes must be captured separately in meta_attributes"
        )


class TestPropertySectionBoundary:
    def test_properties_stop_at_plural_resources_defaults(self):
        config = _extract(PROPS_BEFORE_PLURAL_DEFAULTS)
        properties = config["properties"]
        assert "no-quorum-policy" in properties, "real properties still parse"
        assert "migration-threshold" not in properties, (
            "pcs >= 0.11 prints 'Resources Defaults:' (plural) - the "
            "property parser must stop there, not swallow the defaults"
        )
        assert "resource-stickiness" not in properties

    def test_rhel10_trailing_properties_still_parse(self):
        # RHEL 10 layout: 'Cluster Properties:' is the LAST section
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        assert config["properties"]["stonith-enabled"] == "True"
        assert config["stonith"]["enabled"] is True, (
            "stonith-enabled=True (pcs 3.0 quirks-case) must map to True"
        )
        assert config["properties"]["dc-version"].startswith("3.0.1")
        assert config["cluster"]["pacemaker_version"] == "3.0.1"
        assert config["cluster"]["rhel_version"] == "RHEL 10"


class TestMultiValueConstraintFields:
    """C13 (Review Round 2): more than one node can be excluded from
    HANA. The plural fields carry them all; the legacy singulars keep
    the first (sorted)."""

    def test_two_excluded_nodes_collected(self):
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        # The TDC capture avoids tdcmm01 only; extend with a second
        # avoided node to pin the plural collection
        text = (FIXTURES / "pcs_config_tdc_rhel10.txt").read_text()
        second = (
            "  resource pattern '.*SAPHana.*' avoids node 'tdcmm02' "
            "with score INFINITY (id: avoid-tdcmm02)\n"
            "    resource-discovery=never\n"
        )
        anchor = "  resource pattern '.*vip_.*' avoids node 'tdcmm01' "
        idx = text.index(anchor)
        line_end = text.index("\n", idx) + 1
        # also skip the resource-discovery line of the vip constraint
        line_end = text.index("\n", line_end) + 1
        config = _extract(text[:line_end] + second + text[line_end:])

        constraints = config["constraints"]
        assert set(constraints["hana_excluded_nodes"]) == {"tdcmm01", "tdcmm02"}
        assert constraints["hana_excluded_node"] == "tdcmm01", "legacy singular = first sorted"
        assert set(constraints["majority_makers"]) == {"tdcmm01", "tdcmm02"}, (
            "clone-max=6 scale-out: both excluded nodes are majority makers in the plural field"
        )
        assert constraints["majority_maker"] == "tdcmm01"


class TestVipNamePatterns:
    """C30 (Review Round 2): the primary-VIP regex required
    '^vip_<SID>_<digits>$' - real clusters name their VIPs
    rsc_vip_<SID>_<INST>_primary, rsc_ip_<SID>..., vip_<SID>_<INST> and
    suffixed variants. All of them were silently dropped from
    sap_hana.virtual_ip."""

    def test_tdc_real_vip_names_detected(self):
        # The TDC RHEL 10 capture has rsc_vip_S4D_HDB00_primary (first)
        # and rsc_vip_S4D_HDB00_readonly - the primary must win
        config = _extract_fixture("pcs_config_tdc_rhel10.txt")
        assert config["sap_hana"].get("virtual_ip") == "192.168.100.124", (
            "rsc_vip_* names are the SAP-role convention on real "
            "clusters - the ^vip_ regex never matched them"
        )
        assert config["sap_hana"].get("vip_resource") == "rsc_vip_S4D_HDB00_primary"
        # readonly must NOT overwrite the primary VIP (first-wins)
        assert config["sap_hana"]["virtual_ip"] == "192.168.100.124"

    def test_rsc_ip_names_count_as_vips(self):
        config = _extract(
            "Resources:\n"
            "  Resource: rsc_ip_HA1_00 (class=ocf provider=heartbeat type=IPaddr2)\n"
            "    Attributes: rsc_ip_HA1_00-instance_attributes\n"
            "      ip=10.1.2.3\n"
            "      cidr_netmask=24\n"
        )
        assert config["sap_hana"].get("virtual_ip") == "10.1.2.3"
        assert config["sap_hana"].get("vip_resource") == "rsc_ip_HA1_00"

    def test_legacy_vip_name_still_works(self):
        # regression: the classic vip_S4D_HDB00 shape keeps working
        config = _extract(
            "Resources:\n"
            "  Resource: vip_S4D_HDB00 (class=ocf provider=heartbeat type=IPaddr2)\n"
            "    Attributes: vip_attrs\n"
            "      ip=192.168.5.231\n"
            "      cidr_netmask=24\n"
            "  Clone: cln_SAPHanaCon_S4D_HDB00\n"
            "    Meta Attributes: x\n"
            "      clone-max=2\n"
            "    Resource: rsc_SAPHanaCon_S4D_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)\n"
            "      Attributes: inst\n"
            "        SID=S4D\n"
        )
        assert config["sap_hana"].get("virtual_ip") == "192.168.5.231"
        assert config["sap_hana"].get("sid") == "S4D"


# F8 (external audit 2026-12-16): a multi-SID cluster has one
# SAPHanaController per SID. The old last-wins flat fields silently
# replaced the primary (HA1/00) with the last resource (HA2/02), and
# downstream checks validated HA1's cluster against HA2's values.
MULTI_SID_CONFIG = """Cluster Name: multi_sid
Corosync Nodes:
 node1 node2
Pacemaker Nodes:
 node1 node2

Resources:
  Clone: cln_SAPHanaCon_HA1_HDB00
    Meta Attributes: cln_SAPHanaCon_HA1_HDB00-meta_attributes
      clone-max=2
    Resource: rsc_SAPHanaCon_HA1_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)
      Attributes: rsc_SAPHanaCon_HA1_HDB00-instance_attributes
        SID=HA1
        InstanceNumber=00
        AUTOMATED_REGISTER=true
        PREFER_SITE_TAKEOVER=true
        DUPLICATE_PRIMARY_TIMEOUT=7200
  Clone: cln_SAPHanaCon_HA2_HDB02
    Meta Attributes: cln_SAPHanaCon_HA2_HDB02-meta_attributes
      clone-max=4
    Resource: rsc_SAPHanaCon_HA2_HDB02 (class=ocf provider=heartbeat type=SAPHanaController)
      Attributes: rsc_SAPHanaCon_HA2_HDB02-instance_attributes
        SID=HA2
        InstanceNumber=02
        AUTOMATED_REGISTER=false
"""


class TestF8MultiSid:
    def test_flat_fields_describe_the_first_controller(self):
        config = _extract(MULTI_SID_CONFIG)
        hana = config["sap_hana"]
        assert hana["sid"] == "HA1", "the FIRST controller owns the flat fields"
        assert hana["instance_number"] == "00"
        assert hana["automated_register"] is True
        assert hana["prefer_site_takeover"] is True
        assert hana["duplicate_primary_timeout"] == 7200
        assert hana["resource_name"] == "rsc_SAPHanaCon_HA1_HDB00"

    def test_every_resource_is_kept_by_name(self):
        config = _extract(MULTI_SID_CONFIG)
        resources = config["sap_hana"]["resources"]
        assert set(resources) == {
            "rsc_SAPHanaCon_HA1_HDB00",
            "rsc_SAPHanaCon_HA2_HDB02",
        }
        assert resources["rsc_SAPHanaCon_HA1_HDB00"]["attributes"]["SID"] == "HA1"
        assert resources["rsc_SAPHanaCon_HA2_HDB02"]["attributes"]["SID"] == "HA2"
        assert resources["rsc_SAPHanaCon_HA2_HDB02"]["attributes"]["AUTOMATED_REGISTER"] == "false"
        assert resources["rsc_SAPHanaCon_HA2_HDB02"]["clone_name"] == "cln_SAPHanaCon_HA2_HDB02"

    def test_owner_clone_wins_the_flat_clone_fields(self):
        """clone-max=4 (HA2's clone) must not overwrite HA1's clone-max=2."""
        config = _extract(MULTI_SID_CONFIG)
        assert config["sap_hana"]["clone_max"] == 2

    def test_single_sid_unchanged(self):
        single = MULTI_SID_CONFIG.split("  Clone: cln_SAPHanaCon_HA2_HDB02")[0] + "\n"
        config = _extract(single)
        hana = config["sap_hana"]
        assert hana["sid"] == "HA1"
        assert hana["clone_max"] == 2
        assert set(hana["resources"]) == {"rsc_SAPHanaCon_HA1_HDB00"}


class TestR6ImplausibleCloneMax:
    def test_bad_clone_max_drops_the_field_not_the_extraction(self, caplog):
        """R-6 (re-review 2026-12-17): an unguarded int(clone-max) on
        untrusted sosreport content raised ValueError and from_sosreport
        returned None - SID, VIP and stonith were all lost over one odd
        field. The field is dropped with a warning, the rest survives."""
        import logging

        bad = MULTI_SID_CONFIG.replace("clone-max=2", "clone-max=two", 1)
        assert "clone-max=two" in bad, "fixture anchor"
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.lib.config_extractor"):
            config = _extract(bad)
        hana = config["sap_hana"]
        assert hana["sid"] == "HA1", "the extraction survives"
        assert "clone_max" not in hana or hana["clone_max"] != "two"
        assert "implausible" in caplog.text and "clone-max" in caplog.text


class TestC13MultipleStonithDevices:
    MULTI_STONITH = """Cluster Name: clu
Resources:
  Resource: fence_ipmi_a (class=stonith type=fence_ipmilan)
    Attributes: a
      ip=10.0.0.1
      username=admin
      pcmk_host_map=node1:10.0.1.1;node2:10.0.1.2
  Resource: fence_ipmi_b (class=stonith type=fence_ipmilan)
    Attributes: b
      ip=10.0.0.2
      username=other
      pcmk_host_map=node3:10.0.2.3
"""

    def test_every_device_is_kept_and_the_first_owns_the_flat_fields(self):
        """C13 (follow-up review): with several fence devices the flat
        stonith keys silently took the LAST device's value. All devices
        are stored; the first owns the flat keys (F8 first-wins rule)."""
        config = _extract(self.MULTI_STONITH)
        stonith = config["stonith"]
        assert stonith["device"] == "fence_ipmi_a", "the first device owns the flat key"
        assert stonith["type"] == "fence_ipmilan"
        assert stonith["ip"] == "10.0.0.1"
        assert stonith["pcmk_host_map"] == "node1:10.0.1.1;node2:10.0.1.2"
        assert stonith["host_map"] == {"node1": "10.0.1.1", "node2": "10.0.1.2"}
        devices = stonith["devices"]
        assert [d["name"] for d in devices] == ["fence_ipmi_a", "fence_ipmi_b"]
        assert devices[1]["attributes"]["ip"] == "10.0.0.2"
        assert devices[1]["host_map"] == {"node3": "10.0.2.3"}, "second device keeps its own map"

    def test_single_device_unchanged(self):
        single = self.MULTI_STONITH.split("  Resource: fence_ipmi_b")[0] + "\n"
        config = _extract(single)
        assert config["stonith"]["device"] == "fence_ipmi_a"
        assert len(config["stonith"]["devices"]) == 1
