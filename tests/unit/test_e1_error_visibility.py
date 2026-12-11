"""E1 priority sites (Review Round 2): silent except-Exception handlers
that HID failures - each fix keeps the operational behavior but makes
the failure VISIBLE, and where the old code failed OPEN it now fails
closed with an honest undeterminable verdict.

User rule [[negative-path-testing]] in its purest form: a failing
probe, an unknown gate name or a crashed installer status must never
masquerade as a healthy result.
"""

import logging
from types import SimpleNamespace



# ---------------------------------------------------------------------------
# 1. GateRegistry fail-open (cli)
# ---------------------------------------------------------------------------


class TestGateRegistryVisibility:
    def _registry(self):
        from sap_cluster_checks.cli import GateRegistry

        r = GateRegistry()
        r.register("known_gate", lambda: True)
        r.register("raising_gate", lambda: (_ for _ in ()).throw(ValueError("boom")))
        return r

    def test_unknown_gate_name_is_detected_not_silent(self, caplog):
        # negative: a typo'd gate from the manifest must be VISIBLE -
        # silently failing open made check gating drift undetectable
        r = self._registry()
        with caplog.at_level(logging.WARNING):
            result = r.evaluate("typo_gate_name")
        assert result is True  # documented fail-open behavior preserved
        assert any("typo_gate_name" in rec.message for rec in caplog.records), (
            "an unknown gate name is a manifest/registration drift bug - "
            "the old handler returned True without any trace"
        )

    def test_gate_exception_is_detected_not_silent(self, caplog):
        r = self._registry()
        with caplog.at_level(logging.WARNING):
            result = r.evaluate("raising_gate")
        assert result is True  # documented fail-open behavior preserved
        matched = [rec for rec in caplog.records if "raising_gate" in rec.message]
        assert matched and "ValueError" in matched[0].getMessage(), (
            "a gate function crashing is a tool bug - the old handler "
            "swallowed the exception without any trace"
        )

    def test_known_gate_evaluates_without_noise(self, caplog):
        # positive: healthy operation logs nothing
        r = self._registry()
        with caplog.at_level(logging.WARNING):
            assert r.evaluate("known_gate") is True
        assert not caplog.records

    def test_manifest_gate_names_validated_against_registry(self, tmp_path):
        # negative: dispatch manifest gates must match registered gates
        manifest = tmp_path / "check_dispatch.yaml"
        manifest.write_text(
            "steps:\n"
            "  test_step:\n"
            "    step_number: 1\n"
            "    phases:\n"
            "      - name: phase1\n"
            "        checks:\n"
            "          - check_id: CHK_A\n"
            "            gate: hana_instaled  # typo\n"
        )
        from sap_cluster_checks.rules.dispatch import CheckDispatch

        d = CheckDispatch(manifest_path=str(manifest))
        d.load()
        warnings = d.validate_against_rules(
            [], known_gates={"hana_installed", "hana_resource_running"}
        )
        assert any("hana_instaled" in w for w in warnings), (
            "a gate name no registry knows is undetectable drift - the "
            "manifest validation must name it"
        )

    def test_manifest_known_gates_validate_clean(self, tmp_path):
        manifest = tmp_path / "check_dispatch.yaml"
        manifest.write_text(
            "steps:\n"
            "  test_step:\n"
            "    step_number: 1\n"
            "    phases:\n"
            "      - name: phase1\n"
            "        checks:\n"
            "          - check_id: CHK_A\n"
            "            gate: hana_installed\n"
        )
        from sap_cluster_checks.rules.dispatch import CheckDispatch

        d = CheckDispatch(manifest_path=str(manifest))
        d.load()
        warnings = d.validate_against_rules([], known_gates={"hana_installed"})
        assert not [w for w in warnings if "gate" in w]


# ---------------------------------------------------------------------------
# 2. The final install-status probe fails closed (steps)
# ---------------------------------------------------------------------------


class TestInstallProbeFailsClosed:
    def _fake_check(self, probe):

        return SimpleNamespace(check_install_status=probe)

    def test_crashed_probe_is_undeterminable_not_complete(self, caplog, tmp_path):
        # negative: the old handler left install_complete at its True
        # initial value - a crashed probe reported 'fully configured'
        from sap_cluster_checks.lib.steps import final_install_status

        def exploding():
            raise RuntimeError("probe crashed")

        with caplog.at_level(logging.WARNING):
            complete, steps_done, missing, unknown, status = final_install_status(
                self._fake_check(exploding)
            )
        assert complete is False, "a crashed probe must not inherit the 'configured' default"
        assert unknown == 7, "all steps become undeterminable, none 'missing'"
        assert missing == []
        assert any("probe" in rec.message.lower() for rec in caplog.records), (
            "the probe crash itself must be diagnosable"
        )

    def test_healthy_probe_reports_steps(self, caplog):
        from sap_cluster_checks.lib.steps import final_install_status

        ok = {
            k: True
            for k in (
                "subscription_registered",
                "repos_enabled",
                "packages_installed",
                "pcsd_running",
                "cluster_configured",
                "stonith_configured",
                "hana_resources",
            )
        }
        complete, steps_done, missing, unknown, _ = final_install_status(
            self._fake_check(lambda: dict(ok))
        )
        assert complete is True and steps_done == 7 and unknown == 0


# ---------------------------------------------------------------------------
# 3. update-check: silent pass becomes a debug diagnostic (utils)
# ---------------------------------------------------------------------------


class TestUpdateCheckLogging:
    def test_update_check_failure_is_diagnosable(self, caplog, monkeypatch):
        # negative: update check failing must log (DEBUG is right for
        # this low-stakes probe) instead of a bare silent pass
        from sap_cluster_checks.lib import utils as utils_mod

        def exploding_git(*args, **kwargs):
            raise RuntimeError("git binary missing")

        monkeypatch.setattr(utils_mod.subprocess, "run", exploding_git)
        with caplog.at_level(logging.DEBUG):
            utils_mod.check_for_updates()  # must not raise
        assert any("update" in rec.message.lower() for rec in caplog.records), (
            "the handler must leave a diagnostic trace"
        )


# ---------------------------------------------------------------------------
# 4. extract_cluster_config_from_cib: the CIB block logs its failures
# ---------------------------------------------------------------------------


class TestSosreportCibBlockVisibility:
    def test_cib_parser_crash_is_diagnosable(self, tmp_path, caplog, monkeypatch):
        # negative: the whole CIB extraction used to disappear into
        # 'except Exception: pass' - now the traceback lands in the log
        import sap_cluster_checks.lib.cib_parser as cib_mod
        from sap_cluster_checks.access.sosreport_discovery import (
            SOSReportDiscoveryMixin,
        )

        class ExplodingParser:
            @staticmethod
            def from_sosreport(path):
                raise RuntimeError("cib unreadable")

        monkeypatch.setattr(cib_mod, "CIBParser", ExplodingParser)

        class _Host(SOSReportDiscoveryMixin):
            def __init__(self):
                self.config = SimpleNamespace(clusters={})

        host = _Host()
        with caplog.at_level(logging.WARNING):
            result = host.extract_cluster_config_from_cib(str(tmp_path))
        assert "cib" in str(result).lower() or result == {} or result
        matched = [rec for rec in caplog.records if "cib" in rec.getMessage().lower()]
        assert matched, (
            "a CIB-parse crash must appear in the log - it decides whether "
            "SID/stonith config exists at all"
        )


# ---------------------------------------------------------------------------
# 5. ssh_discovery: SSH failure is distinguishable from absent attributes
# ---------------------------------------------------------------------------


class TestSshProbeFailureDistinguishable:
    def test_unreachable_host_is_reported_not_misread(self, caplog, monkeypatch, tmp_path):
        # negative: run_ssh_cmd returned "" for BOTH 'probe succeeded,
        # attribute absent' AND 'SSH failed' - an unreachable node
        # silently produced an empty hana_info that read as
        # 'nothing configured'. The failure must leave a log trace.
        from sap_cluster_checks import executor
        from sap_cluster_checks.access.ssh_discovery import SSHDiscoveryMixin

        class _Host(SSHDiscoveryMixin):
            def __init__(self):
                self.config = SimpleNamespace(clusters={})
                self.debug = False
                self.SSH_TIMEOUT = 3

        def failing_run_ssh(*args, **kwargs):
            return False, "SSH connection refused"

        monkeypatch.setattr(executor, "run_ssh", failing_run_ssh)
        host = _Host()
        with caplog.at_level(logging.INFO):
            host.discover_hana_info("node1")
        assert any(
            "node1" in rec.getMessage() and "fail" in rec.getMessage().lower()
            for rec in caplog.records
        ), (
            "every probe failing means the node is unreachable - that must "
            "be distinguishable from a reachable node with no attributes"
        )
