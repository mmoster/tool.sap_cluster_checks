"""Offline replay tests for the Scale-Out cluster shape.

Corpus recorded live from the ndc cluster (2026-12-09, RHEL 9.4,
restructured: 5 nodes, SAPHana pattern constraints avoiding
ndc1hana03/ndc2hana03, SAPHanaTopology/Controller clones stopped,
HANA offline mid-restructure). This is the shape the hana2 corpus
(scale-up, everything healthy) cannot cover.

Pins at the replay level:
- discovery finds all 5 nodes offline
- the full check flow runs without a single live SSH call
- majority_makers is a clean single-node list (regression for the
  find_all comma-join defect: 'ndc1hana03, ndc2hana03')
- cluster_type is detected as Scale-Out (regression for the
  pcs-0.11/crm_mon-without--r defect that reported 'Unknown')
"""

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

from sap_cluster_checks import executor as executor_mod  # noqa: E402
from sap_cluster_checks.access.discover_access import AccessDiscovery  # noqa: E402
from ssh_replay import load_corpus, make_replayer  # noqa: E402

CORPUS = REPO_ROOT / "tests" / "fixtures" / "ssh_replay" / "ndc_scaleout_cluster.jsonl"

EXPECTED_NODES = {"ndc1hana01", "ndc1hana02", "ndc1hana03", "ndc2hana01", "ndc2hana02"}


def _hosts_file(tmp_path):
    f = tmp_path / "hosts.txt"
    f.write_text("\n".join(sorted(EXPECTED_NODES)) + "\n")
    return str(f)


def test_scaleout_discovery_fully_offline(tmp_path, monkeypatch, capsys):
    corpus = load_corpus(CORPUS)
    monkeypatch.setattr(executor_mod, "run_ssh", make_replayer(corpus))

    with capsys.disabled():
        discovery = AccessDiscovery(config_dir=str(tmp_path), hosts_file=_hosts_file(tmp_path))
        config = discovery.discover_all()

    assert EXPECTED_NODES.issubset(set(config.nodes.keys()))


def test_scaleout_full_check_offline(tmp_path, monkeypatch, capsys):
    """The complete check flow runs offline and reports the scale-out shape."""
    corpus = load_corpus(CORPUS)
    # any_host_fallback: cluster-scope checks (pcs, crm_node queries)
    # execute on a node chosen by nondeterministic multithreaded
    # discovery order - the recording run and this replay can pick
    # different nodes for them.
    replayer = make_replayer(corpus, any_host_fallback=True)
    monkeypatch.setattr(executor_mod, "run_ssh", replayer)

    old_argv = sys.argv
    code = None
    try:
        sys.argv = [
            "sap_cluster_checks.py",
            "ndc1hana01",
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

    # The newest analysis YAML in the config dir carries the scale-out
    # shape - find it via the SHARED reader (T6, review round 2: the
    # old glob '2026*.yaml' was a time bomb - empty from 2027 on)
    from sap_cluster_checks.report_generator import find_analysis_yamls

    reports = find_analysis_yamls(tmp_path)
    assert reports, "an analysis YAML was written"
    report = yaml.safe_load(reports[-1].read_text())

    mm = report.get("majority_makers")
    assert mm == ["ndc1hana03"], (
        f"majority_makers must be the clean single-node list, was {mm!r} "
        "(comma-joined values are the find_all regression)"
    )
    assert report.get("cluster_type") == "Scale-Out", (
        "cluster_type must survive stopped SAPHana clones "
        "(pcs 0.11 / crm_mon-without--r regression)"
    )
