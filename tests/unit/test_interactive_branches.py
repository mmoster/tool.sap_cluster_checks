"""Remaining interactive startup and usage-scan branches (coverage round 6).

Tips from the last run status (including the RHEL major from the saved
config and unreadable files), the honest debug messages of the
cluster-name reader, Ctrl-D in every prompt, and the usage-scan
listings and delete/fetch/manual-entry exits.
"""

import logging

import sap_cluster_checks.lib.interactive as ia
from sap_cluster_checks.lib.interactive import interactive_startup, run_usage_scan

from test_interactive_flows import _eof, _input, _single_cluster_config, _write_config

LOGGER = "sap_cluster_checks.lib.interactive"


class TestSuggestTips:
    def test_unreadable_status_file(self, tmp_path, capsys):
        status = tmp_path / "last_run_status.yaml"
        status.write_text("failed_steps: [config]\n")
        status.chmod(0o000)
        ia._show_suggest_tips(tmp_path / "config.yaml")
        # M4: the message carries the reason
        assert "Could not read last run status:" in capsys.readouterr().out

    def test_first_failing_step_with_rhel_major_from_saved_config(
        self, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [pacemaker, sap]\n")
        (tmp_path / "cluster_access_config.yaml").write_text("nodes:\n  n1: {rhel_major: 8}\n")
        printed = []
        monkeypatch.setattr(
            ia, "print_suggestions", lambda step, rhel: printed.append((step, rhel))
        )

        ia._show_suggest_tips(tmp_path / "config.yaml")

        out = capsys.readouterr().out
        assert "First failing step: pacemaker" in out
        assert "Other failing steps: sap" in out
        assert printed == [("pacemaker", 8)]

    def test_unreadable_saved_config_falls_back_to_rhel9(self, tmp_path, monkeypatch, caplog):
        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [config]\n")
        cfg = tmp_path / "cluster_access_config.yaml"
        cfg.write_text("nodes: {}\n")
        cfg.chmod(0o000)
        printed = []
        monkeypatch.setattr(
            ia, "print_suggestions", lambda step, rhel: printed.append((step, rhel))
        )

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            ia._show_suggest_tips(tmp_path / "config.yaml")

        assert printed == [("config", 9)]
        assert "parsing RHEL major from config failed" in caplog.text


def test_cluster_name_reader_names_its_source(tmp_path, caplog):
    sos = tmp_path / "sos"
    for rel in ("etc/corosync/corosync.conf", "sos_commands/pacemaker/pcs_status"):
        f = sos / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("cluster_name: x\n")
        f.chmod(0o000)

    # one implementation (V3): it lives in the sosreport discovery module
    with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.access.sosreport_discovery"):
        assert ia.get_cluster_name_from_sosreport(str(sos)) is None

    assert "corosync.conf cluster-name read failed" in caplog.text
    assert "pcs status cluster-name read failed" in caplog.text
    assert "minion" not in caplog.text


class TestStartupPrompts:
    def _multi(self, config):
        _write_config(
            config,
            nodes={"a1": {}, "b1": {}},
            clusters={"clu-a": {"nodes": ["a1"]}, "clu-b": {"nodes": ["b1"]}},
        )

    def test_multi_cluster_ctrl_d(self, tmp_path, monkeypatch):
        config = tmp_path / "config.yaml"
        self._multi(config)
        _eof(monkeypatch)
        assert interactive_startup(config) == (None, False)

    def test_multi_cluster_tips(self, tmp_path, monkeypatch, capsys):
        config = tmp_path / "config.yaml"
        self._multi(config)
        _input(monkeypatch, ["t"])
        assert interactive_startup(config) == (None, False)
        assert "No previous health check run found" in capsys.readouterr().out

    def test_single_cluster_quit(self, tmp_path, monkeypatch, capsys):
        config = tmp_path / "config.yaml"
        _single_cluster_config(config)
        _input(monkeypatch, ["q"])
        assert interactive_startup(config) == (None, False)
        assert "Exiting." in capsys.readouterr().out

    def test_corrupt_saved_config_starts_like_a_first_run(self, tmp_path, monkeypatch, capsys):
        config = tmp_path / "config.yaml"
        config.write_text("{unclosed: [")
        _input(monkeypatch, [""])
        assert interactive_startup(config) == (["local"], True)
        assert "NO EXISTING CONFIGURATION" in capsys.readouterr().out


def _sos_dir(base, name):
    d = base / name
    (d / "etc").mkdir(parents=True)
    (d / "etc" / "hostname").write_text(name + "\n")
    return d


class TestUsageScan:
    def test_unwritable_base_dir(self, tmp_path, capsys):
        parent = tmp_path / "ro"
        parent.mkdir()
        parent.chmod(0o500)
        try:
            assert run_usage_scan(base_dir=str(parent / "new")) is None
            assert "Error creating directory" in capsys.readouterr().out
        finally:
            parent.chmod(0o700)

    def test_long_listings_and_inventory(self, tmp_path, monkeypatch, capsys):
        resources = {
            "sosreports_compressed": [f"/x/sosreport-c{i}.tar.xz" for i in range(7)],
            "sosreports_extracted": [f"/x/sosreport-e{i}" for i in range(6)],
            "inventory_files": ["/x/inventory.ini"],
            "hosts_files": [],
            "former_results": [],
            "config_files": [],
            "pdf_reports": [],
        }
        monkeypatch.setattr(ia, "scan_for_resources", lambda d: resources)
        _input(monkeypatch, ["q"])
        run_usage_scan(base_dir=str(tmp_path))
        out = capsys.readouterr().out
        assert "... and 2 more" in out
        assert "... and 1 more" in out
        assert "Inventory files:          1" in out
        assert "/x/inventory.ini" in out

    def test_delete_confirmation_ctrl_d_keeps_files(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
        answers = iter(["d"])

        def scripted(*a, **k):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr("builtins.input", scripted)
        assert run_usage_scan(base_dir=str(tmp_path)) is None
        assert "Cancelled - keeping existing files." in capsys.readouterr().out
        assert (tmp_path / "last_run_status.yaml").exists()

    def test_delete_failure_then_inventory(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
        (tmp_path / "hosts.txt").write_text("hana-03\n")

        def failing_remove(path):
            raise PermissionError("read-only")

        monkeypatch.setattr(ia.os, "remove", failing_remove)
        _input(monkeypatch, ["d", "y"])

        result = run_usage_scan(base_dir=str(tmp_path))

        out = capsys.readouterr().out
        assert "Failed to delete" in out
        assert "Deleted 0 file(s)." in out
        assert result == {"action": "hosts_file", "hosts_file": str(tmp_path / "hosts.txt")}

    def test_delete_then_no_resources_ctrl_d_at_hostnames(self, tmp_path, monkeypatch):
        (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
        answers = iter(["d", "y"])

        def scripted(*a, **k):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr("builtins.input", scripted)
        assert run_usage_scan(base_dir=str(tmp_path)) is None

    def test_analyze_with_nothing_extractable(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "sosreport-bad-1.tar.xz").write_bytes(b"not an archive")
        monkeypatch.setattr(ia, "extract_sosreports_parallel", lambda archives: [])
        _input(monkeypatch, ["s"])
        assert run_usage_scan(base_dir=str(tmp_path)) is None
        assert "No sosreports found to analyze." in capsys.readouterr().out

    def test_fetch_and_manual_entry_ctrl_d(self, tmp_path, monkeypatch):
        for choice in ("f", "n"):
            answers = iter([choice])

            def scripted(*a, **k):
                try:
                    return next(answers)
                except StopIteration:
                    raise EOFError from None

            monkeypatch.setattr("builtins.input", scripted)
            assert run_usage_scan(base_dir=str(tmp_path)) is None, choice
