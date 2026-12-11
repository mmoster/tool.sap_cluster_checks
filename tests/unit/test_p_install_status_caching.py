"""P2 (review round 2): check_install_status runs the full ~15-command
SSH probe chain on every call, and several call sites hit it within a
single run (steps final status, report data, next-steps analysis,
install-guide lookups). The result is cached per (node, method, user)
for the run and cleared by ClusterHealthCheck.reset_run_state (C14 wiring).

discover_hana_info's 15 SERIAL calls are P2-Rest (discovery-time only,
parallelization is its own change).
"""

from sap_cluster_checks.lib.install_status import InstallStatusMixin


def _checker_with_counting_probes(monkeypatch):
    checker = InstallStatusMixin()
    checker._install_status_cache = {}
    calls = []

    def counting_exec(cmd, node, method, user=None):
        calls.append((node, cmd))
        if "rpm -q" in cmd:
            return (
                True,
                "pacemaker-2.1.7-5.el9.x86_64\n"
                "corosync-3.1.8-1.el9.x86_64\n"
                "pcs-0.11.8-1.el9.x86_64\n"
                "sap-hana-ha-2.3.0-1.el9.x86_64\n",
            )
        return True, "enabled"

    monkeypatch.setattr(checker, "_execute_check_cmd", counting_exec)
    return checker, calls


class TestInstallStatusCaching:
    def test_repeated_call_hits_cache(self, monkeypatch):
        checker, calls = _checker_with_counting_probes(monkeypatch)
        first = checker.check_install_status(node="node1", method="ssh")
        second = checker.check_install_status(node="node1", method="ssh")
        assert first == second
        probe_cmds = [c for _, c in calls]
        assert probe_cmds.count(next(c for c in probe_cmds if "rpm -q" in c)) == 1, (
            "the ~15-command chain runs once per (node, method, user) "
            "per run - every caller re-ran it"
        )
        # and the caller gets its own copy: mutating it must not poison
        # the cache
        second["rhel_version"] = "MUTATED"
        third = checker.check_install_status(node="node1", method="ssh")
        assert third["rhel_version"] != "MUTATED", "callers cannot corrupt the cache"

    def test_different_nodes_probe_separately(self, monkeypatch):
        checker, calls = _checker_with_counting_probes(monkeypatch)
        checker.check_install_status(node="node1", method="ssh")
        checker.check_install_status(node="node2", method="ssh")
        nodes = {n for n, _ in calls}
        assert nodes == {"node1", "node2"}, "per-node keys stay separate"

    def test_reset_clears_the_cache(self, monkeypatch):
        checker, calls = _checker_with_counting_probes(monkeypatch)
        chain_probe = "rpm -q pacemaker corosync pcs"
        checker.check_install_status(node="node1", method="ssh")
        checker._install_status_cache.clear()  # what reset_run_state does
        checker.check_install_status(node="node1", method="ssh")
        chain_calls = [c for _, c in calls if c.startswith(chain_probe)]
        assert len(chain_calls) == 2, "a rerun probes afresh"

    def test_mixin_tolerates_missing_cache_attribute(self, monkeypatch):
        # negative-ish: the mixin can be used standalone (tests, other
        # hosts) - the cache must initialize lazily, never crash
        checker = InstallStatusMixin()  # no _install_status_cache set
        monkeypatch.setattr(
            checker,
            "_execute_check_cmd",
            lambda cmd, node, method, user=None: (False, ""),
        )
        status = checker.check_install_status(node="node1", method="ssh")
        assert isinstance(status, dict), "standalone mix-in use keeps working"
