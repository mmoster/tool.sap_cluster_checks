"""Ansible execution paths: argv validation and engine routing (SEC-2).

The ansible method used to build 'ansible <node> -m shell -a ...'
manually and run it through a local shell with the node interpolated
unquoted - while SECURITY.md claimed "never shell=True". Both call
sites (rules engine, install status) now route through
executor.run_ansible, and build_ansible_argv validates the host like
SSH targets (nodes come from saved config and cluster/sosreport data;
a trusted control node does not make those values trusted input).
"""

import pytest

from sap_cluster_checks import executor
from sap_cluster_checks.rules.engine import RulesEngine


class TestBuildAnsibleArgvValidation:
    def test_valid_host_passes(self):
        argv = executor.build_ansible_argv("hana-03", "crm_mon -1")
        assert argv == ["ansible", "hana-03", "-m", "shell", "-a", "crm_mon -1", "-o"]

    @pytest.mark.parametrize(
        "host",
        [
            "x; malicious",  # command smuggling
            "x && rm -rf /",  # chaining
            "-oProxyCommand=evil",  # ssh-style option smuggling
            " node",  # leading whitespace
            "node ",  # trailing whitespace
            "",
        ],
    )
    def test_injection_shaped_hosts_are_rejected(self, host):
        with pytest.raises(ValueError):
            executor.build_ansible_argv(host, "crm_mon -1")

    def test_substitution_string_is_inert_in_argv_form(self):
        # '$(reboot)' has no whitespace/dash, so the pre-R-9 validation
        # let it through - harmless in argv form (no local shell
        # evaluates it), but R-9 (re-review 2026-12-17) now rejects it
        # outright as an implausible hostname: fail at build time, not
        # at inventory-match time.
        with pytest.raises(ValueError, match="plausible hostname"):
            executor.build_ansible_argv("$(reboot)", "true")

        # a real hostname stays a literal argv element, never executed
        argv = executor.build_ansible_argv("hana-03", "true")
        assert argv[1] == "hana-03"


class TestEngineRoutesThroughExecutor:
    def test_ansible_method_uses_run_ansible(self, monkeypatch):
        """The engine must not build an 'ansible <node> ...' shell string."""
        captured = {}

        def fake_run_ansible(host, remote_cmd, timeout=None):
            captured["host"] = host
            captured["cmd"] = remote_cmd
            return True, "command output"

        monkeypatch.setattr(executor, "run_ansible", fake_run_ansible)
        engine = RulesEngine()
        ok, output = engine._execute_command_raw("crm_mon -1", node="hana-03", method="ansible")
        assert ok and output == "command output"
        assert captured["host"] == "hana-03"
        assert captured["cmd"] == "crm_mon -1"

    def test_ansible_method_rejects_injection_node(self, monkeypatch, capsys):
        """An injection-shaped node fails closed (no execution happens).

        The real run_ansible runs (its build_ansible_argv validates);
        only subprocess execution is intercepted to prove nothing runs.
        """
        executed = []

        def fake_subprocess_run(argv, **kwargs):
            executed.append(argv)
            raise AssertionError("nothing must have been executed")

        monkeypatch.setattr(executor.subprocess, "run", fake_subprocess_run)
        engine = RulesEngine()
        ok, output = engine._execute_command_raw(
            "crm_mon -1", node="x; malicious", method="ansible"
        )
        assert not ok
        assert "Invalid host" in output
        assert executed == []

    def test_local_method_uses_run_local_shell(self, monkeypatch):
        captured = {}

        def fake_shell(cmd, timeout=None):
            captured["cmd"] = cmd
            return True, "local output"

        monkeypatch.setattr(executor, "run_local_shell", fake_shell)
        engine = RulesEngine()
        ok, output = engine._execute_command_raw("pgrep corosync", node=None, method="local")
        assert ok and output == "local output"
        assert captured["cmd"] == "pgrep corosync"


class TestInstallStatusRoutesThroughExecutor:
    def _host(self, monkeypatch, method, node, cmd="systemctl is-active pcsd"):

        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        host = InstallStatusMixin.__new__(InstallStatusMixin)
        host.debug = False
        captured = {}

        def fake_shell(c, timeout=None):
            captured["local"] = c
            return True, "output"

        def fake_ssh(n, c, user="root", timeout=None):
            captured["ssh"] = (n, c, user)
            return True, "output"

        monkeypatch.setattr(executor, "run_local_shell", fake_shell)
        monkeypatch.setattr(executor, "run_ssh", fake_ssh)
        result = host._execute_check_cmd(cmd, node, method)
        return result, captured

    def test_local_method(self, monkeypatch):
        result, captured = self._host(monkeypatch, "local", "ignored")
        assert result == (True, "output")
        assert captured["local"] == "systemctl is-active pcsd"
        assert "ssh" not in captured

    def test_ssh_method(self, monkeypatch):
        result, captured = self._host(monkeypatch, "ssh", "hana-03")
        assert result == (True, "output")
        assert captured["ssh"][0] == "hana-03"

    def test_unsupported_method(self, monkeypatch):
        # B8: the output slot stays EMPTY - callers treat any truthy
        # output as command output and would parse a message as data
        result, captured = self._host(monkeypatch, "carrier-pigeon", "hana-03")
        assert result == (False, "")
        assert captured == {}
