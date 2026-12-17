"""E5/E7/E8 (Review Round 2): empty-node ValueError, honest
undeterminable state in next steps, execv restart under python -m."""


class TestE5EmptyNodeList:
    def test_check_sosreports_on_nodes_empty_list_is_clean(self):
        # negative: ThreadPoolExecutor(max_workers=0) raised ValueError
        from sap_cluster_checks.access.sosreport_ops import check_sosreports_on_nodes

        assert check_sosreports_on_nodes([]) == {}, (
            "an empty node list means nothing to check - never a crash"
        )


class TestE7NextStepsUndeterminedState:
    def test_probe_crash_does_not_claim_cluster_not_running(self, tmp_path, monkeypatch, capsys):
        # negative: the probe exception fell into
        # cluster_not_running=True and printed 'start the cluster'
        # advice as established fact
        from sap_cluster_checks.cli import ClusterHealthCheck
        from sap_cluster_checks.lib.next_steps import print_next_steps
        from sap_cluster_checks.rules.engine import (
            CheckResult,
            CheckStatus,
            Severity,
        )

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        check.check_results = [
            CheckResult(
                check_id=f"CHK_{i}",
                description="",
                status=CheckStatus.ERROR,
                severity=Severity.CRITICAL,
                message="SSH connection refused",
            )
            for i in range(4)
        ]

        def exploding_probe(node=None, method=None, user=None):
            raise RuntimeError("probe crashed")

        monkeypatch.setattr(check, "check_install_status", exploding_probe)
        print_next_steps(check, {"access": True})
        out = capsys.readouterr().out
        assert "could not be determined" in out.lower(), (
            "a crashed probe means the cluster state is UNDETERMINABLE - "
            "never assert 'cluster not running' advice from it"
        )


class TestE8ExecvRestart:
    def test_restart_helper_handles_python_m(self, monkeypatch):
        # negative: re-exec'ing the __main__.py FILE under
        # 'python -m sap_cluster_checks' breaks relative imports - the
        # restart must use -m when started that way
        import os
        import sys

        from sap_cluster_checks.lib.utils import restart_process_without_flags

        captured = {}

        def fake_execv(executable, argv):
            captured["executable"] = executable
            captured["argv"] = argv

        monkeypatch.setattr(os, "execv", fake_execv)
        monkeypatch.setattr(
            sys,
            "argv",
            ["/site-packages/sap_cluster_checks/__main__.py", "-D", "hana01"],
        )
        restart_process_without_flags()
        assert captured["argv"][1:3] == ["-m", "sap_cluster_checks"], (
            "module-mode restarts must re-enter via -m, not the __main__ file"
        )
        assert "-D" not in captured["argv"]
        assert captured["argv"][-1] == "hana01"

    def test_restart_helper_keeps_plain_script_invocation(self, monkeypatch):
        import os
        import sys

        from sap_cluster_checks.lib.utils import restart_process_without_flags

        captured = {}

        def fake_execv(executable, argv):
            captured["argv"] = argv

        monkeypatch.setattr(os, "execv", fake_execv)
        monkeypatch.setattr(sys, "argv", ["/usr/local/bin/sap-hc", "-D", "--debug"])
        restart_process_without_flags()
        assert captured["argv"][1] == "/usr/local/bin/sap-hc"
        assert "-D" not in captured["argv"]
        assert "--debug" in captured["argv"]

    def test_restart_helper_cleans_temp_files_before_execv(self, monkeypatch):
        # E4 behavior (S-2, re-review 2026-12-17): os.execv bypasses
        # atexit handlers, so the cleanup must run BEFORE the exec -
        # the source pin alone could not prove the ORDER.
        import os
        import sys

        import sap_cluster_checks.lib.utils as utils_mod

        calls = []

        def fake_execv(executable, argv):
            calls.append("execv")

        monkeypatch.setattr(utils_mod, "cleanup_temp_files", lambda: calls.append("cleanup"))
        monkeypatch.setattr(os, "execv", fake_execv)
        monkeypatch.setattr(sys, "argv", ["/usr/local/bin/sap-hc"])
        utils_mod.restart_process_without_flags()
        assert calls == ["cleanup", "execv"], "cleanup runs before the exec replaces us"

    def test_no_raw_execv_outside_the_helper(self):
        # the two restart sites (cli -D, steps menu d) must go through
        # the single helper so its cleanup cannot be forgotten.
        # S-2 (re-review 2026-12-17): intentional SOURCE pin - it
        # asserts the ABSENCE of a restart path (os.execv outside the
        # helper); behavior tests cannot prove absence. The helper's
        # own behavior is covered by the tests above.
        import inspect

        import sap_cluster_checks.cli as cli_mod
        import sap_cluster_checks.lib.steps as steps_mod
        import sap_cluster_checks.lib.utils as utils_mod

        for mod in (cli_mod, steps_mod):
            assert "os.execv" not in inspect.getsource(mod), (
                f"{mod.__name__} must restart via restart_process_without_flags "
                "(cleanup + -m handling live there)"
            )
        helper_src = inspect.getsource(utils_mod.restart_process_without_flags)
        assert "cleanup_temp_files" in helper_src, "E4: execv bypasses atexit"
        assert "os.execv" in helper_src
