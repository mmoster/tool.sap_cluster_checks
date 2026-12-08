"""Per-node hardware union: live (SSH, includes IP) over archive
(sosreport, no IP). A prefer-live -s run collects live hardware for
ssh-reachable nodes during discovery; the config extraction collects
archive hardware for every node with a sosreport. The report must carry
the UNION - live wins per node, the archive fills unreachable nodes
(user finding: live report showed no IP addresses, 2026-12-03).
"""

from types import SimpleNamespace

from tool.sap_cluster_checks.cli import ClusterHealthCheck


def _check_with(access_config, tmp_path):
    return ClusterHealthCheck(
        config_dir=str(tmp_path),
        access_config=access_config,
    )


def test_extract_config_unions_live_and_archive_hardware(tmp_path, monkeypatch):
    """Cluster entry carries live hardware (hana-04, with IP); the
    sosreport path yields archive hardware for both nodes. The extraction
    result must union them: hana-04 live (IP wins), hana-03 archive."""
    import tool.sap_cluster_checks.cli as cli

    live_hw = {"hana-04": {"cpus": 4, "ram_gib": 125.3, "ip": "10.0.0.2"}}
    archive_hw = {
        "hana-03": {"cpus": 4, "ram_gib": 125.3},
        "hana-04": {"cpus": 4, "ram_gib": 125.3},
    }

    access = SimpleNamespace(
        nodes={
            "hana-03": {"preferred_method": "sosreport", "sosreport_path": "/sos/03"},
            "hana-04": {
                "preferred_method": "ssh",
                "ssh_user": "root",
                "sosreport_path": "/sos/04",
            },
        },
        clusters={"hana2": {"node_hardware": live_hw}},
    )
    hc = ClusterHealthCheck.__new__(ClusterHealthCheck)
    hc.access_config = access
    hc.config_dir = tmp_path
    hc.debug = False
    hc._debug_print = lambda msg: None

    # stub the config extraction to return nothing (hardware union is
    # independent of the pcs extraction)
    monkeypatch.setattr(cli.ConfigExtractor, "from_sosreport", lambda *a, **k: None)

    # stub the archive hardware collection with the archive data
    monkeypatch.setattr(
        "tool.sap_cluster_checks.lib.node_hardware.collect_from_sosreport",
        lambda sos_path: archive_hw.get("hana-03" if "03" in sos_path else "hana-04"),
    )

    result = hc._extract_cluster_config("hana2")

    hw = result.get("node_hardware")
    assert hw["hana-04"]["ip"] == "10.0.0.2", "live hardware (with IP) wins per node"
    assert "ip" not in hw["hana-03"], "archive node keeps archive hardware"
    assert hw["hana-03"]["cpus"] == 4
