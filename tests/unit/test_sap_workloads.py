"""SAP workload classification - the extension seam for SAP Application
Server (ASCS/ERS) clusters.

The tool is HANA-shaped today: CHK_CLUSTER_TYPE detects Scale-Up vs
Scale-Out (both HANA topologies), and a pure ASCS/ERS pacemaker cluster
is neither. Before SAP application clusters can be supported (SAPInstance/
SAPStartSrv resources, ENSA1/ENSA2, cost-optimized mixed clusters), the
architecture needs a workload dimension beside the topology dimension:

- a pure detection helper (what SAP workload does this cluster carry?)
- an engine-level `_detected_workloads` set + `workload_filter` on rules
  (mirroring topology_filter; None = all workloads - existing rules keep
  running unchanged)
- gate registrations for both workload kinds
- wiring into post_config_phase1 so the run sets workloads from the
  pcs resource configuration

Detection shapes from the RHEL for SAP Solutions docs (SAPInstance/SAPStartSrv
agents, IS_ERS parameter on ERS resources) and from the real TDC capture;
cost-optimized clusters (HANA system replication + ASCS/ERS in ONE
cluster) are why this is a SET, not an enum.
"""

import json
from pathlib import Path


from sap_cluster_checks.lib.sap_workloads import (
    WORKLOAD_SAP_APP,
    WORKLOAD_SAP_HANA,
    detect_workloads,
)


def test_schema_allows_workload_filter():
    schema = json.loads(
        (Path(__file__).resolve().parent.parent.parent / "schema" / "rule.schema.json").read_text()
    )
    props = schema["properties"]
    assert "workload_filter" in props, "schema and engine features move together"
    # the workload kinds are enumerated in the schema
    entries = props["workload_filter"]["anyOf"]
    flat: set = set()
    for entry in entries:
        if "enum" in entry:
            flat.update(entry["enum"])
        elif "items" in entry and "enum" in entry["items"]:
            flat.update(entry["items"]["enum"])
    assert flat == {WORKLOAD_SAP_HANA, WORKLOAD_SAP_APP}


class TestDetectWorkloads:
    def test_hana_only_cluster(self):
        fixture = (Path(__file__).parent / "fixtures" / "pcs_config_tdc_rhel10.txt").read_text()
        workloads = detect_workloads(fixture)
        assert workloads == {WORKLOAD_SAP_HANA}

    def test_app_only_ascs_ers_cluster(self):
        # SAPInstance + SAPStartSrv agents (resource-agents-sap), IS_ERS
        # marks the ERS resource - from the RHEL for SAP Solutions
        # NetWeaver/S4 application server HA docs
        app_cluster = (
            "Resources:\n"
            "  Resource: rsc_sapstartsrv_S4H (class=ocf provider=heartbeat type=SAPStartSrv)\n"
            "    Attributes: S4H_ASCS20_s4ascs\n"
            "  Resource: rsc_S4H_ASCS20 (class=ocf provider=heartbeat type=SAPInstance)\n"
            "    Attributes: rsc-ascs-attrs\n"
            "      InstanceName=S4H_ASCS20_s4ascs\n"
            "      START_PROFILE=/sapmnt/S4H/profile/S4H_ASCS20_s4ascs\n"
            "  Resource: rsc_S4H_ERS21 (class=ocf provider=heartbeat type=SAPInstance)\n"
            "    Attributes: rsc-ers-attrs\n"
            "      InstanceName=S4H_ERS21_s4hers\n"
            "      IS_ERS=true\n"
        )
        assert detect_workloads(app_cluster) == {WORKLOAD_SAP_APP}

    def test_cost_optimized_cluster_is_both(self):
        # RHEL "cost-optimized S/4HANA" doc: HANA system replication AND
        # ASCS/ERS in the same cluster - the set carries both
        fixture = (Path(__file__).parent / "fixtures" / "pcs_config_tdc_rhel10.txt").read_text()
        mixed = fixture + (
            "  Resource: rsc_S4D_ASCS00 (class=ocf provider=heartbeat type=SAPInstance)\n"
            "    Attributes: ascs\n"
            "      InstanceName=S4D_ASCS00_s4dascs\n"
        )
        assert detect_workloads(mixed) == {WORKLOAD_SAP_HANA, WORKLOAD_SAP_APP}

    def test_plain_cluster_is_no_sap_workload(self):
        # negative: a pacemaker cluster without SAP resources is neither
        plain = (
            "Resources:\n"
            "  Resource: vip_primary (class=ocf provider=heartbeat type=IPaddr2)\n"
            "    Attributes: attrs\n"
            "      ip=10.0.0.5\n"
        )
        assert detect_workloads(plain) == set()

    def test_garbage_and_empty_input(self):
        assert detect_workloads("") == set()
        assert detect_workloads(None) == set()
        assert detect_workloads("complete garbage %%%") == set()


class TestEngineWorkloadFilter:
    def _rule(self, workload_filter=None):
        from sap_cluster_checks.rules.engine import RuleDefinition

        return RuleDefinition(
            check_id="CHK_TEST",
            description="test",
            severity="WARNING",
            source_definitions={"live_cmd": "true"},
            parser={"type": "regex", "search_patterns": []},
            validation_logic={"expectations": []},
            workload_filter=workload_filter,
        )

    def _engine(self, workloads):
        from sap_cluster_checks.rules.engine import RulesEngine

        engine = RulesEngine()
        engine.set_detected_workloads(workloads)
        return engine

    def _local_node(self):
        # hermetic: live_cmd 'true' runs through run_local_shell
        return {"node1": {"preferred_method": "local"}}

    def test_filtered_rule_skips_other_workload(self):
        engine = self._engine({WORKLOAD_SAP_HANA})
        results = engine.run_check(
            self._rule(workload_filter=[WORKLOAD_SAP_APP]), self._local_node()
        )
        assert results[0].status.name == "SKIPPED"
        assert "Not applicable" in results[0].message
        assert "sap_hana" in results[0].message, "the skip says what WAS detected"

    def test_filtered_rule_runs_own_workload(self):
        engine = self._engine({WORKLOAD_SAP_APP})
        results = engine.run_check(self._rule(workload_filter=WORKLOAD_SAP_APP), self._local_node())
        assert results[0].status.name != "SKIPPED"

    def test_null_filter_runs_always(self):
        # the compatibility seam: existing HANA rules keep workload_filter
        # unset and run on every cluster exactly as before
        engine = self._engine({WORKLOAD_SAP_HANA})
        results = engine.run_check(self._rule(), self._local_node())
        assert results[0].status.name != "SKIPPED"

    def test_fitler_runs_on_any_detected_workload(self):
        # cost-optimized cluster: a sap_hana rule and a sap_app rule both
        # get their shot because the set carries both workloads
        engine = self._engine({WORKLOAD_SAP_HANA, WORKLOAD_SAP_APP})
        hana_results = engine.run_check(
            self._rule(workload_filter=WORKLOAD_SAP_HANA), self._local_node()
        )
        app_results = engine.run_check(
            self._rule(workload_filter=WORKLOAD_SAP_APP), self._local_node()
        )
        assert hana_results[0].status.name != "SKIPPED"
        assert app_results[0].status.name != "SKIPPED"

    def test_reset_run_state_clears_workloads(self):
        from sap_cluster_checks.rules.engine import RulesEngine

        engine = RulesEngine()
        engine.set_detected_workloads({WORKLOAD_SAP_HANA})
        engine.reset_run_state()
        assert engine.get_detected_workloads() == set()


class TestCheckObjectAndGate:
    def test_check_carries_workloads_and_gates_exist(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        assert check._detected_workloads == set()

        # gates for future app-cluster rules, registered like the HANA
        # gates (late-binding lambdas)
        check._detected_workloads = {WORKLOAD_SAP_APP}
        assert check._gate_registry.evaluate("sap_app_workload") is True
        assert check._gate_registry.evaluate("sap_hana_workload") is False
        check._detected_workloads = {WORKLOAD_SAP_HANA}
        assert check._gate_registry.evaluate("sap_hana_workload") is True
        assert check._gate_registry.evaluate("sap_app_workload") is False


class TestConfigPhaseWiring:
    def test_post_config_phase1_sets_workloads_from_resource_config(self, tmp_path, monkeypatch):
        # the run flow: after the config phase, workloads are derived
        # from the (P3-cached) resource configuration and set on both
        # the check object and the engine
        from sap_cluster_checks.cli import ClusterHealthCheck
        from sap_cluster_checks.lib.steps import post_config_phase1
        from sap_cluster_checks.rules import engine as engine_mod

        tdc_text = (Path(__file__).parent / "fixtures" / "pcs_config_tdc_rhel10.txt").read_text()

        class _FakeSummaryParser:
            @classmethod
            def from_sosreport(cls, sos_path):
                return cls

            @classmethod
            def from_live_system(cls):
                return None

            @classmethod
            def is_available(cls):
                return True

            @classmethod
            def get_report_summary(cls):
                return {"available": True, "raw_output": tdc_text}

        monkeypatch.setattr(engine_mod, "CIBParser", _FakeSummaryParser)

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        check.access_config = None

        class _Engine:
            _detected_workloads = set()
            _detected_topology = None

            def set_detected_workloads(self, workloads):
                self._detected_workloads = set(workloads)

            def set_detected_topology(self, topology):
                self._detected_topology = topology

            def set_access_config(self, access_config):
                pass

            def get_cluster_resources_config(self):
                return {"available": True, "raw_output": tdc_text}

        check.rules_engine = _Engine()

        # config phase results: no CHK_CLUSTER_TYPE (topology None),
        # workload detection must still work from the resource config
        post_config_phase1(check, results=[])

        assert check._detected_workloads == {WORKLOAD_SAP_HANA}
        assert check.rules_engine._detected_workloads == {WORKLOAD_SAP_HANA}
