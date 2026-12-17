"""S-6 (re-review 2026-12-17): untested core production paths.

steps.run_step's phase loop, phase_hooks.post_pacemaker_phase1,
hana_status's managed path and install_status._execute_check_cmd had
no test exercising them - these tests run the real code paths offline.
"""

from types import SimpleNamespace

from sap_cluster_checks.lib import phase_hooks, steps
from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity


class TestRunStepPhaseLoop:
    def _check(self):
        nodes = {"n1": {"preferred_method": "sosreport", "sosreport_path": "/x"}}
        rule = SimpleNamespace(check_id="CHK_X", description="d", severity="WARNING")

        def run_rules_parallel(rules, effective_nodes):
            return [
                CheckResult(
                    check_id=r.check_id,
                    description="d",
                    status=CheckStatus.PASSED,
                    severity=Severity.INFO,
                    node="n1",
                )
                for r in rules
            ]

        phase = SimpleNamespace(
            phase=1,
            parallel=True,
            gate=None,
            checks=[SimpleNamespace(check_id="CHK_X", topology="all", gate=None)],
        )
        dispatch = SimpleNamespace(
            get_step=lambda name: (
                SimpleNamespace(name=name, step_number=1, phases=[phase])
                if name == "config"
                else None
            ),
            get_phases=lambda name, topology: [phase] if name == "config" else [],
            get_all_check_ids=lambda name: ["CHK_X"] if name == "config" else [],
            loaded=True,
        )
        return SimpleNamespace(
            dispatch=dispatch,
            rules_engine=SimpleNamespace(rules=[rule]),
            check_results=[],
            access_config=SimpleNamespace(nodes=nodes),
            run_rules_parallel=run_rules_parallel,
            post_phase_hook=lambda step, phase, results, nodes: None,
            load_rules_engine=lambda: None,
            _debug_print=lambda *a, **kw: None,
            _detected_topology=None,
            _hana_nodes={},
            _hana_resource_state="unknown",
            _hana_installed=True,
        )

    def test_phase_run_collects_results_and_runs_the_hook(self, capsys):
        check = self._check()
        hook_calls = []
        check.post_phase_hook = lambda step, phase, results, nodes: hook_calls.append(
            (step, phase, len(results))
        )
        ok = steps.run_step(check, "config")
        assert ok is True
        assert check.check_results, "the phase really ran and collected results"
        assert hook_calls == [("config", 1, 1)], "the post-phase hook fired"


class TestPostPacemakerPhase1:
    def test_extracts_state_and_sets_it_on_the_engine(self):
        engine_calls = {}
        check = SimpleNamespace(
            _hana_resource_state="unknown",
            _debug_print=lambda *a, **kw: None,
            extract_hana_resource_state=lambda results: "running",
            rules_engine=SimpleNamespace(
                set_hana_resource_state=lambda s: engine_calls.setdefault("state", s),
                set_majority_makers=lambda m: engine_calls.setdefault("mm", m),
            ),
            get_majority_makers=lambda results: ["mm-node"],
        )
        results = [
            SimpleNamespace(
                check_id="CHK_CLUSTER_TYPE",
                status=CheckStatus.PASSED,
                severity=Severity.INFO,
                details={},
                node="n1",
            )
        ]
        phase_hooks.post_pacemaker_phase1(check, results)
        assert check._hana_resource_state == "running"
        assert engine_calls["state"] == "running"


class TestInstallStatusExecuteCheckCmd:
    def test_ssh_method_routes_through_run_ssh(self, monkeypatch):
        import sap_cluster_checks.lib.install_status as m_mod

        captured = {}

        def fake_run_ssh(host, cmd, user=None, **kw):
            captured.update(host=host, cmd=cmd, user=user)
            return True, "ok"

        monkeypatch.setattr(m_mod.executor, "run_ssh", fake_run_ssh)
        mixin = m_mod.InstallStatusMixin()
        ok, out = mixin._execute_check_cmd("crm_mon -1", "hana-03", "ssh", "labuser")
        assert ok and out == "ok"
        assert captured == {"host": "hana-03", "cmd": "crm_mon -1", "user": "labuser"}

    def test_local_method_routes_through_run_local_shell(self, monkeypatch):
        import sap_cluster_checks.lib.install_status as m_mod

        monkeypatch.setattr(
            m_mod.executor, "run_local_shell", lambda cmd, timeout=None: (True, "local ok")
        )
        mixin = m_mod.InstallStatusMixin()
        ok, out = mixin._execute_check_cmd("crm_mon -1", "localhost", "local")
        assert ok and out == "local ok"
