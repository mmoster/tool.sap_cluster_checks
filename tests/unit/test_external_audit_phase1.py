"""Must-fix findings 1, 2 and 10 from the external audit 2026-12-16
(review-sap-cluster-checks-audit-20261216-185408.md): cron and exit
integrity - ERROR results must affect the exit code, --cron must never
block on the install prompt, and a failed preflight probe must not mask
an unreachable node as a skip. F13 (cluster_retry_if cannot park a
FAILED verdict) lives in test_rules_scopes_failover.py with the other
scopes failover pins."""

import contextlib
import io
from types import SimpleNamespace

from sap_cluster_checks.lib import run_summary
from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, RulesEngine, Severity


def _result(cid, status, severity, node="n1", message="m"):
    return CheckResult(check_id=cid, status=status, severity=severity, node=node, message=message)


def _check(tmp_path, results, noninteractive=False):
    return SimpleNamespace(
        check_results=results,
        access_config=SimpleNamespace(clusters={}, nodes={}),
        rules_engine=None,
        verbose_pdf=False,
        config_dir=tmp_path,
        _hana_resource_state="running",
        noninteractive=noninteractive,
        dispatch=SimpleNamespace(get_all_check_ids=lambda step: []),
        _print_next_steps=lambda *a, **kw: None,
    )


def _finish_run(tmp_path, results, noninteractive=False, install_status=None):
    check = _check(tmp_path, results, noninteractive)
    orig = run_summary.final_install_status
    run_summary.final_install_status = lambda check: install_status or (True, 7, [], 0, {})
    try:
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = run_summary.finish_run(check, {"sap": True}, [], [])
    finally:
        run_summary.final_install_status = orig
    return code, buf.getvalue()


class TestF1ErrorResultsAffectExitCode:
    def test_error_only_run_exits_one_not_healthy(self, tmp_path):
        """F1: SSH access revoked mid-run made every rule ERROR while
        the summary printed 'FAILED: 0 ... ERROR: N' - the banner said
        HEALTHY and the run exited 0. 'Saw nothing' is not 'healthy'
        (user decision 2026-12-16: exit 1, no dedicated exit code)."""
        code, out = _finish_run(
            tmp_path,
            [
                _result(
                    "CHK_A", CheckStatus.ERROR, Severity.CRITICAL, message="connection refused"
                ),
                _result("CHK_B", CheckStatus.ERROR, Severity.CRITICAL, message="Command timed out"),
            ],
        )
        assert code == 1
        assert "CHECK RESULTS COULD NOT BE COLLECTED" in out
        assert "CLUSTER IS HEALTHY" not in out
        assert "could not be collected" in out
        assert "Some health checks FAILED" not in out

    def test_single_error_among_passed_still_exits_one(self, tmp_path):
        code, _ = _finish_run(
            tmp_path,
            [
                _result("CHK_A", CheckStatus.PASSED, Severity.INFO),
                _result("CHK_B", CheckStatus.ERROR, Severity.CRITICAL, message="refused"),
            ],
        )
        assert code == 1

    def test_healthy_run_still_exits_zero(self, tmp_path):
        code, out = _finish_run(
            tmp_path,
            [
                _result("CHK_A", CheckStatus.PASSED, Severity.INFO),
                _result("CHK_B", CheckStatus.PASSED, Severity.WARNING),
            ],
        )
        assert code == 0
        assert "CLUSTER IS HEALTHY" in out
        assert "CHECK RESULTS COULD NOT BE COLLECTED" not in out

    def test_failures_plus_errors_keep_the_failure_message(self, tmp_path):
        """A mix of FAILED and ERROR reports FAILED - only the
        ERROR-only wording changes."""
        code, out = _finish_run(
            tmp_path,
            [
                _result("CHK_A", CheckStatus.FAILED, Severity.CRITICAL),
                _result("CHK_B", CheckStatus.ERROR, Severity.CRITICAL, message="refused"),
            ],
        )
        assert code == 1
        assert "Some health checks FAILED" in out


class TestF2CronNeverBlocksOnInstallPrompt:
    def test_cron_install_needed_exits_two_without_prompting(self, tmp_path, monkeypatch):
        """F2: --cron with missing packages used to print the install
        prompt and block on stdin (hung systemd units, prompt garbage in
        cron mail). It must return the 'installation needed' exit code
        2 without ever reaching input()."""
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt="": (_ for _ in ()).throw(AssertionError("input() reached under --cron")),
        )
        code, out = _finish_run(
            tmp_path,
            [
                _result(
                    "CHK_A",
                    CheckStatus.FAILED,
                    Severity.CRITICAL,
                    message="Pacemaker package not found on node",
                )
            ],
            noninteractive=True,
        )
        assert code == 2
        assert "Non-interactive mode" in out
        assert "Your choice" not in out

    def test_interactive_install_prompt_still_prompts(self, tmp_path, monkeypatch):
        """Without --cron the prompt stays (EOF via closed stdin maps to
        quit, exit 2) - the guard must not eat the interactive path."""
        monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(EOFError))
        code, out = _finish_run(
            tmp_path,
            [
                _result(
                    "CHK_A",
                    CheckStatus.FAILED,
                    Severity.CRITICAL,
                    message="Pacemaker package not found on node",
                )
            ],
            noninteractive=False,
        )
        assert code == 2
        assert "Options:" in out, "the interactive prompt options must still be printed"
        assert "[q]      Quit" in out


class TestF10TransportFailureIsNotAMissingCommand:
    def test_failed_probe_lets_the_real_command_run(self, monkeypatch):
        """F10: the probe always exits 0 when it runs (echo OK/MISSING);
        success=False means the TRANSPORT failed. An unreachable node
        must not become a 'Commands not found' skip - let the real
        command run and produce the truthful ERROR."""
        engine = RulesEngine()

        def exec_by_cmd(cmd, node=None, method="ssh", user=None):
            if "command -v" in cmd:
                return False, "ssh: connect to host node1 port 22: Connection refused"
            return True, "real command output"

        engine._execute_command = exec_by_cmd
        ok, reason, missing = engine._check_command_available("crm_mon -1", "node1", "ssh")
        assert ok is True
        assert reason == "probe unreachable"
        assert missing == []

    def test_failed_probe_is_not_cached(self, monkeypatch):
        """Transport state can change mid-run - a failed probe must not
        be cached (unlike the MISS result, which is stable)."""
        engine = RulesEngine()
        probes = []

        def exec_by_cmd(cmd, node=None, method="ssh", user=None):
            if "command -v" in cmd:
                probes.append(cmd)
                return False, "Connection refused"
            return True, "x"

        engine._execute_command = exec_by_cmd
        first = engine._check_command_available("crm_mon -1", "node1", "ssh")
        second = engine._check_command_available("crm_mon -1", "node1", "ssh")
        assert first[1] == "probe unreachable" and second[1] == "probe unreachable"
        assert len(probes) == 2

    def test_genuine_missing_is_unchanged(self, monkeypatch):
        """The MISS path (probe answered MISSING) still reports the
        command as missing - F10 must not loosen that."""
        engine = RulesEngine()

        def exec_by_cmd(cmd, node=None, method="ssh", user=None):
            if "command -v" in cmd:
                return True, "MISSING\n"
            return True, "x"

        engine._execute_command = exec_by_cmd
        ok, reason, missing = engine._check_command_available("crm_mon -1", "node1", "ssh")
        assert ok is False
        assert "Commands not found" in reason
        assert missing == ["crm_mon"]
