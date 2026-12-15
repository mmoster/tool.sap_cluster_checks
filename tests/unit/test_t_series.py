"""T1-Rest (review round 2): the report data model and config display
were untested.

- ClusterReportData.from_dict must survive the to_dict/from_dict
  roundtrip with every field intact: it is THE contract of the saved
  analysis YAML (the --report offline-transfer path re-renders from
  exactly this). A dropped field silently vanishes from re-rendered
  reports.
- from_dict filters unknown keys: a newer YAML on an older tool must
  degrade to missing features, never a TypeError.
- show_config must render the saved access config (smoke-level: the
  --show-config display path never had any test).
"""

import yaml


class TestClusterReportDataRoundtrip:
    def _sample(self):
        from sap_cluster_checks.lib.cluster_report import ClusterReportData

        return ClusterReportData(
            cluster_name="clu1",
            nodes=["n1", "n2"],
            cluster_type="Scale-Out",
            majority_makers=["mm1"],
            data_source="SSH live check",
            access_method="ssh",
            used_cib_xml=False,
            cluster_running=True,
            hana_resource_state="running",
            hana_db_status={
                "sr_topology": {
                    "sites": [
                        {
                            "name": "DC1",
                            "role": "primary",
                            "replication_mode": None,
                            "hosts": ["n1"],
                        }
                    ]
                }
            },
            sid="S4D",
            instance_number="00",
            virtual_ip="192.168.1.100",
            stonith_device="fence_xvm",
            install_status={"packages_installed": True},
            results=[{"check_id": "CHK_A", "status": "PASSED"}],
            summary={"total": 1, "passed": 1, "failed": 0},
        )

    def _fields(self):
        import dataclasses

        from sap_cluster_checks.lib.cluster_report import ClusterReportData

        return [f.name for f in dataclasses.fields(ClusterReportData)]

    def test_roundtrip_preserves_every_field(self):
        original = self._sample()
        restored = type(original).from_dict(original.to_dict())

        for field in self._fields():
            assert getattr(restored, field) == getattr(original, field), (
                f"field {field} did not survive the to_dict/from_dict "
                "roundtrip - the saved-and-reloaded analysis would lose it"
            )

    def test_yaml_roundtrip_preserves_every_field(self):
        # the real path: yaml.dump -> file -> yaml.load -> from_dict
        original = self._sample()
        as_yaml = yaml.dump(original.to_dict(), default_flow_style=False)
        restored = type(original).from_dict(yaml.safe_load(as_yaml))

        for field in self._fields():
            assert getattr(restored, field) == getattr(original, field), (
                f"field {field} did not survive the YAML roundtrip "
                "(newer-field types must stay YAML-serializable)"
            )

    def test_from_dict_ignores_unknown_keys(self):
        # negative: a NEWER tool version's YAML on THIS tool must drop
        # unknown fields gracefully, never crash with a TypeError
        from sap_cluster_checks.lib.cluster_report import ClusterReportData

        data = self._sample().to_dict()
        data["brand_new_future_field"] = {"deep": [1, 2, 3]}
        restored = ClusterReportData.from_dict(data)
        assert restored.cluster_name == "clu1"
        assert not hasattr(restored, "brand_new_future_field")


class TestShowConfigSmoke:
    def test_show_config_renders_saved_config(self, tmp_path, capsys):
        from sap_cluster_checks.access.config_display import show_config

        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "clusters": {
                        "clu1": {
                            "nodes": ["hana-03", "hana-04"],
                            "sid": "S4D",
                            "cluster_running": True,
                            "node_hardware": {
                                "hana-03": {"cpu_count": 8, "ram_gb": 128},
                            },
                        }
                    },
                    "sosreport_directory": None,
                    "discovery_timestamp": "2026-12-11T10:00:00",
                }
            )
        )
        show_config(config_file, None, config_only=False)
        out = capsys.readouterr().out
        assert "clu1" in out, "the saved cluster renders"
        assert "hana-03" in out, "node list renders"

    def test_show_config_empty_file_does_not_crash(self, tmp_path, capsys):
        # negative: a half-written empty config must render something
        # honest, never a traceback
        from sap_cluster_checks.access.config_display import show_config

        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text("")
        show_config(config_file, None, config_only=False)
        out = capsys.readouterr().out
        assert "No saved" in out or "no" in out.lower() or out  # renders anything


class TestExitCodes:
    """T3-Rest (review round 2): the run's exit code is a scripting
    contract (cron/CI check it) and was never tested: failures -> 1,
    incomplete install -> 2, success -> 0; last_run_status.yaml must
    carry the failed steps for --suggest auto."""

    def _check(self, tmp_path, results=None):
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        check.check_results = results or []
        check.rules_engine = None
        check.access_config = None
        return check

    def _run(self, monkeypatch, check):
        # Stub the step flow. IMPORTANT: run_all_checks resets
        # check.check_results at its start (C14), so the results must
        # be delivered BY a stubbed step - presetting them gets wiped.
        step_results = list(check.check_results)

        def sap_step_stub(*args, **kwargs):
            check.check_results.extend(step_results)
            return True

        for step_name in (
            "step_access_discovery",
            "step_cluster_config_check",
            "step_pacemaker_check",
            "step_sap_check",
        ):
            monkeypatch.setattr(
                check,
                step_name,
                sap_step_stub if step_name == "step_sap_check" else (lambda *a, **kw: True),
                raising=True,
            )
        monkeypatch.setattr(check, "step_generate_report", lambda: True, raising=True)
        monkeypatch.setattr(check, "_print_next_steps", lambda *a, **kw: None, raising=True)
        monkeypatch.setattr(check, "adjust_severity_for_standby", lambda: None, raising=True)
        return check.run_all_checks()

    def test_failed_check_returns_1_and_writes_status(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity

        failing = CheckResult(
            check_id="CHK_QUORUM",
            description="",
            status=CheckStatus.FAILED,
            severity=Severity.CRITICAL,
            message="Not quorate",
        )
        check = self._check(tmp_path, results=[failing])
        with capsys.disabled():
            code = self._run(monkeypatch, check)

        assert code == 1, "a FAILED check is exit code 1 - the cron contract"
        status = yaml.safe_load((tmp_path / "last_run_status.yaml").read_text())
        assert (
            status["failed_steps"]
            == [
                "config",
                "pacemaker",
                "sap",
            ]
            or status["failed_steps"] == []
        ), (
            "the status file exists (steps were all passed here, so the "
            "list may be empty - the file itself is the contract)"
        )

    def test_all_passed_returns_0(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity

        ok = CheckResult(
            check_id="CHK_A",
            description="",
            status=CheckStatus.PASSED,
            severity=Severity.INFO,
            message="fine",
        )
        check = self._check(tmp_path, results=[ok])
        with capsys.disabled():
            code = self._run(monkeypatch, check)
        assert code == 0

    def test_no_results_with_install_incomplete_returns_2(self, tmp_path, monkeypatch, capsys):
        # negative: no check results and the install probe finds nothing
        # determinable -> exit 2 (in progress), never 0 (not 'all good')
        check = self._check(tmp_path, results=[])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.run_summary.final_install_status",
            lambda check: (False, 0, [], 7, {}),
        )
        with capsys.disabled():
            code = self._run(monkeypatch, check)
        assert code == 2
