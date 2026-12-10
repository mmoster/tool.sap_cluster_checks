#!/usr/bin/env python3
"""Unit tests for lib/executor.py.

Argv construction is tested purely (no subprocess); local execution is
tested with real commands. The ssh paths are exercised end to end by the
live healthcheck runs against the example cluster.
"""

import pytest

from tool.sap_cluster_checks.executor import (  # noqa: E402
    SSH_BASE_OPTIONS,
    SSH_TRUST_NEW_OPTIONS,
    build_ansible_argv,
    build_scp_argv,
    build_ssh_argv,
    run_local,
    run_local_shell,
    run_scp,
    run_ssh,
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

    monkeypatch.setattr("tool.sap_cluster_checks.executor.subprocess.run", fake_run)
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
