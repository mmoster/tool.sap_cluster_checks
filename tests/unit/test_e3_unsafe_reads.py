"""E3 (Review Round 2): unguarded YAML reads and file opens.

An empty or corrupt analysis/status/config file must produce a clean
error message (or a safe fallback), never a TypeError/AttributeError
traceback. Users meet these files half-written by crashes or manually
emptied - the tool must DETECT the problem (negative-path rule).
"""

import pytest


class TestReportYamlReading:
    def test_empty_analysis_yaml_is_a_clean_error(self, tmp_path):
        # negative: safe_load(None result) crashed load_unified_yaml_report
        # with 'argument of type NoneType' and generate_report_from_yaml
        # silently rendered a blank PDF
        from sap_cluster_checks.report_generator import (
            generate_report_from_yaml,
            load_unified_yaml_report,
        )

        empty = tmp_path / "empty_report.yaml"
        empty.write_text("")

        with pytest.raises(ValueError) as exc_info:
            load_unified_yaml_report(str(empty))
        assert "empty" in str(exc_info.value).lower()

        with pytest.raises(ValueError) as exc_info2:
            generate_report_from_yaml(str(empty))
        assert "empty" in str(exc_info2.value).lower(), (
            "rendering a blank PDF from an empty file silently lies - "
            "the caller (CLI --report) prints this error instead"
        )

    def test_corrupt_analysis_yaml_is_a_clean_error(self, tmp_path):
        import yaml

        from sap_cluster_checks.report_generator import generate_report_from_yaml

        corrupt = tmp_path / "corrupt.yaml"
        corrupt.write_text("{results: [unclosed")

        with pytest.raises((ValueError, yaml.YAMLError)):
            generate_report_from_yaml(str(corrupt))

    def test_missing_analysis_yaml_is_a_clean_error(self, tmp_path):
        from sap_cluster_checks.report_generator import generate_report_from_yaml

        with pytest.raises(FileNotFoundError):
            generate_report_from_yaml(str(tmp_path / "nope.yaml"))

    def test_valid_analysis_yaml_loads(self, tmp_path):
        from sap_cluster_checks.report_generator import load_unified_yaml_report

        ok = tmp_path / "ok.yaml"
        ok.write_text("version: 1.0.0\nresults: []\nsummary: {}\ncluster_name: clu1\n")
        results, summary, cluster_info, install_status = load_unified_yaml_report(str(ok))
        assert results == []
        assert cluster_info.get("cluster_name") == "clu1", (
            "cluster_info is everything except results/summary/install_status/version"
        )


class TestSuggestAutoStatusReading:
    def _run_suggest_auto(self, tmp_path, monkeypatch, capsys):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(
            sys, "argv", ["prog", "--suggest", "auto", "--config-dir", str(tmp_path)]
        )
        code = None
        try:
            cli.main()
        except SystemExit as e:
            code = e.code
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    def test_empty_status_file_gives_clean_error(self, tmp_path, monkeypatch, capsys):
        # negative: safe_load produced None and status.get crashed with
        # AttributeError deep in the suggestion flow
        status = tmp_path / "last_run_status.yaml"
        status.write_text("")
        code, out = self._run_suggest_auto(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert "AttributeError" not in out
        assert "unreadable" in out.lower() or "empty" in out.lower(), (
            "the user gets a message, not a traceback"
        )

    def test_valid_status_file_flow_continues(self, tmp_path, monkeypatch, capsys):
        status = tmp_path / "last_run_status.yaml"
        status.write_text("failed_steps: [config]\nexit_code: 1\n")
        code, out = self._run_suggest_auto(tmp_path, monkeypatch, capsys)
        # valid file: the flow proceeds (exit code from the suggestion
        # print, and no unreadable-file message)
        assert "unreadable" not in out.lower()


class TestDiscoveryConfigReuseReading:
    def _load(self, tmp_path, capsys):
        """S-2 (re-review 2026-12-17): the env var used to be set AFTER
        AccessDiscovery.__init__ - but __init__ loads the saved config,
        so the reuse path these tests claim to cover never ran (vacuous
        pass). The env var is set BEFORE construction now, and the
        warning line proves the unreadable-file branch executed."""
        import os

        from sap_cluster_checks.access.discover_access import AccessDiscovery

        old = os.environ.get("SAP_HA_CHECK_REUSE_CONFIG")
        os.environ["SAP_HA_CHECK_REUSE_CONFIG"] = "1"
        try:
            disc = AccessDiscovery(config_dir=str(tmp_path))
            out = capsys.readouterr().out
            assert "Saved config is unreadable" in out, "the reuse branch really ran"
            with capsys.disabled():
                config = disc.discover_all()
        finally:
            if old is None:
                os.environ.pop("SAP_HA_CHECK_REUSE_CONFIG", None)
            else:
                os.environ["SAP_HA_CHECK_REUSE_CONFIG"] = old
        return config

    def test_corrupt_saved_config_falls_back_to_fresh(self, tmp_path, capsys):
        # negative: one corrupt saved config crashed every start with
        # REUSE_CONFIG set - a YAMLError or AccessConfig(**data)
        # TypeError from schema drift. Fall back to fresh discovery.
        bad = tmp_path / "cluster_access_config.yaml"
        bad.write_text("{unclosed: [")
        try:
            config = self._load(tmp_path, capsys)
            assert config is not None, "corrupt saved config must not brick the tool"
        except Exception as e:
            pytest.fail(f"corrupt saved config crashed discovery: {type(e).__name__}: {e}")

    def test_empty_saved_config_falls_back_to_fresh(self, tmp_path, capsys):
        bad = tmp_path / "cluster_access_config.yaml"
        bad.write_text("")
        try:
            config = self._load(tmp_path, capsys)
            assert config is not None
        except Exception as e:
            pytest.fail(f"empty saved config crashed discovery: {type(e).__name__}: {e}")


class TestR11MalformedStatusShape:
    def test_list_shaped_status_degrades_cleanly(self, tmp_path, capsys, monkeypatch):
        """R-11: a top-level LIST in last_run_status.yaml crashed with
        AttributeError on [t] - it degrades to the honest message."""
        status = tmp_path / "last_run_status.yaml"
        status.write_text("- just\n- a list\n")
        cfg = tmp_path / "cluster_access_config.yaml"
        cfg.write_text("clusters: {}\n")

        from sap_cluster_checks.lib.interactive import _show_suggest_tips

        _show_suggest_tips(cfg)
        out = capsys.readouterr().out
        assert "malformed" in out.lower()
