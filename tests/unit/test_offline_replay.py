"""Offline replay tests: discovery and the full check flow run against
the recorded corpus from the hana2_cluster example cluster (no live
system needed). Ported from sap_hana_healthcheck as part of the
consolidation (Stage 6).
"""

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

from sap_cluster_checks import executor as executor_mod  # noqa: E402
from sap_cluster_checks.access.discover_access import AccessDiscovery  # noqa: E402
from ssh_replay import load_corpus, make_replayer  # noqa: E402

CORPUS = REPO_ROOT / "tests" / "fixtures" / "ssh_replay" / "hana2_cluster.jsonl"


def _hosts_file(tmp_path):
    """A hosts file with the corpus cluster's nodes (like `hana-03 hana-04`
    on the command line creates)."""
    f = tmp_path / "hosts.txt"
    f.write_text("hana-03\nhana-04\n")
    return str(f)


def test_discovery_fully_offline(tmp_path, monkeypatch, capsys):
    """AccessDiscovery.discover_all() runs offline from the corpus."""
    corpus = load_corpus(CORPUS)
    monkeypatch.setattr(executor_mod, "run_ssh", make_replayer(corpus))

    with capsys.disabled():
        discovery = AccessDiscovery(config_dir=str(tmp_path), hosts_file=_hosts_file(tmp_path))
        config = discovery.discover_all()

    nodes = config.nodes
    assert "hana-03" in nodes and "hana-04" in nodes
    assert all(n.get("preferred_method") for n in nodes.values())
    assert any(n.get("preferred_method") == "ssh" for n in nodes.values())


def test_full_check_offline(tmp_path, monkeypatch, capsys):
    """The complete check flow runs offline against the corpus.

    TSC's dispatch manifest drives a different check set than SHC's, so
    this proves the plumbing (every SSH call is replayed, nothing
    reaches a live cluster) rather than pinning SHC's exact counts.
    """
    corpus = load_corpus(CORPUS)
    # any_host_fallback (like the scale-out replay): cluster-scope
    # checks fail over to the next node since C8, and the corpus was
    # recorded single-node - cluster-wide commands return the same
    # output from every node, so the fallback keeps the corpus usable
    # across both execution orders
    replayer = make_replayer(corpus, any_host_fallback=True)
    monkeypatch.setattr(executor_mod, "run_ssh", replayer)

    old_argv = sys.argv
    try:
        sys.argv = [
            "sap_cluster_checks.py",
            "hana-03",
            "hana-04",
            "--config-dir",
            str(tmp_path),
            "--no-update-check",
            "--no-pdf",
        ]
        with capsys.disabled():
            with pytest.raises(SystemExit) as exc:
                from sap_cluster_checks import cli

                cli.main()
            code = exc.value.code
    finally:
        sys.argv = old_argv

    assert code is not None, "the check flow ran to an exit"
    assert len(replayer.seen) >= 10, "the check really ran offline"

    # T7 (review round 2): the run must SUCCEED against the healthy
    # hana2 corpus - exit codes 1 (failed checks) or 2 (install
    # undeterminable) here would mean a regression silently hidden
    # behind the plumbing-only assertion
    assert code == 0, (
        "the healthy hana2 scale-up corpus is all-pass: a non-zero exit "
        "is a real regression, not acceptable plumbing noise"
    )

    # and the analysis YAML from the run parses back into the data
    # model (the --report contract, pinned end-to-end)
    from sap_cluster_checks.lib.cluster_report import ClusterReportData
    from sap_cluster_checks.report_generator import find_analysis_yamls

    reports = find_analysis_yamls(tmp_path)
    assert reports, "the run wrote an analysis YAML"
    restored = ClusterReportData.from_dict(yaml.safe_load(reports[-1].read_text(encoding="utf-8")))
    assert set(restored.nodes) >= {"hana-03", "hana-04"}, (
        "the replayed run's report carries the cluster nodes"
    )


class TestStandaloneDiscoveryCli:
    """The standalone entry (python -m sap_cluster_checks.access.discover_access)
    duplicates the main CLI's discovery flags. The code-slimming round kept it
    per maintainer decision; these tests pin that it stays working."""

    def test_show_config_exits_zero(self, tmp_path, monkeypatch, capsys):
        import yaml as yaml_mod

        from sap_cluster_checks.access import discover_access

        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text(
            yaml_mod.dump({"clusters": {"clu1": {"nodes": ["hana-03"]}}, "nodes": {}})
        )
        monkeypatch.setattr(
            sys,
            "argv",
            ["discover_access", "--config-dir", str(tmp_path), "--show-config"],
        )
        with pytest.raises(SystemExit) as exc:
            discover_access.main()
        assert exc.value.code == 0
        assert "clu1" in capsys.readouterr().out

    def test_delete_config_exits_zero(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.access import discover_access

        # last_run_status.yaml is one of the files delete_config removes
        (tmp_path / "last_run_status.yaml").write_text("failed_steps: []\n")
        (tmp_path / "cluster_access_config.yaml").write_text("nodes: {}\n")
        monkeypatch.setattr(
            sys,
            "argv",
            ["discover_access", "--config-dir", str(tmp_path), "--delete-config"],
        )
        with pytest.raises(SystemExit) as exc:
            discover_access.main()
        assert exc.value.code == 0
        assert not (tmp_path / "last_run_status.yaml").exists(), (
            "the standalone -D really deletes the status files"
        )

    def test_full_discovery_offline_through_the_standalone_entry(
        self, tmp_path, monkeypatch, capsys
    ):
        """The corpus replays through the standalone main(): discovery runs,
        the config is saved, and the saved configuration is printed at the end."""
        corpus = load_corpus(CORPUS)
        monkeypatch.setattr(executor_mod, "run_ssh", make_replayer(corpus))
        monkeypatch.setattr(
            sys,
            "argv",
            ["discover_access", "--config-dir", str(tmp_path), "-H", _hosts_file(tmp_path)],
        )
        with capsys.disabled():
            from sap_cluster_checks.access import discover_access

            discover_access.main()  # returns None on success
        out_path = tmp_path / "cluster_access_config.yaml"
        assert out_path.exists(), "the standalone run saved its config"
        saved = yaml.safe_load(out_path.read_text(encoding="utf-8"))
        assert {"hana-03", "hana-04"} <= set(saved.get("nodes", {})), (
            "both corpus nodes were discovered through the standalone entry"
        )


def test_maintenance_mode_full_check_offline(tmp_path, monkeypatch, capsys):
    """The maintenance corpus (recorded live with maintenance-mode=true):

    pins the whole maintenance chain offline - the parser must read the
    crm_attribute 'name=X value=Y' shape (the check used to PASS on live
    clusters in maintenance mode), the dedicated box must print with its
    disable hint, and the run exits 1 with a recorded status file.
    """
    corpus = load_corpus(
        REPO_ROOT / "tests" / "fixtures" / "ssh_replay" / "hana2_cluster_maintenance.jsonl"
    )
    replayer = make_replayer(corpus, any_host_fallback=True)
    monkeypatch.setattr(executor_mod, "run_ssh", replayer)

    old_argv = sys.argv
    try:
        sys.argv = [
            "sap_cluster_checks.py",
            "hana-04",
            "--config-dir",
            str(tmp_path),
            "--no-update-check",
            "--no-pdf",
        ]
        with pytest.raises(SystemExit) as exc:
            from sap_cluster_checks import cli

            cli.main()
        code = exc.value.code
    finally:
        sys.argv = old_argv

    assert code == 1, "a cluster in maintenance mode is a failing condition"

    out = capsys.readouterr().out
    assert "CLUSTER IN MAINTENANCE MODE" in out, "the dedicated box must print"
    assert "Cluster-wide maintenance mode is ACTIVE" in out
    assert "pcs property set maintenance-mode=false" in out, "the box carries its disable hint"
    assert "CLUSTER IS IN MAINTENANCE MODE" not in out, (
        "the CHK_SETUP_VALIDATION variant box must not double-print"
    )

    # the report carries both maintenance detections as failures
    from sap_cluster_checks.report_generator import find_analysis_yamls

    reports = find_analysis_yamls(tmp_path)
    assert reports
    report = yaml.safe_load(reports[-1].read_text(encoding="utf-8"))
    failed = {r["check_id"]: r for r in report["results"] if r["status"] == "FAILED"}
    assert "CHK_MAINTENANCE_MODE" in failed, (
        "the maintenance check must FAIL on the crm_attribute value= shape"
    )
    assert "maintenance mode is ACTIVE" in failed["CHK_MAINTENANCE_MODE"]["message"]
    assert "CHK_SETUP_VALIDATION" in failed

    # every completed run records its status (the healthy-exit fix)
    status = yaml.safe_load((tmp_path / "last_run_status.yaml").read_text(encoding="utf-8"))
    assert "config" in status["failed_steps"], "the config step failed and must be recorded"


def test_cron_mode_drift_report_between_two_runs(tmp_path, monkeypatch, capsys):
    """--cron end to end: the healthy corpus establishes the baseline,
    the maintenance corpus run reports its failures as NEW - the drift
    report gives a scheduled run its 'what changed' memory without any
    state beyond the analysis YAMLs it already writes."""
    import time

    healthy = load_corpus(CORPUS)
    maintenance = load_corpus(
        REPO_ROOT / "tests" / "fixtures" / "ssh_replay" / "hana2_cluster_maintenance.jsonl"
    )

    # Analysis YAML filenames carry second granularity (C32: one
    # timestamp per run). Two runs writing in the same second produce
    # the same filename and the second silently overwrites the first -
    # on a fast CI runner both fit into one second. The sleep
    # guarantees the baseline survives. (Cron granularity is minutes,
    # so production runs cannot collide; a same-second manual rerun
    # simply re-establishes the baseline.)
    def run(corpus):
        monkeypatch.setattr(executor_mod, "run_ssh", make_replayer(corpus, any_host_fallback=True))
        old_argv = sys.argv
        try:
            sys.argv = [
                "sap_cluster_checks.py",
                "hana-04",
                "--config-dir",
                str(tmp_path),
                "--cron",
                "--no-pdf",
                "--no-update-check",
            ]
            with pytest.raises(SystemExit) as exc:
                from sap_cluster_checks import cli

                cli.main()
            return exc.value.code
        finally:
            sys.argv = old_argv

    code1 = run(healthy)
    out1 = capsys.readouterr().out
    assert code1 == 0, "the healthy corpus stays healthy in cron mode"
    assert "First scheduled run" in out1, "no baseline exists on the very first run"
    assert "CLUSTER IS HEALTHY" in out1

    time.sleep(1.1)

    code2 = run(maintenance)
    out2 = capsys.readouterr().out
    assert code2 == 1
    assert "CLUSTER IN MAINTENANCE MODE" in out2
    assert "Changes since last run" in out2
    assert "NEW FAILURES" in out2
    assert "CHK_MAINTENANCE_MODE" in out2
    assert "CHK_SETUP_VALIDATION" in out2
    assert "maintenance mode is ACTIVE" in out2
