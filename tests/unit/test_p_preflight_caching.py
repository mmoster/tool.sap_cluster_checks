"""P1 (Review Round 2): the preflight availability probe ran one SSH
session per rule per node - the same (node, command) pair is probed
again and again across rules (~doubled live walltime). The result is
cached per run like _cluster_running; cleared by reset_run_state.

Unlike the CIB lookup (P3), MISS results are cached too: a remote
command's availability does not change mid-run, and the misses are
exactly the repeated cost (every rule that cannot run re-probes).
"""

from sap_cluster_checks.rules.engine import RulesEngine


class TestPreflightProbeCaching:
    def _engine_with_counting_exec(self, monkeypatch):
        engine = RulesEngine()
        calls = []

        def counting_exec(cmd, node=None, method="ssh", user=None):
            calls.append(cmd)
            if "command -v" in cmd:
                return True, "OK\n"
            return True, "some output"

        engine._execute_command = counting_exec
        return engine, calls

    def test_same_node_and_command_probed_once(self, monkeypatch):
        engine, calls = self._engine_with_counting_exec(monkeypatch)
        ok1, _, _m1 = engine._check_command_available("crm_mon -1", "node1", "ssh")
        ok2, _, _m2 = engine._check_command_available("crm_mon -1 -r", "node1", "ssh")
        # different flags, same primary command crm_mon -> same probe
        assert ok1 is True and ok2 is True
        assert len([c for c in calls if "command -v crm_mon" in c]) == 1, (
            "the SAME (node, command) is probed once per run - every "
            "rule used to reopen an SSH session for it"
        )

    def test_different_commands_probe_separately(self, monkeypatch):
        engine, calls = self._engine_with_counting_exec(monkeypatch)
        engine._check_command_available("crm_mon -1", "node1", "ssh")
        engine._check_command_available("SAPHanaSR-showAttr", "node1", "ssh")
        assert len([c for c in calls if "command -v" in c]) == 2, (
            "each DISTINCT command still gets its own probe"
        )

    def test_missing_commands_are_cached_too(self, monkeypatch):
        engine = RulesEngine()
        calls = []

        def missing_exec(cmd, node=None, method="ssh", user=None):
            calls.append(cmd)
            if "command -v crm_mon" in cmd:
                return True, "MISSING\n"
            return True, "x"

        engine._execute_command = missing_exec
        r1 = engine._check_command_available("crm_mon -1", "node1", "ssh")
        r2 = engine._check_command_available("crm_mon -1", "node1", "ssh")
        assert r1[0] is False and r2[0] is False
        assert len([c for c in calls if "command -v crm_mon" in c]) == 1, (
            "MISSING results repeat identically within a run - re-probing "
            "them per rule is exactly the wasted walltime"
        )

    def test_reset_run_state_clears_the_probe_cache(self, monkeypatch):
        engine, calls = self._engine_with_counting_exec(monkeypatch)
        engine._check_command_available("crm_mon -1", "node1", "ssh")
        engine.reset_run_state()
        engine._check_command_available("crm_mon -1", "node1", "ssh")
        assert len([c for c in calls if "command -v crm_mon" in c]) == 2, (
            "a rerun probes afresh (C14 wiring)"
        )
