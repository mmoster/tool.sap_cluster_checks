"""Rerun state reset for the interactive menu (C14, Review Round 2).

The menu rerun (option 2) calls run_all_checks on the SAME
ClusterHealthCheck instance, and 'run on different hosts' (option 3)
swaps the instance but leaves any engine attached elsewhere. The rerun
used to reset only check_results: standby nodes, majority makers,
detected topology, HANA resource state and the whole rules-engine run
state (results, data-source provenance, standby sets) leaked from
run 1 into run 2's report - a cluster that lost its majority maker
between runs still reported it, and engine results accumulated twice.
"""

import pytest

from sap_cluster_checks.rules.engine import RulesEngine


def _poison_engine_state(engine):
    """Fill every run-scoped field as a completed run would leave it."""
    from sap_cluster_checks.rules.engine import CheckResult  # noqa: F401

    engine.results.append("stale-result")
    engine.set_hana_resource_state("stopped")
    engine.set_detected_topology("Scale-Out")
    engine.set_non_hana_nodes({"old-mm1"})
    engine.set_standby_nodes({"old-standby1"})
    engine._used_cib_xml = True
    engine._mixed_fallback_nodes.add("old-node1")
    engine._cluster_running["old-node1"] = True
    engine._cib_available["old-node1"] = True
    engine._record_method("old-node1", "ssh")


class TestRulesEngineResetRunState:
    def test_reset_clears_all_run_state(self):
        engine = RulesEngine()
        _poison_engine_state(engine)

        engine.reset_run_state()

        assert engine.results == []
        assert engine.get_hana_resource_state() == "unknown"
        assert engine.get_detected_topology() is None
        assert engine._non_hana_nodes == set()
        assert engine._standby_nodes == set()
        assert engine._used_cib_xml is False
        assert engine._mixed_fallback_nodes == set()
        assert engine._cluster_running == {}
        assert engine._cib_available == {}
        assert engine._access_methods_used == {}


class TestCheckRerunReset:
    @pytest.fixture
    def poisoned_check(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        # Poison all run-scoped state as run 1 would leave it
        check.check_results = ["stale"]
        check.majority_makers = ["old-mm1", "old-mm2"]
        check._standby_nodes = ["old-standby1"]
        check._detected_topology = "Scale-Out"
        check._detected_arch_type = "angi"
        check._hana_resource_state = "stopped"
        check._hana_installed = True
        check._hana_db_status = {"old-node1": {"state": "stale"}}
        check._install_results = ["stale-install"]
        check._hana_nodes = {"old-node1": {}}
        check.rules_engine = RulesEngine()
        _poison_engine_state(check.rules_engine)
        return check

    def test_rerun_clears_all_detection_state(self, poisoned_check, capsys):
        # Abort right after the reset: no access discovery in a unit test
        poisoned_check.step_access_discovery = lambda force=False: False

        with capsys.disabled():
            code = poisoned_check.run_all_checks()

        assert code == 1  # aborted at access discovery as arranged
        c = poisoned_check
        assert c.check_results == []
        assert c.majority_makers == []
        assert c._standby_nodes == []
        assert c._detected_topology is None
        assert c._detected_arch_type is None
        assert c._hana_resource_state == "unknown"
        assert c._hana_installed is False
        assert c._hana_db_status == {}
        assert c._install_results == []
        assert c._hana_nodes == {}

    def test_rerun_resets_reused_rules_engine(self, poisoned_check, capsys):
        poisoned_check.step_access_discovery = lambda force=False: False

        with capsys.disabled():
            poisoned_check.run_all_checks()

        engine_after = poisoned_check.rules_engine
        assert engine_after is not None, "rerun keeps the engine instance"
        assert engine_after.results == []
        assert engine_after.get_detected_topology() is None
        assert engine_after._standby_nodes == set()

    def test_reset_survives_missing_engine(self, tmp_path, capsys):
        """A pristine check (first run, no engine yet) must reset cleanly."""
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        assert check.rules_engine is None
        check.step_access_discovery = lambda force=False: False

        with capsys.disabled():
            code = check.run_all_checks()

        assert code == 1
        assert check.check_results == []
