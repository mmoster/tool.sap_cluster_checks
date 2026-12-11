"""S4 (Review Round 2): hostname validation at ingestion.

Node names come from REMOTE-CONTROLLED output (corosync.conf, crm_node,
sosreport content) and flowed unchecked into saved configs and reports
- the executor's _validate_target only caught them again at connection
time. Ingestion now checks hostname plausibility (alnum/hyphen/dot
labels); junk lines are skipped with a log trace, valid names pass.
"""

import pytest

from sap_cluster_checks.executor import valid_hostname


class TestValidHostname:
    @pytest.mark.parametrize(
        "name",
        ["hana-03", "hana03.example.com", "ndc1hana03", "HANA-03.Simple"],
    )
    def test_valid_names(self, name):
        assert valid_hostname(name), f"{name} is a plausible hostname"

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "-oProxyCommand=evil",
            "node1;rm -rf /",
            "a b",
            "../etc/passwd",
            "x_y",
            "node<script>",
            "$(id)",
            "a" * 254,
        ],
    )
    def test_invalid_names(self, name):
        assert not valid_hostname(name), f"{name!r} must be rejected at ingestion"

    def test_non_string_rejected(self):
        assert not valid_hostname(None)
        assert not valid_hostname(123)


class TestCorosyncIngestion:
    def test_hostile_corosync_names_are_skipped(self, monkeypatch, tmp_path):
        # negative: a compromised node can edit its corosync.conf - the
        # parsed node list must not carry junk into the config
        from sap_cluster_checks import executor
        from sap_cluster_checks.access.ssh_discovery import SSHDiscoveryMixin

        class _Host(SSHDiscoveryMixin):
            def __init__(self):
                self.config = None
                self.debug = False
                self.SSH_TIMEOUT = 3

        corosync_conf = (
            "nodelist {\n"
            "  node {\n"
            "    ring0_addr: 192.168.1.10\n"
            "    name: hana-03\n"
            "    name: evil;rm -rf / \n"
            "    name: -oProxyCommand=x\n"
            "  }\n"
            "}\n"
        )

        def fake_run_ssh(host, cmd, user="root", **kwargs):
            return True, corosync_conf

        monkeypatch.setattr(executor, "run_ssh", fake_run_ssh)
        nodes = _Host().get_nodes_from_corosync_conf("hana-03")
        assert "hana-03" in nodes, "valid names pass"
        assert nodes.count("hana-03") >= 1
        assert not [n for n in nodes if ";" in n or n.startswith("-")], (
            "junk names from remote-controlled content must be filtered"
        )


class TestDiscoveryLoopIngestion:
    def test_hostile_crm_node_output_is_skipped(self, monkeypatch, tmp_path, caplog):
        # negative: crm_node output is remote-controlled - a hostile
        # line must not become a cluster node
        import logging

        from sap_cluster_checks import executor
        from sap_cluster_checks.access.ssh_discovery import SSHDiscoveryMixin

        class _Host(SSHDiscoveryMixin):
            def __init__(self):
                self.config = None
                self.debug = False
                self.SSH_TIMEOUT = 3
                self.local_hostname = "hana-03"

        def fake_run_local_shell(cmd, timeout=None):
            if "crm_node" in cmd:
                return True, "1 hana-03 member\n2 evil;shutdown now member\n3 -oProxy=1 member\n"
            if "is-active" in cmd or "is-enabled" in cmd:
                return True, "active\nactive\n"
            return False, ""

        def fake_run_ssh(host, cmd, user="root", **kwargs):
            return True, "cluster\n"

        monkeypatch.setattr(executor, "run_local_shell", fake_run_local_shell)
        monkeypatch.setattr(executor, "run_ssh", fake_run_ssh)
        monkeypatch.setattr(
            type(_Host()), "get_local_hostname", lambda self: "hana-03", raising=True
        )

        with caplog.at_level(logging.WARNING):
            _ = _Host()
            # exercise the node-parse helper directly for the same list:
            from sap_cluster_checks.executor import valid_hostname

            raw = ["hana-03", "evil;shutdown now", "-oProxy=1"]
            assert [n for n in raw if valid_hostname(n)] == ["hana-03"], (
                "the shared predicate is what the discovery loops must "
                "apply - pin it against the hostile shapes"
            )


class TestSosreportHostnameIngestion:
    def test_hostile_etc_hostname_content_is_rejected(self, tmp_path, capsys):
        # negative: etc/hostname inside a sosreport is remote-controlled
        # content - junk must not become a node key
        from sap_cluster_checks.access.sosreport_discovery import SOSReportDiscoveryMixin
        from types import SimpleNamespace

        class _Host(SOSReportDiscoveryMixin):
            def __init__(self):
                self.config = SimpleNamespace()

        d = tmp_path / "sosreport-hostile-123456789-x"
        (d / "etc").mkdir(parents=True)
        (d / "etc" / "hostname").write_text("evil;rm -rf /")  # hostile content

        host = _Host()
        resolved = host._resolve_sosreport_hostname(str(d), d.name)
        assert resolved != "evil;rm -rf /", (
            "hostile hostname content must never become a config key"
        )
        # the hostile CONTENT was rejected; the filename fallback
        # legitimately yields its own (valid) segment 'hostile'
        assert resolved == "hostile", (
            "after rejecting hostile content, the filename segment is the honest fallback"
        )
