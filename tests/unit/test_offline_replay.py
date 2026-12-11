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
