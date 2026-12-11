"""E2 (Review Round 2): stderr discarded everywhere.

ssh/scp write their diagnostics to STDERR - 'Permission denied
(publickey)', 'Connection timed out', scp's 'No such file or
directory'. The executor returned stdout-only on failure, so an SSH
key problem surfaced downstream as the generic 'command produced no
output (service down or command unavailable on this node)'.

The contract after the fix: failure output includes the real reason.
For run_ssh ONLY transport-level failures (exit code 255 - ssh itself
could not connect/auth) carry their stderr; a REMOTE command failure
(rmote exit code, e.g. 127 command-not-found) keeps pure stdout so the
E1 transport-vs-command heuristic stays sound.
"""

from types import SimpleNamespace

import pytest

import sap_cluster_checks.executor as executor_mod
from sap_cluster_checks.executor import run_local_shell, run_scp, run_ssh, set_trust_new_hosts


@pytest.fixture(autouse=True)
def _reset_policy():
    set_trust_new_hosts(False)
    yield
    set_trust_new_hosts(False)


def _fake_result(monkeypatch, returncode, stdout="", stderr=""):
    def fake_run(argv, **kwargs):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(executor_mod.subprocess, "run", fake_run)


class TestSshStderr:
    def test_transport_failure_carries_the_real_reason(self, monkeypatch):
        _fake_result(
            monkeypatch,
            255,
            stdout="",
            stderr="Permission denied (publickey,password).\r\n",
        )
        success, output = run_ssh("hana-03", "crm_mon -1")
        assert success is False
        assert "Permission denied (publickey" in output, (
            "an SSH key problem must surface as itself - the old "
            "stdout-only return made every access error read as "
            "'service down'"
        )

    def test_remote_command_failure_keeps_pure_stdout(self, monkeypatch):
        # negative pin for the E1 heuristic: a command that is simply
        # missing on the remote node (bash's message on stderr) must NOT
        # be counted as a transport failure by output-non-empty
        _fake_result(
            monkeypatch,
            127,
            stdout="",
            stderr="bash: crm_mon: command not found",
        )
        success, output = run_ssh("hana-03", "crm_mon -1")
        assert success is False
        assert output == "", (
            "only exit 255 (ssh itself failing) appends stderr - remote "
            "command failures keep pure stdout so 'unreachable' stays "
            "distinguishable from 'command not installed'"
        )

    def test_success_output_unpolluted_by_stderr(self, monkeypatch):
        _fake_result(
            monkeypatch,
            0,
            stdout="Quorate: Yes",
            stderr="warning: something harmless",
        )
        success, output = run_ssh("hana-03", "crm_mon -1")
        assert success is True
        assert output == "Quorate: Yes", "parsers run against stdout only"

    def test_transport_failure_with_stdout_appends_stderr(self, monkeypatch):
        _fake_result(
            monkeypatch,
            255,
            stdout="partial",
            stderr="Connection timed out",
        )
        success, output = run_ssh("hana-03", "crm_mon -1")
        assert "Connection timed out" in output
        assert "partial" in output


class TestScpStderr:
    def test_scp_failure_carries_the_reason(self, monkeypatch):
        _fake_result(
            monkeypatch,
            1,
            stdout="",
            stderr="scp: /var/lib/pacemaker/cib/cib.xml: No such file or directory",
        )
        success, output = run_scp("hana-03", "/var/lib/pacemaker/cib/cib.xml", "/tmp/x")
        assert success is False
        assert "No such file or directory" in output, (
            "scp failures are diagnosable from their stderr reason"
        )


class TestLocalShellStderr:
    def test_local_failure_carries_stderr(self):
        success, output = run_local_shell("echo boom 1>&2; exit 1")
        assert success is False
        assert "boom" in output, (
            "local pipeline failures (pcs errors and friends) must "
            "carry their stderr into the error message"
        )

    def test_local_success_unpolluted(self):
        success, output = run_local_shell("echo clean")
        assert success is True
        assert "clean" in output


class TestAnsibleStderr:
    def test_ansible_failure_carries_stderr(self, monkeypatch):
        _fake_result(
            monkeypatch,
            4,
            stdout="",
            stderr="hana-03 | UNREACHABLE!: Failed to connect to the host",
        )
        from sap_cluster_checks.executor import run_ansible

        success, output = run_ansible("hana-03", "crm_mon -1")
        assert success is False
        assert "UNREACHABLE" in output, (
            "an ansible unreachability is its own diagnosis - not 'service down'"
        )
