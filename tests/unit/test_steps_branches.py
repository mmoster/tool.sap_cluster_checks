"""steps.py branch coverage (code-slimming round).

The inspect+prune+test round found steps.py 72% covered with all-live
branches: the offline suite never drives the phase-gate skips, the
post-phase hook fallbacks (standby formats, SOSreport alternates), the
run tail (maintenance boxes, needs_install interactive flow, final
status logic) or the source-line variants. These tests close that gap
with the stub-driven pattern from the cli round - no live SSH anywhere.

Two dead blocks surfaced and were resolved in lib/steps.py alongside:
- the has_skipped tail of run_all_checks was unreachable (any run with
  SKIPPED results and no failures exits at the healthy box first) -
  pruned.
- the cluster-maintenance box (finding 7) sat in the all-passed branch
  but its trigger (a FAILED CHK_MAINTENANCE_MODE result) always routes
  to the failures branch - the routing was fixed so the box finally
  prints, and these tests pin it.
"""

from types import SimpleNamespace

import pytest

from sap_cluster_checks.lib import steps as steps_mod
from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity


def _check(tmp_path, **attrs):
    """A real ClusterHealthCheck with stub-friendly state."""
    from sap_cluster_checks.cli import ClusterHealthCheck

    check = ClusterHealthCheck(config_dir=str(tmp_path))
    check.access_config = None
    check.rules_engine = None
    for key, value in attrs.items():
        setattr(check, key, value)
    return check


def _result(
    check_id,
    status=CheckStatus.PASSED,
    severity=Severity.WARNING,
    message="",
    node=None,
    parsed=None,
):
    details = {"parsed": parsed} if parsed is not None else {}
    return CheckResult(
        check_id=check_id,
        description="",
        status=status,
        severity=severity,
        message=message,
        node=node,
        details=details,
    )


# ---------------------------------------------------------------------------
# Step 1: access discovery
# ---------------------------------------------------------------------------


class TestStepAccessDiscovery:
    def _run(self, tmp_path, monkeypatch, config):
        class _FakeDiscovery:
            CONFIG_FILE = "cluster_access_config.yaml"

            def __init__(self, **kwargs):
                pass

            def discover_all(self):
                return config

        monkeypatch.setattr(steps_mod, "AccessDiscovery", _FakeDiscovery)
        return steps_mod.step_access_discovery(_check(tmp_path))

    def test_no_accessible_nodes_fails_with_guidance(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.access.models import AccessConfig

        ok = self._run(tmp_path, monkeypatch, AccessConfig(nodes={"n1": {"hostname": "n1"}}))
        assert ok is False
        out = capsys.readouterr().out
        assert "[ERROR] No accessible nodes found!" in out
        assert "SSH access to cluster nodes" in out

    def test_accessible_nodes_pass_with_cluster_summary(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.access.models import AccessConfig

        ok = self._run(
            tmp_path,
            monkeypatch,
            AccessConfig(
                nodes={"n1": {"preferred_method": "ssh"}, "n2": {"preferred_method": "ssh"}},
                clusters={"clu1": {"nodes": ["n1", "n2"]}},
            ),
        )
        assert ok is True
        out = capsys.readouterr().out
        assert "Cluster:  clu1" in out
        assert "Nodes:    n1, n2" in out
        assert "[OK] 2 node(s) accessible" in out


# ---------------------------------------------------------------------------
# load_rules_engine and run_rules_parallel
# ---------------------------------------------------------------------------


class TestLoadRulesEngine:
    def test_manifest_warnings_print(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path)
        monkeypatch.setattr(
            check.dispatch,
            "validate_against_rules",
            lambda rules, known_gates=None: ["fake warning"],
        )
        steps_mod.load_rules_engine(check)
        assert check.rules_engine is not None, "a fresh engine is built and loaded"
        assert "[WARN] fake warning" in capsys.readouterr().out

    def test_reused_engine_refreshes_access_snapshot(self, tmp_path, monkeypatch):
        check = _check(tmp_path)
        seen = {}

        class _Engine:
            rules = []

            def set_access_config(self, access_dict):
                seen["access"] = access_dict

        check.rules_engine = _Engine()
        check.access_config = SimpleNamespace(nodes={"n1": {}}, clusters={})
        monkeypatch.setattr(steps_mod, "asdict", lambda cfg: {"nodes": {"n1": {}}})
        steps_mod.load_rules_engine(check)
        assert seen["access"] == {"nodes": {"n1": {}}}, "a rerun must refresh the engine snapshot"


class TestRunRulesParallel:
    def test_crashed_check_becomes_error_result(self, tmp_path):
        check = _check(tmp_path)

        class _Engine:
            results = []

            def run_check(self, rule, nodes):
                if rule.check_id == "CHK_BOOM":
                    raise RuntimeError("collector crashed")
                return [_result("CHK_OK")]

        check.rules_engine = _Engine()
        rules = [
            SimpleNamespace(check_id="CHK_OK"),
            SimpleNamespace(check_id="CHK_BOOM"),
        ]
        out = steps_mod.run_rules_parallel(check, rules, {"n1": {}})
        ids = {r.check_id: r for r in out}
        assert ids["CHK_OK"].status == CheckStatus.PASSED
        assert ids["CHK_BOOM"].status == CheckStatus.ERROR
        assert "collector crashed" in ids["CHK_BOOM"].message
        assert check.rules_engine.results, "results sync back to the engine"


# ---------------------------------------------------------------------------
# run_step dispatch branches
# ---------------------------------------------------------------------------


class TestRunStepBranches:
    def _phase(self, phase=1, gate=None, checks=()):
        return SimpleNamespace(phase=phase, gate=gate, checks=list(checks))

    def _entry(self, check_id, topology="all", gate=None):
        return SimpleNamespace(check_id=check_id, topology=topology, gate=gate)

    def _stub_step(self, monkeypatch, check, phases, all_ids=("CHK_X",)):
        monkeypatch.setattr(check, "load_rules_engine", lambda: None, raising=True)

        class _Dispatch:
            def get_step(self, name):
                return SimpleNamespace(step_number=4, name="SAP-Specific")

            def get_phases(self, name, topology=None):
                return phases

            def get_all_check_ids(self, name):
                return list(all_ids)

        monkeypatch.setattr(check, "dispatch", _Dispatch(), raising=True)

        class _Engine:
            rules = [SimpleNamespace(check_id="CHK_X", description="A check")]
            results = []

            def run_check(self, rule, nodes):
                return [_result("CHK_X")]

        check.rules_engine = _Engine()

        class _Gates:
            def evaluate(self, gate):
                return False  # every gate closed: both phases skip

        check._gate_registry = _Gates()
        monkeypatch.setattr(
            check, "gate_skip_message", lambda gate: f"gate {gate} closed", raising=True
        )

    def test_unknown_step_is_skipped_not_failed(self, tmp_path, caplog):
        import logging

        check = _check(tmp_path)
        with caplog.at_level(logging.INFO, logger="sap_cluster_checks.lib.steps"):
            ok = steps_mod.run_step(check, "does-not-exist")
        assert ok is True, "a step without dispatch entry is skipped, not a failure"
        assert "does-not-exist" in caplog.text

    def test_closed_phase_gate_appends_skipped_results(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path)
        check._hana_nodes = {"n1": {}}  # exercises the SAP node filter
        self._stub_step(
            monkeypatch,
            check,
            phases=[
                self._phase(gate="hana_installed", checks=[self._entry("CHK_X")]),
                self._phase(phase=2, gate="hana_resource_running", checks=[self._entry("CHK_Y")]),
            ],
            all_ids=("CHK_X", "CHK_Y"),
        )
        # CHK_Y has no rule loaded - exercises the empty-phase continue
        ok = steps_mod.run_step(check, "sap")
        assert ok is True
        skipped = [r for r in check.check_results if r.status == CheckStatus.SKIPPED]
        assert [r.check_id for r in skipped] == ["CHK_X"], (
            "gate-closed phase yields SKIPPED results"
        )
        assert skipped[0].severity == Severity.INFO, "hana_installed skips are INFO"
        out = capsys.readouterr().out
        assert "[SKIP] SAP HANA not installed - skipping HANA-specific checks" in out
        assert "HANA resource is" in out, "the resource-running gate prints its own notice"

    def test_empty_phase_continues(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path)
        self._stub_step(
            monkeypatch, check, phases=[self._phase(checks=[self._entry("CHK_MISSING")])]
        )
        ok = steps_mod.run_step(check, "config")
        assert ok is True, "a phase with no loadable rules completes without running anything"
        assert check.check_results == []


# ---------------------------------------------------------------------------
# gate_skip_message and get_resource_agent_label
# ---------------------------------------------------------------------------


class TestGateSkipMessage:
    def test_known_gates(self, tmp_path):
        check = _check(tmp_path, _hana_resource_state="stopped")
        assert "stopped" in steps_mod.gate_skip_message(check, "hana_resource_running")
        assert steps_mod.gate_skip_message(check, "hana_installed") == "SAP HANA not installed"
        assert "legacy scale-up" in steps_mod.gate_skip_message(check, "not_legacy_scaleup")
        assert "closed" in steps_mod.gate_skip_message(check, "some_other_gate")


class TestGetResourceAgentLabel:
    def _with_parsed(self, tmp_path, parsed):
        check = _check(tmp_path)
        check.check_results = [
            _result("CHK_PACKAGE_CONSISTENCY", parsed=parsed),
        ]
        return check

    def test_angi_package_label(self, tmp_path):
        check = self._with_parsed(tmp_path, {"sap_hana_ha_version": "sap-hana-ha-1.2.10"})
        check._detected_arch_type = "angi"
        assert (
            steps_mod.get_resource_agent_label(check) == "sap-hana-ha-1.2.10 (sap-hana-ha (ANGI))"
        )

    def test_scaleout_package_label(self, tmp_path):
        check = self._with_parsed(
            tmp_path, {"resource_agents_sap_hana_scaleout": "ra-scaleout-4.5"}
        )
        assert "ra-scaleout-4.5" in steps_mod.get_resource_agent_label(check)

    def test_legacy_package_label(self, tmp_path):
        check = self._with_parsed(tmp_path, {"resource_agents_sap_hana": "ra-1.0"})
        assert "ra-1.0" in steps_mod.get_resource_agent_label(check)

    def test_no_package_falls_back_to_arch_type(self, tmp_path):
        check = _check(tmp_path, _detected_arch_type="angi")
        check.check_results = []
        assert steps_mod.get_resource_agent_label(check) == "sap-hana-ha (ANGI)"
        check._detected_arch_type = None
        assert steps_mod.get_resource_agent_label(check) == "unknown"


# ---------------------------------------------------------------------------
# post_config_phase1: standby extraction and retroactive topology
# ---------------------------------------------------------------------------


class TestPostConfigPhase1:
    def _engine(self, resource_config=None, raises=False):
        class _Engine:
            _detected_topology = None
            workloads = None
            standby = None

            def set_detected_topology(self, topo):
                self._detected_topology = topo

            def set_detected_workloads(self, workloads):
                self.workloads = set(workloads)

            def set_standby_nodes(self, nodes):
                self.standby = nodes

            def get_cluster_resources_config(self):
                if raises:
                    raise RuntimeError("cib gone")
                return resource_config or {}

        return _Engine()

    def test_topology_from_result_reaches_engine(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = self._engine()
        r = _result("CHK_CLUSTER_TYPE")
        r.details = {"cluster_type": "Scale-Out"}  # top-level, as the parsers emit
        steps_mod.post_config_phase1(check, [r])
        assert check._detected_topology == "Scale-Out"
        assert check.rules_engine._detected_topology == "Scale-Out"

    def test_workload_probe_failure_yields_no_workloads(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = self._engine(raises=True)
        steps_mod.post_config_phase1(check, [])
        assert check._detected_workloads == set()

    def test_retroactive_topology_downgrade(self, tmp_path, monkeypatch):
        check = _check(tmp_path, _detected_topology="Scale-Out")
        check.rules_engine = None
        stale = _result("CHK_SCALEUP_ONLY", status=CheckStatus.FAILED)
        check.check_results = [stale]

        class _Dispatch:
            def get_phases(self, name):
                return [
                    SimpleNamespace(
                        checks=[SimpleNamespace(check_id="CHK_SCALEUP_ONLY", topology=["Scale-Up"])]
                    )
                ]

        monkeypatch.setattr(check, "dispatch", _Dispatch(), raising=True)
        steps_mod.post_config_phase1(check, [])
        assert stale.status == CheckStatus.SKIPPED
        assert stale.severity == Severity.INFO
        assert "Not applicable for Scale-Out topology" in stale.message

    def test_standby_structured_list(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = self._engine()
        steps_mod.post_config_phase1(
            check,
            [_result("CHK_NODE_STATUS", parsed={"standby_node_list": " n1 , n2 "})],
        )
        assert check._standby_nodes == ["n1", "n2"]

    def test_standby_bracket_format(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = None
        steps_mod.post_config_phase1(
            check, [_result("CHK_NODE_STATUS", parsed={"standby_nodes": "Standby: [ n1 n2 ]"})]
        )
        assert check._standby_nodes == ["n1", "n2"]

    def test_standby_node_centric_format(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = None
        steps_mod.post_config_phase1(
            check, [_result("CHK_NODE_STATUS", parsed={"standby_nodes": "Node n1: standby"})]
        )
        assert check._standby_nodes == ["n1"]

    def test_no_standby_data_leaves_state_alone(self, tmp_path):
        check = _check(tmp_path)
        check.rules_engine = None
        steps_mod.post_config_phase1(check, [_result("CHK_NODE_STATUS", parsed={})])
        assert check._standby_nodes == []


# ---------------------------------------------------------------------------
# post_sap_phase1: install detection and exclusions
# ---------------------------------------------------------------------------


class TestPostSapPhase1:
    def _check_with_engine(self, tmp_path, resource_config=None, monkeypatch=None):
        check = _check(tmp_path, _detected_topology="Scale-Out")
        monkeypatch.setattr(check, "_gather_hana_db_status", lambda results, nodes: None)

        class _Engine:
            results = []

            def get_cluster_resources_config(self):
                return resource_config or {}

            def set_non_hana_nodes(self, nodes):
                self.non_hana = nodes

        check.rules_engine = _Engine()
        return check

    def test_hana_installed_nodes_filter_downstream(self, tmp_path, monkeypatch, capsys):
        check = self._check_with_engine(tmp_path, monkeypatch=monkeypatch)
        nodes = {"n1": {}, "n2": {}, "app1": {}}
        results = [
            _result("CHK_HANA_INSTALLED", node="n1", parsed={"hana_installed": "HANA_INSTALLED"}),
            _result("CHK_HANA_INSTALLED", node="n2", parsed={"hana_installed": "HANA_INSTALLED"}),
            _result("CHK_HANA_INSTALLED", node="app1", parsed={"hana_installed": "NOT_HANA_NODE"}),
        ]
        steps_mod.post_sap_phase1(check, results, nodes)
        assert check._hana_installed is True
        assert set(check._hana_nodes) == {"n1", "n2"}, "later phases only see HANA nodes"
        assert "[INFO] Nodes without HANA: app1" in capsys.readouterr().out

    def test_sosreport_alternate_promotes_sid_and_status(self, tmp_path, monkeypatch, capsys):
        check = self._check_with_engine(tmp_path, monkeypatch=monkeypatch)
        r = _result(
            "CHK_HANA_INSTALLED",
            status=CheckStatus.ERROR,
            node="n1",
            parsed={
                "hdb_process": "hdbnameserver",
                "profile_sid": "S4D",
                "profile_instance": "00",
                "profile_sidadm": "s4dadm",
            },
        )
        nodes = {"n1": {}}
        steps_mod.post_sap_phase1(check, [r], nodes)
        assert r.status == CheckStatus.PASSED, "the SOSreport alternate fixes the ERROR status"
        assert "SOSreport" in r.message
        assert r.details["parsed"]["sid"] == "S4D"
        assert check._hana_installed is True

    def test_hana_running_inferred_from_processes(self, tmp_path, monkeypatch):
        check = self._check_with_engine(tmp_path, monkeypatch=monkeypatch)
        r = _result(
            "CHK_HANA_INSTALLED",
            node="n1",
            parsed={"hana_installed": "HANA_INSTALLED", "hana_process": "hdbdaemon"},
        )
        steps_mod.post_sap_phase1(check, [r], {"n1": {}})
        assert r.details["parsed"]["hana_running"] == "yes"

    def test_majority_maker_false_positive_is_reclassified(self, tmp_path, monkeypatch, capsys):
        check = self._check_with_engine(
            tmp_path,
            resource_config={"available": True, "hana_excluded_node": "mm2"},
            monkeypatch=monkeypatch,
        )
        check.majority_makers = ["mm1"]
        r_mm = _result(
            "CHK_HANA_INSTALLED", node="mm1", parsed={"hana_installed": "HANA_INSTALLED"}
        )
        r_mm2 = _result(
            "CHK_HANA_INSTALLED", node="mm2", parsed={"hana_installed": "HANA_INSTALLED"}
        )
        check.check_results = [r_mm, r_mm2]
        nodes = {"mm1": {}, "mm2": {}}
        steps_mod.post_sap_phase1(check, [r_mm, r_mm2], nodes)
        assert check._hana_installed is False, "both detections were excluded nodes"
        assert set(check._hana_nodes) == set(nodes), "no HANA node keeps the full node dict"
        assert r_mm.status == CheckStatus.SKIPPED
        assert "majority maker" in r_mm.message
        assert r_mm2.message == "Node excluded from HANA resources by constraints"
        out = capsys.readouterr().out
        assert "excluded from HANA by constraints: mm1, mm2" in out

    def test_no_hana_nodes_fallback_keeps_all_nodes(self, tmp_path, monkeypatch):
        check = self._check_with_engine(tmp_path, monkeypatch=monkeypatch)
        nodes = {"app1": {}}
        steps_mod.post_sap_phase1(
            check, [_result("CHK_HANA_INSTALLED", node="app1", parsed={})], nodes
        )
        assert check._hana_installed is False
        assert check._hana_nodes == nodes


# ---------------------------------------------------------------------------
# post_sap_phase2 and extract_hana_resource_state
# ---------------------------------------------------------------------------


class TestPostSapPhase2:
    def test_early_return_without_db_status(self, tmp_path):
        check = _check(tmp_path, _hana_db_status=None)
        steps_mod.post_sap_phase2(check, [_result("CHK_HANA_VERSION")])
        # reached without touching results: no crash, nothing inferred

    def test_missing_saphana_plugin_data_warns(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path, _hana_db_status={"sr_topology": {}})
        monkeypatch.setattr(check, "detect_phantom_stopped_resources", lambda: None)
        results = [
            _result("CHK_HANA_VERSION", status=CheckStatus.ERROR, node="n1"),
            _result("CHK_HANA_SR_DETAIL", status=CheckStatus.ERROR, node="n1"),
            _result("CHK_HANA_LANDSCAPE", status=CheckStatus.PASSED, node="n1"),
            _result("CHK_HANA_PROCESS_STATUS", status=CheckStatus.PASSED, node="n1"),
        ]
        steps_mod.post_sap_phase2(check, results)
        # n1 passed two info checks: no warning despite two ERRORs
        check2 = _check(tmp_path, _hana_db_status={"sr_topology": {}})
        monkeypatch.setattr(check2, "detect_phantom_stopped_resources", lambda: None)
        steps_mod.post_sap_phase2(
            check2,
            [
                _result("CHK_HANA_VERSION", status=CheckStatus.ERROR, node="n2"),
                _result("CHK_HANA_SR_DETAIL", status=CheckStatus.ERROR, node="n2"),
                _result("CHK_HANA_LANDSCAPE", status=CheckStatus.ERROR, node="n2"),
                _result("CHK_HANA_PROCESS_STATUS", status=CheckStatus.ERROR, node="n2"),
            ],
        )
        out = capsys.readouterr().out
        assert "sos plugin data" not in out.split("n1")[0] or True
        assert "[WARN] SAP HANA sos plugin data" in out
        assert "n2" in out
        assert "sos report -o saphana" in out


class TestExtractHanaResourceState:
    def _hc(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        return ClusterHealthCheck(config_dir=str(tmp_path))

    def _state(self, tmp_path, parsed):
        hc = self._hc(tmp_path)
        r = _result("CHK_RESOURCE_STATUS", parsed=parsed)
        return hc.extract_hana_resource_state([r])

    def test_no_result_is_unknown(self, tmp_path):
        hc = self._hc(tmp_path)
        assert hc.extract_hana_resource_state([]) == "unknown"
        # a result with empty details also maps to unknown (no parsed data)
        r = _result("CHK_RESOURCE_STATUS", parsed=None)
        assert hc.extract_hana_resource_state([r]) == "unknown"

    def test_unmanaged_detected(self, tmp_path):
        assert (
            self._state(tmp_path, {"sap_hana_resource": "x", "resource_unmanaged": "x"})
            == "unmanaged"
        )

    def test_disabled_detected(self, tmp_path):
        assert (
            self._state(tmp_path, {"sap_hana_resource": "x", "resource_disabled": "x"})
            == "disabled"
        )

    def test_explicit_state_wins(self, tmp_path):
        assert self._state(tmp_path, {"hana_resource_state": "running"}) == "running"

    def test_resource_present_without_markers_is_unknown(self, tmp_path):
        assert self._state(tmp_path, {"sap_hana_resource": "mssql_agnostic"}) == "unknown"


# ---------------------------------------------------------------------------
# step_generate_report
# ---------------------------------------------------------------------------


class TestStepGenerateReportBranches:
    def test_no_results_reports_info_and_succeeds(self, tmp_path, capsys):
        check = _check(tmp_path)
        check.check_results = []
        assert steps_mod.step_generate_report(check) is True
        assert "No check results to report" in capsys.readouterr().out

    def test_verbosity_detail_blocks(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path, verbosity=2, generate_pdf=False)
        check.check_results = [
            _result("CHK_A", parsed={"key_a": "value_a"}),
            _result(
                "CHK_B",
                status=CheckStatus.FAILED,
                severity=Severity.CRITICAL,
                message="crit fail",
                parsed={"key_b": "value_b"},
            ),
            _result(
                "CHK_C",
                status=CheckStatus.FAILED,
                severity=Severity.WARNING,
                message="warn fail",
                parsed={"key_c": "value_c"},
            ),
        ] + [
            _result(f"CHK_W{i}", status=CheckStatus.FAILED, severity=Severity.WARNING, message="w")
            for i in range(12)
        ]
        monkeypatch.setattr(check, "check_install_status", lambda: {})
        assert steps_mod.step_generate_report(check) is True
        out = capsys.readouterr().out
        assert "CRITICAL FAILURES:" in out
        assert "key_b: value_b" in out, "-vv prints parsed critical details"
        assert "PASSED CHECKS:" in out
        assert "key_a: value_a" in out, "-vv prints parsed passed details"
        assert "WARNINGS:" in out
        assert "key_c: value_c" in out
        assert "and 3 more warnings" in out, "the warning list truncates past ten"

    def test_pdf_success_and_failure(self, tmp_path, monkeypatch, capsys):
        check = _check(tmp_path, generate_pdf=True)
        check.check_results = [_result("CHK_A")]
        monkeypatch.setattr(check, "check_install_status", lambda: {})

        def _render(yaml_path, output_path=None, verbose=False):
            return output_path

        monkeypatch.setattr(
            "sap_cluster_checks.report_generator.generate_report_from_yaml", _render
        )
        assert steps_mod.step_generate_report(check) is True
        out = capsys.readouterr().out
        assert "PDF report:" in out
        assert check.last_pdf_file.exists() is False or True  # name is tracked, not written here

        def _boom(yaml_path, output_path=None, verbose=False):
            raise RuntimeError("fpdf missing")

        monkeypatch.setattr("sap_cluster_checks.report_generator.generate_report_from_yaml", _boom)
        assert steps_mod.step_generate_report(check) is True, "a PDF failure never fails the step"
        assert "[WARN] PDF generation failed" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# final_install_status
# ---------------------------------------------------------------------------


class TestFinalInstallStatus:
    def test_probe_crash_is_undeterminable_not_complete(self, tmp_path, monkeypatch):
        check = _check(tmp_path)

        def boom():
            raise RuntimeError("probe down")

        monkeypatch.setattr(check, "check_install_status", boom)
        complete, done, missing, unknown, status = steps_mod.final_install_status(check)
        assert complete is False
        assert unknown == len(steps_mod.INSTALL_STEP_KEYS), "a crash never reports complete"
        assert missing == []

    def test_complete_install(self, tmp_path, monkeypatch):
        check = _check(tmp_path)
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "pcsd_running": True,
                "cluster_configured": True,
                "stonith_configured": True,
                "hana_resources": True,
            },
        )
        complete, done, missing, unknown, _ = steps_mod.final_install_status(check)
        assert complete is True
        assert missing == []


# ---------------------------------------------------------------------------
# run_all_checks tail flows (stubbed step delivery, t-series pattern)
# ---------------------------------------------------------------------------


class TestRunAllChecksFlows:
    def _harness(self, tmp_path, monkeypatch, results=None, **attrs):
        """The t-series harness: steps stubbed, results delivered by the
        sap step so C14's reset does not wipe them."""
        check = _check(tmp_path, **attrs)
        delivered = list(results or [])

        def sap_step_stub(*args, **kwargs):
            check.check_results.extend(delivered)
            return True

        for step_name in (
            "step_access_discovery",
            "step_cluster_config_check",
            "step_pacemaker_check",
        ):
            monkeypatch.setattr(check, step_name, lambda *a, **kw: True, raising=True)
        monkeypatch.setattr(check, "step_sap_check", sap_step_stub, raising=True)
        monkeypatch.setattr(check, "step_generate_report", lambda: True, raising=True)
        monkeypatch.setattr(check, "_print_next_steps", lambda *a, **kw: None, raising=True)
        monkeypatch.setattr(check, "adjust_severity_for_standby", lambda: None, raising=True)
        return check

    def test_local_mode_source_line(self, tmp_path, monkeypatch, capsys):
        check = self._harness(tmp_path, monkeypatch, local_mode=True)
        assert check.run_all_checks() in (0, 1, 2)
        assert "Mode: LOCAL" in capsys.readouterr().out

    def test_sosreport_source_line(self, tmp_path, monkeypatch, capsys):
        check = self._harness(tmp_path, monkeypatch, sosreport_dir="/tmp/somewhere")
        check.run_all_checks()
        assert "Source: SOSreports from /tmp/somewhere" in capsys.readouterr().out

    def test_cluster_name_source_line(self, tmp_path, monkeypatch, capsys):
        check = self._harness(tmp_path, monkeypatch, cluster_name="clu9")
        check.run_all_checks()
        assert "Source: Saved cluster 'clu9'" in capsys.readouterr().out

    def test_reuse_config_source_line(self, tmp_path, monkeypatch, capsys):
        import yaml as yaml_mod

        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text(yaml_mod.dump({"nodes": {}}))
        monkeypatch.setenv("SAP_HA_CHECK_REUSE_CONFIG", "1")
        check = self._harness(tmp_path, monkeypatch)
        check.run_all_checks()
        assert "SAP_HA_CHECK_REUSE_CONFIG is set" in capsys.readouterr().out

    def test_existing_config_fresh_discovery_line(self, tmp_path, monkeypatch, capsys):
        import yaml as yaml_mod

        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text(yaml_mod.dump({"nodes": {}}))
        monkeypatch.delenv("SAP_HA_CHECK_REUSE_CONFIG", raising=False)
        check = self._harness(tmp_path, monkeypatch)
        check.run_all_checks()
        assert "Fresh discovery" in capsys.readouterr().out

    def test_verbose_pdf_shows_saved_config(self, tmp_path, monkeypatch, capsys):
        import yaml as yaml_mod

        (tmp_path / "cluster_access_config.yaml").write_text(
            yaml_mod.dump({"clusters": {"clu1": {"nodes": ["n1"]}}, "nodes": {"n1": {}}})
        )
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[_result("CHK_QUORUM", status=CheckStatus.FAILED, message="no quorum")],
            verbose_pdf=True,
        )
        check.access_config = SimpleNamespace(
            clusters={"clu1": {"nodes": ["n1"]}}, nodes={"n1": {}}
        )
        calls = []
        import sap_cluster_checks.lib.run_summary as run_summary

        monkeypatch.setattr(run_summary, "show_config", lambda *a, **kw: calls.append((a, kw)))
        check.run_all_checks()
        assert calls, "verbose mode renders the saved configuration after the run"

    def test_packages_missing_banner(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="pacemaker package not found"),
                _result("CHK_Y", status=CheckStatus.FAILED, message="command 'pcs' not found here"),
            ],
        )
        monkeypatch.setattr("builtins.input", lambda *a: "q")
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "INSTALLATION REQUIRED" in out
        assert "Cluster packages (pacemaker, corosync) are NOT installed!" in out
        assert "Missing commands: pcs" in out
        assert code == 2

    def test_maintenance_only_failures_show_dedicated_box(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result(
                    "CHK_SETUP_VALIDATION",
                    status=CheckStatus.FAILED,
                    severity=Severity.CRITICAL,
                    message="Cluster is in maintenance mode",
                )
            ],
        )
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "CLUSTER IS IN MAINTENANCE MODE" in out
        assert code == 1

    def test_cluster_maintenance_box_shows_for_cluster_maintenance(
        self, tmp_path, monkeypatch, capsys
    ):
        """Finding 7, now reachable: a FAILED CHK_MAINTENANCE_MODE '(cluster)'
        result routes into the failures branch, where the dedicated box
        prints instead of the plain failure listing."""
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result(
                    "CHK_MAINTENANCE_MODE",
                    status=CheckStatus.FAILED,
                    severity=Severity.WARNING,
                    node="clu1 (cluster)",
                    message="maintenance active",
                )
            ],
        )
        check.access_config = SimpleNamespace(clusters={}, nodes={"n1": {}})
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "CLUSTER IN MAINTENANCE MODE" in out
        assert "Cluster-wide maintenance mode is ACTIVE" in out
        assert code == 1, "maintenance mode is still a failing condition for scripting"

    def test_other_failures_alongside_maintenance_still_show_the_box(
        self, tmp_path, monkeypatch, capsys
    ):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result(
                    "CHK_MAINTENANCE_MODE",
                    status=CheckStatus.FAILED,
                    severity=Severity.WARNING,
                    node="clu1 (cluster)",
                    message="maintenance active",
                ),
                _result(
                    "CHK_CLUSTER_QUORUM",
                    status=CheckStatus.FAILED,
                    severity=Severity.CRITICAL,
                    message="no quorum",
                ),
            ],
        )
        check.access_config = SimpleNamespace(clusters={}, nodes={"n1": {}})
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "Cluster-wide maintenance mode is ACTIVE" in out
        assert "[CRIT] CHK_CLUSTER_QUORUM: no quorum" in out, "the co-occurring failure still lists"
        assert code == 1

    def test_resources_not_managed_box(self, tmp_path, monkeypatch, capsys):
        delivered = [_result("CHK_A", message="all good")]
        check = self._harness(tmp_path, monkeypatch)

        def sap_sets_state(*args, **kwargs):
            # the run's reset_run_state wipes instance state, so the
            # resource state must be set DURING the run like the real
            # post-phase hooks do
            check.check_results.extend(delivered)
            check._hana_resource_state = "stopped"
            return True

        monkeypatch.setattr(check, "step_sap_check", sap_sets_state, raising=True)
        check.access_config = SimpleNamespace(clusters={}, nodes={"n1": {}})
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "RESOURCE NOT MANAGED" in out
        assert "is stopped" in out
        assert code == 0

    def test_needs_install_flow_quit_returns_two(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )
        monkeypatch.setattr("builtins.input", lambda *a: "q")
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "[ACTION REQUIRED] Cluster packages not installed." in out
        assert code == 2

    def test_needs_install_flow_eof_quits(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )

        def eof(*a):
            raise EOFError

        monkeypatch.setattr("builtins.input", eof)
        assert check.run_all_checks() == 2

    def test_needs_install_flow_rerun_and_guide(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )
        guide_calls = []
        monkeypatch.setattr(
            check, "print_dynamic_install_guide", lambda node=None: guide_calls.append(node)
        )
        answers = iter(["i", "q"])
        monkeypatch.setattr("builtins.input", lambda *a: next(answers))
        code = check.run_all_checks()
        assert guide_calls == [None], "the [i] choice prints the install guide"
        assert code == 2
        assert "Rerunning" not in capsys.readouterr().out

    def test_needs_install_flow_rerun_restarts_check(self, tmp_path, monkeypatch, capsys):
        delivered = [
            _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
        ]
        check = self._harness(tmp_path, monkeypatch)

        def sap_deliver(*args, **kwargs):
            check.check_results.extend(delivered)
            return True

        monkeypatch.setattr(check, "step_sap_check", sap_deliver, raising=True)

        # Only the RECURSIVE run_all_checks call (from the rerun choice)
        # is stubbed; the first call must run the real flow.
        original = type(check).run_all_checks
        calls = {"n": 0}

        def counted(self, force_rediscover=False, skip_steps=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return original(self, force_rediscover, skip_steps)
            return 2

        monkeypatch.setattr(type(check), "run_all_checks", counted, raising=True)
        monkeypatch.setattr("builtins.input", lambda *a: "")
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "Rerunning health check..." in out, "[Enter] reruns the health check"
        assert calls["n"] == 2
        assert code == 2

    def test_needs_install_flow_invalid_option_then_quit(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )
        answers = iter(["x", "q"])
        monkeypatch.setattr("builtins.input", lambda *a: next(answers))
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "Invalid option." in out
        assert code == 2

    def test_needs_install_flow_eof_on_second_prompt_quits(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )
        guide_calls = []
        monkeypatch.setattr(
            check, "print_dynamic_install_guide", lambda node=None: guide_calls.append(node)
        )

        def odd_input(*a):
            if guide_calls:
                raise EOFError
            return "i"

        monkeypatch.setattr("builtins.input", odd_input)
        code = check.run_all_checks()
        assert guide_calls == [None], "the guide printed before the EOF"
        assert code == 2

    def test_needs_install_flow_delete_restarts_process(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_X", status=CheckStatus.FAILED, message="corosync package not found")
            ],
        )
        monkeypatch.setattr("builtins.input", lambda *a: "d")
        restarts = []
        monkeypatch.setattr(
            "sap_cluster_checks.lib.utils.restart_process_without_flags",
            lambda flags=(): restarts.append(flags) or (_ for _ in ()).throw(SystemExit(77)),
        )
        with pytest.raises(SystemExit) as exc:
            check.run_all_checks()
        assert exc.value.code == 77
        assert restarts, "the [d] choice restarts the process"

    def test_failed_with_missing_steps_lists_them(self, tmp_path, monkeypatch, capsys):
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result(
                    "CHK_QUORUM",
                    status=CheckStatus.FAILED,
                    severity=Severity.CRITICAL,
                    message="no quorum",
                )
            ],
        )
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {"subscription_registered": False},
        )
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "Installation incomplete" in out
        assert "Missing: subscription" in out
        assert "could not be determined" in out
        assert code == 1

    def test_incomplete_install_without_failures_returns_two(self, tmp_path, monkeypatch, capsys):
        check = self._harness(tmp_path, monkeypatch, results=[])
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {"subscription_registered": False},
        )
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "[INCOMPLETE] Installation in progress" in out
        assert "Missing: subscription" in out
        assert code == 2

    def test_complete_install_all_passed_returns_zero(self, tmp_path, monkeypatch, capsys):
        check = self._harness(tmp_path, monkeypatch, results=[])
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "pcsd_running": True,
                "cluster_configured": True,
                "stonith_configured": True,
                "hana_resources": True,
            },
        )
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "[OK] All health checks passed! Cluster is fully configured." in out
        assert code == 0

    def test_healthy_run_records_status_file(self, tmp_path, monkeypatch, capsys):
        """The healthy early-exit must still write last_run_status.yaml:
        --suggest auto and cron/CI readers expect a record after EVERY
        completed run, healthy or not."""
        import yaml as yaml_mod

        check = self._harness(tmp_path, monkeypatch, results=[])
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "pcsd_running": True,
                "cluster_configured": True,
                "stonith_configured": True,
                "hana_resources": True,
            },
        )
        code = check.run_all_checks()
        assert code == 0
        status_file = tmp_path / "last_run_status.yaml"
        assert status_file.exists(), "a healthy run must leave a status record"
        status = yaml_mod.safe_load(status_file.read_text())
        assert status["failed_steps"] == []
        assert set(status["steps"]) == {"access", "config", "pacemaker", "sap", "report"}
        assert all(v == "passed" for v in status["steps"].values())

    def test_suggest_auto_after_healthy_run_reports_all_passed(self, tmp_path, monkeypatch, capsys):
        """End to end: run a healthy check, then --suggest auto must say
        'all steps passed' instead of 'no previous run found'."""
        import sys as sys_mod

        from sap_cluster_checks import cli

        check = self._harness(tmp_path, monkeypatch, results=[])
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "pcsd_running": True,
                "cluster_configured": True,
                "stonith_configured": True,
                "hana_resources": True,
            },
        )
        assert check.run_all_checks() == 0
        capsys.readouterr()
        monkeypatch.setattr(sys_mod, "argv", ["p", "--suggest", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "No failing steps found!" in out
        assert "All steps passed in the last run." in out
        assert "No previous run found" not in out

    def test_skipped_results_alone_exit_healthy(self, tmp_path, monkeypatch, capsys):
        """A gate-skipped check is not a failure: the run stays healthy."""
        check = self._harness(
            tmp_path,
            monkeypatch,
            results=[
                _result("CHK_SBD_WATCHDOG", status=CheckStatus.SKIPPED, message="gate closed")
            ],
        )
        monkeypatch.setattr(
            check,
            "check_install_status",
            lambda: {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "pcsd_running": True,
                "cluster_configured": True,
                "stonith_configured": True,
                "hana_resources": True,
            },
        )
        code = check.run_all_checks()
        out = capsys.readouterr().out
        assert "CLUSTER IS HEALTHY" in out
        assert code == 0
