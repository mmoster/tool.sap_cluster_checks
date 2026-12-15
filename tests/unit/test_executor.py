#!/usr/bin/env python3
"""Unit tests for lib/executor.py.

Argv construction is tested purely (no subprocess); local execution is
tested with real commands. The ssh paths are exercised end to end by the
live healthcheck runs against the example cluster.
"""

import json
import subprocess

import pytest

from sap_cluster_checks.executor import (  # noqa: E402
    SSH_BASE_OPTIONS,
    SSH_TRUST_NEW_OPTIONS,
    _failed_output,
    build_ansible_argv,
    build_scp_argv,
    build_ssh_argv,
    is_secret_key,
    is_trust_new_hosts,
    run_ansible,
    run_local,
    run_local_shell,
    run_scp,
    run_ssh,
    set_recording_path,
    set_trust_new_hosts,
)


@pytest.fixture(autouse=True)
def _reset_policy():
    """Keep the process-wide host-key policy from leaking between tests."""
    set_trust_new_hosts(False)
    yield
    set_trust_new_hosts(False)


def test_build_ssh_argv_root():
    argv = build_ssh_argv("hana-03", "crm_mon -1 | grep quorum")
    assert argv[0] == "ssh"
    assert argv[1:5] == SSH_BASE_OPTIONS
    assert argv[5:7] == ["-o", "ConnectTimeout=10"]
    assert argv[7] == "root@hana-03"
    # The command is ONE argv element, verbatim - no escaping anywhere
    assert argv[8] == "crm_mon -1 | grep quorum"
    assert len(argv) == 9


def test_build_ssh_argv_non_root_gets_remote_sudo():
    argv = build_ssh_argv("node1", "pcs status", user="admin")
    assert argv[7] == "admin@node1"
    assert argv[8] == "sudo pcs status"


def test_build_ssh_argv_no_user():
    argv = build_ssh_argv("node1", "true", user="")
    assert argv[7] == "node1"
    assert argv[8] == "true"


def test_build_ssh_argv_quotes_travel_verbatim():
    # Commands with single quotes must not be mangled - the whole point of
    # replacing the quote-escaping pattern
    cmd = "grep 'quorum|quorate' /var/log/messages"
    argv = build_ssh_argv("n", cmd)
    assert argv[-1] == cmd


def test_build_ssh_argv_custom_connect_timeout():
    argv = build_ssh_argv("n", "true", connect_timeout=5)
    assert "-o" in argv and "ConnectTimeout=5" in argv


def test_build_ansible_argv():
    argv = build_ansible_argv("node1", "crm_mon -1")
    assert argv == ["ansible", "node1", "-m", "shell", "-a", "crm_mon -1", "-o"]


# --- Ansible target validation: node names are re-read from saved config
# --- and derived from cluster/sosreport data; injection-shaped values must
# --- fail here, before any exec


@pytest.mark.parametrize(
    "bad_host",
    [
        "x; malicious",
        "x && malicious",
        "-oProxyCommand=evil",
        "--become",
        "node with space",
        "node\nnewline",
        "",
    ],
)
def test_build_ansible_argv_rejects_bad_hosts(bad_host):
    with pytest.raises(ValueError, match="[Hh]ost"):
        build_ansible_argv(bad_host, "crm_mon -1")


def test_run_local_success():
    ok, out = run_local(["echo", "hello"])
    assert ok
    assert out.strip() == "hello"


def test_run_local_failure():
    ok, out = run_local(["false"])
    assert not ok


def test_run_local_missing_binary():
    ok, out = run_local(["definitely-not-a-command-xyz"])
    assert not ok


def test_run_local_shell_pipeline():
    ok, out = run_local_shell("echo 'quorum ok' | grep -o quorum")
    assert ok
    assert out.strip() == "quorum"


def test_run_local_shell_timeout():
    ok, out = run_local_shell("sleep 5", timeout=1)
    assert not ok
    assert "timed out" in out


def test_ssh_base_options_strict_by_default():
    assert "StrictHostKeyChecking=yes" in SSH_BASE_OPTIONS
    assert "accept-new" not in " ".join(SSH_BASE_OPTIONS)


def test_ssh_trust_new_options():
    assert "StrictHostKeyChecking=accept-new" in SSH_TRUST_NEW_OPTIONS
    assert "StrictHostKeyChecking=yes" not in " ".join(SSH_TRUST_NEW_OPTIONS)


def test_build_ssh_argv_strict_by_default():
    argv = build_ssh_argv("n", "true")
    assert "StrictHostKeyChecking=yes" in argv
    assert "accept-new" not in argv


def test_build_ssh_argv_trust_new_flag():
    argv = build_ssh_argv("n", "true", trust_new_hosts=True)
    assert "StrictHostKeyChecking=accept-new" in argv
    assert "StrictHostKeyChecking=yes" not in argv


def _capture_ssh_argv(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv

        class R:
            returncode = 0
            stdout = ""

        return R()

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", fake_run)
    return captured


def test_run_ssh_respects_module_policy(monkeypatch):
    captured = _capture_ssh_argv(monkeypatch)
    set_trust_new_hosts(True)
    run_ssh("n", "true")
    assert "StrictHostKeyChecking=accept-new" in captured["argv"]
    set_trust_new_hosts(False)
    run_ssh("n", "true")
    assert "StrictHostKeyChecking=yes" in captured["argv"]


def test_build_scp_argv_remote_to_local():
    argv = build_scp_argv("hana-03", "/tmp/sos.tar.xz", "/local/dir/sos.tar.xz")
    assert argv[0] == "scp"
    assert argv[-2] == "root@hana-03:/tmp/sos.tar.xz"
    assert argv[-1] == "/local/dir/sos.tar.xz"
    assert "StrictHostKeyChecking=yes" in argv
    assert "BatchMode=yes" in argv


def test_build_scp_argv_non_root():
    argv = build_scp_argv("hana-03", "/tmp/f", "/local/f", user="admin")
    assert argv[-2] == "admin@hana-03:/tmp/f"


def test_run_scp_respects_module_policy(monkeypatch):
    captured = _capture_ssh_argv(monkeypatch)
    set_trust_new_hosts(True)
    run_scp("n", "/remote/f", "/local/f")
    assert captured["argv"][0] == "scp"
    assert "StrictHostKeyChecking=accept-new" in captured["argv"]
    set_trust_new_hosts(False)
    run_scp("n", "/remote/f", "/local/f")
    assert "StrictHostKeyChecking=yes" in captured["argv"]


def test_build_ssh_argv_extra_options():
    argv = build_ssh_argv("n", "sos report --batch", extra_options=["-o", "ServerAliveInterval=30"])
    assert "ServerAliveInterval=30" in argv
    assert "StrictHostKeyChecking=yes" in argv
    assert "BatchMode=yes" in argv
    # extra options must not displace the command (last element)
    assert argv[-1] == "sos report --batch"


# --- Host/user validation: config-sourced values must not be able to
# --- turn into ssh options (leading dash) or break the argv list


@pytest.mark.parametrize(
    "bad_host",
    [
        "-oProxyCommand=evil",
        "-L2022:attacker:22",
        "host with space",
        "host\nnewline",
        "",
        "   ",
    ],
)
def test_build_ssh_argv_rejects_bad_hosts(bad_host):
    with pytest.raises(ValueError, match="[Hh]ost"):
        build_ssh_argv(bad_host, "true")


@pytest.mark.parametrize(
    "bad_user",
    [
        "-o",
        "user name",
        "user\n",
        "  ",
    ],
)
def test_build_ssh_argv_rejects_bad_users(bad_user):
    with pytest.raises(ValueError, match="[Uu]ser"):
        build_ssh_argv("hana-03", "true", user=bad_user)


def test_build_scp_argv_rejects_bad_hosts():
    with pytest.raises(ValueError, match="[Hh]ost"):
        build_scp_argv("-oProxyCommand=evil", "/r", "/l")


def test_valid_hostnames_pass():
    argv = build_ssh_argv("hana-03.example.com", "true", user="root")
    assert "root@hana-03.example.com" in argv
    # IPv6 literals and IPs are legitimate
    argv = build_scp_argv("192.168.1.10", "/r", "/l")
    assert "root@192.168.1.10:/r" in argv


# --- Coverage round 4: error boundaries, ansible output handling, recording


def _fake_run(monkeypatch, result):
    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", lambda *a, **kw: result)


class _R:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_is_trust_new_hosts_reflects_the_policy():
    set_trust_new_hosts(True)
    assert is_trust_new_hosts() is True
    set_trust_new_hosts(False)
    assert is_trust_new_hosts() is False


def test_is_secret_key_rejects_non_strings():
    # None arrives from missing mapping values; a crash here would take
    # down the whole redaction seam
    assert is_secret_key(None) is False
    assert is_secret_key(123) is False


def test_failed_output_without_stderr_is_pure_stdout():
    assert _failed_output("stdout-only", "") == "stdout-only"
    assert _failed_output("stdout-only", None) == "stdout-only"


def test_run_local_timeout_is_reported(monkeypatch):
    def raise_timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=1)

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", raise_timeout)
    ok, out = run_local(["sleep", "5"])
    assert not ok
    assert "timed out" in out


def test_run_local_shell_generic_exception_is_reported(monkeypatch):
    def boom(cmd, **kwargs):
        raise RuntimeError("shell exploded")

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", boom)
    ok, out = run_local_shell("echo hi")
    assert not ok
    assert "shell exploded" in out


def test_run_ssh_timeout_is_reported(monkeypatch):
    def raise_timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=1)

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", raise_timeout)
    ok, out = run_ssh("n", "true")
    assert not ok
    assert "timed out" in out


def test_run_ssh_generic_exception_is_reported(monkeypatch):
    _fake_run(monkeypatch, None)

    def boom(argv, **kwargs):
        raise OSError("no ssh binary")

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", boom)
    ok, out = run_ssh("n", "true")
    assert not ok
    assert "no ssh binary" in out


def test_run_scp_timeout_is_reported(monkeypatch):
    def raise_timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=1)

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", raise_timeout)
    ok, out = run_scp("n", "/remote/f", "/local/f")
    assert not ok
    assert "timed out" in out


def test_run_scp_generic_exception_is_reported(monkeypatch):
    def boom(argv, **kwargs):
        raise OSError("no scp binary")

    monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", boom)
    ok, out = run_scp("n", "/remote/f", "/local/f")
    assert not ok
    assert "no scp binary" in out


class TestRunAnsible:
    def test_success_strips_the_module_banner(self, monkeypatch):
        _fake_run(monkeypatch, _R(stdout="hana-03 | CHANGED | rc=0 >>\ncrm_mon output"))
        ok, out = run_ansible("hana-03", "crm_mon -1")
        assert ok
        assert out == "crm_mon output"

    def test_success_without_banner_passes_output_through(self, monkeypatch):
        _fake_run(monkeypatch, _R(stdout="plain output"))
        ok, out = run_ansible("hana-03", "true")
        assert ok
        assert out == "plain output"

    def test_timeout_is_reported(self, monkeypatch):
        def raise_timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(cmd=argv, timeout=1)

        monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", raise_timeout)
        ok, out = run_ansible("hana-03", "crm_mon -1")
        assert not ok
        assert "timed out" in out

    def test_generic_exception_is_reported(self, monkeypatch):
        def boom(argv, **kwargs):
            raise OSError("no ansible binary")

        monkeypatch.setattr("sap_cluster_checks.executor.subprocess.run", boom)
        ok, out = run_ansible("hana-03", "crm_mon -1")
        assert not ok
        assert "no ansible binary" in out


class TestRecordingMode:
    """set_recording_path / SAP_HC_RECORD make every run_ssh call append
    one redacted JSON line (the corpus format tests replay offline)."""

    def _install_fake_ssh(self, monkeypatch, stdout="ok"):
        _fake_run(monkeypatch, _R(stdout=stdout))

    def test_run_ssh_appends_a_redacted_jsonl_line(self, tmp_path, monkeypatch):
        rec = tmp_path / "record.jsonl"
        set_recording_path(rec)
        try:
            self._install_fake_ssh(monkeypatch, stdout="fence_ipmilan passwd=hunter2")
            ok, _ = run_ssh("hana-03", "pcs stonith config passwd=hunter2")
            assert ok

            lines = [json.loads(line) for line in rec.read_text().splitlines()]
            assert len(lines) == 1
            assert lines[0]["kind"] == "ssh"
            assert lines[0]["host"] == "hana-03"
            assert "REDACTED" in lines[0]["cmd"]
            assert "hunter2" not in rec.read_text(), "secrets never hit disk"
            assert "REDACTED" in lines[0]["output"]
            assert (rec.stat().st_mode & 0o777) == 0o600
        finally:
            set_recording_path(None)

    def test_recording_errors_never_break_the_call(self, tmp_path, monkeypatch):
        # path in a missing directory: os.open fails inside the boundary
        set_recording_path(tmp_path / "no-such-dir" / "rec.jsonl")
        try:
            self._install_fake_ssh(monkeypatch)
            ok, out = run_ssh("hana-03", "true")
            assert ok
            assert out == "ok"
        finally:
            set_recording_path(None)

    def test_recording_failure_is_warned_once(self, tmp_path, monkeypatch, caplog):
        """X1 (review): the run continues, but an incomplete recording is
        reported once instead of surfacing only at replay time."""
        import logging

        from sap_cluster_checks import executor as ex

        monkeypatch.setattr(ex, "_recording_failed_warned", False)
        set_recording_path(tmp_path / "no-such-dir" / "rec.jsonl")
        try:
            self._install_fake_ssh(monkeypatch)
            with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.executor"):
                assert run_ssh("hana-03", "true")[0]
                assert run_ssh("hana-03", "true")[0]
        finally:
            set_recording_path(None)
        warnings = [r for r in caplog.records if "recording is incomplete" in r.getMessage()]
        assert len(warnings) == 1
        assert "no-such-dir" in warnings[0].getMessage()

    def test_env_var_recording_path(self, tmp_path, monkeypatch):
        rec = tmp_path / "env.jsonl"
        monkeypatch.setenv("SAP_HC_RECORD", str(rec))
        self._install_fake_ssh(monkeypatch)
        ok, _ = run_ssh("hana-03", "true")
        assert ok
        assert rec.exists(), "SAP_HC_RECORD alone must enable recording"
