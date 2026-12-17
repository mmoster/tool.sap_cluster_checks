"""M3 (five-pillar review): no executor bypasses, and the recording is
complete.

- ssh_discovery's four direct subprocess calls went through no
  validation, no banner stripping, no E2 stderr, and no recording.
- run_ansible supports module= (ping) and inventory=, validates both,
  and records every call; run_local keeps stderr on failure and
  records too - the SAP_HC_RECORD corpus used to miss ansible entirely.
- cib_parser keeps pcs's stderr when it rejects a malformed CIB."""

import json
import logging

import pytest

import sap_cluster_checks.executor as ex
from sap_cluster_checks.lib import cib_parser


class TestBuildAnsibleArgv:
    def test_shell_module_default_shape(self):
        argv = ex.build_ansible_argv("hana-03", "crm_mon -1")
        assert argv == ["ansible", "hana-03", "-m", "shell", "-a", "crm_mon -1", "-o"]

    def test_ping_module_without_command(self):
        argv = ex.build_ansible_argv("hana-03", None, module="ping")
        assert argv == ["ansible", "hana-03", "-m", "ping", "-o"]

    def test_inventory_is_appended_and_validated(self):
        argv = ex.build_ansible_argv("hana-03", "true", inventory="/etc/ansible/hosts")
        assert argv[:4] == ["ansible", "hana-03", "-i", "/etc/ansible/hosts"]

    def test_injection_shaped_host_is_rejected(self):
        for bad in ("-oProxyCommand=x", "host with space", ""):
            with pytest.raises(ValueError):
                ex.build_ansible_argv(bad, "true")

    def test_injection_shaped_inventory_is_rejected(self):
        for bad in ("-i", "--extra-vars=x", " /path", "/path "):
            with pytest.raises(ValueError):
                ex.build_ansible_argv("hana-03", "true", inventory=bad)


class TestRunLocal:
    def test_failure_keeps_stderr(self, monkeypatch):
        """E2/M3: run_local used to drop stderr, so a failing local probe
        returned an empty string with no reason."""

        class R:
            returncode = 2
            stdout = ""
            stderr = "ansible-inventory: config error"

        monkeypatch.setattr(ex.subprocess, "run", lambda *a, **kw: R())
        ok, output = ex.run_local(["ansible-inventory", "--list"])
        assert ok is False
        assert "config error" in output

    def test_success_is_pure_stdout(self, monkeypatch):
        class R:
            returncode = 0
            stdout = "hana-03\n"
            stderr = "noise"

        monkeypatch.setattr(ex.subprocess, "run", lambda *a, **kw: R())
        assert ex.run_local(["hostname", "-s"]) == (True, "hana-03\n")

    def test_non_list_argv_is_rejected(self):
        with pytest.raises(ValueError):
            ex.run_local("hostname -s")

    def test_recorded_kind_local(self, tmp_path, monkeypatch):
        rec = tmp_path / "rec.jsonl"
        ex.set_recording_path(rec)
        try:

            class R:
                returncode = 0
                stdout = "ok\n"
                stderr = ""

            monkeypatch.setattr(ex.subprocess, "run", lambda *a, **kw: R())
            ex.run_local(["hostname", "-s"])
        finally:
            ex.set_recording_path(None)
        record = json.loads(rec.read_text().splitlines()[0])
        assert record["kind"] == "local"
        assert record["cmd"] == "hostname -s"


class TestRunAnsibleInventory:
    def test_argv_and_inventory(self, monkeypatch):
        seen = {}

        def fake_run_local(argv, timeout=None):
            seen["argv"] = argv
            return True, "{}"

        monkeypatch.setattr(ex, "run_local", fake_run_local)
        ok, _ = ex.run_ansible_inventory("/etc/ansible/hosts")
        assert ok
        assert seen["argv"] == ["ansible-inventory", "--list", "--yaml", "-i", "/etc/ansible/hosts"]

    def test_no_inventory_omits_the_flag(self, monkeypatch):
        seen = {}

        def fake_run_local(argv, timeout=None):
            seen["argv"] = argv
            return True, "{}"

        monkeypatch.setattr(ex, "run_local", fake_run_local)
        ex.run_ansible_inventory(None)
        assert seen["argv"] == ["ansible-inventory", "--list", "--yaml"]

    def test_bad_inventory_is_rejected(self):
        with pytest.raises(ValueError):
            ex.run_ansible_inventory("--private-key=x")


class TestRunAnsibleRecording:
    def test_recorded_kind_ansible(self, tmp_path, monkeypatch):
        rec = tmp_path / "rec.jsonl"
        ex.set_recording_path(rec)

        class R:
            returncode = 0
            stdout = "hana-03 | SUCCESS | rc=0 >> abc\n"
            stderr = ""

        monkeypatch.setattr(ex.subprocess, "run", lambda *a, **kw: R())
        try:
            ok, output = ex.run_ansible("hana-03", "cat /etc/machine-id", inventory="/inv")
        finally:
            ex.set_recording_path(None)
        assert ok
        assert output == "abc"  # banner stripped
        record = json.loads(rec.read_text().splitlines()[0])
        assert record["kind"] == "ansible"
        assert record["host"] == "hana-03"
        assert record["cmd"] == "cat /etc/machine-id"
        assert record["inventory"] == "/inv"

    def test_unreachable_lands_on_stderr(self, monkeypatch):
        class R:
            returncode = 4
            stdout = ""
            stderr = "hana-03 | UNREACHABLE! => ..."

        monkeypatch.setattr(ex.subprocess, "run", lambda *a, **kw: R())
        ok, output = ex.run_ansible("hana-03", "true")
        assert ok is False
        assert "UNREACHABLE" in output


class TestDiscoveryGoesThroughTheExecutor:
    def _disc(self, tmp_path):
        from sap_cluster_checks.access.discover_access import AccessDiscovery

        return AccessDiscovery(config_dir=str(tmp_path))

    def test_machine_id_ansible_uses_run_ansible(self, tmp_path, monkeypatch):
        disc = self._disc(tmp_path)
        monkeypatch.setattr(
            ex,
            "run_ansible",
            lambda host, cmd=None, timeout=None, module="shell", inventory=None: (
                True,
                "0123abcd\n",
            ),
        )
        assert disc.get_machine_id_ansible("hana-03") == "0123abcd"

    def test_machine_id_rejects_option_shaped_host(self, tmp_path):
        disc = self._disc(tmp_path)
        assert disc.get_machine_id_ansible("-oProxyCommand=x") is None

    def test_ansible_access_rejects_option_shaped_host(self, tmp_path):
        disc = self._disc(tmp_path)
        assert disc.check_ansible_access("-i/tmp/x") is False

    def test_ansible_inventory_path_from_config_is_validated(self, tmp_path, caplog):
        disc = self._disc(tmp_path)
        disc.config.ansible_inventory_path = "--private-key=x"
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.access.ssh_discovery"):
            assert disc.get_ansible_hosts() == {}
        assert "not run" in caplog.text


class TestCibParserKeepsStderr:
    def test_rejected_cib_carries_the_reason(self, tmp_path, monkeypatch):
        parser = cib_parser.CIBParser.__new__(cib_parser.CIBParser)
        parser.cib_path = "/tmp/does-not-matter"
        parser._pcs_available = True
        parser._cache = {}

        class R:
            returncode = 1
            stdout = ""
            stderr = "Error: unable to parse cib.xml - XML parse error"

        # S-5: run_local keeps stderr on failure (E2)
        monkeypatch.setattr(
            cib_parser._executor_mod,
            "run_local",
            lambda argv, timeout=None: (False, "Error: unable to parse cib.xml - XML parse error"),
        )
        monkeypatch.setattr(cib_parser.Path, "exists", lambda self: True)
        ok, output = parser._run_pcs("resource")
        assert ok is False
        assert "XML parse error" in output, "the rejection reason, not an empty string"

    def test_available_and_success_paths_unchanged(self, tmp_path, monkeypatch):
        parser = cib_parser.CIBParser.__new__(cib_parser.CIBParser)
        parser.cib_path = "/tmp/cib"
        parser._pcs_available = True
        parser._cache = {}

        monkeypatch.setattr(
            cib_parser._executor_mod, "run_local", lambda argv, timeout=None: (True, "resources\n")
        )
        monkeypatch.setattr(cib_parser.Path, "exists", lambda self: True)
        assert parser._run_pcs("resource", cache_key="r") == (True, "resources")
        assert parser._cache["r"] == "resources"
