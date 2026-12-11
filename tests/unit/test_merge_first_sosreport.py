"""First-sosreport cluster-config merge (C23, Review Round 2).

Choosing '[a] Analyze all clusters together' stored no cluster info,
so the later 'if cluster_name in self.config.clusters' guard silently
discarded the extracted CIB configuration (SID, VIP, stonith) - and so
did the single-cluster '(unknown)' case. The merge must create the
entry when missing instead of dropping the data.
"""


def _host(sos_mock_host):
    """Shared mock host (conftest) with the CIB-extract fake."""
    host = sos_mock_host()
    host.extract_cluster_config_from_cib = lambda sosreport_path=None: {
        "sid": "S4D",
        "instance_number": "00",
        "virtual_ip": "192.168.100.124",
        "stonith_device": "fence_xvm",
    }
    return host


def test_merge_creates_missing_cluster_entry(tmp_path, capsys, sos_mock_host):
    """'Analyze all clusters' selected: cluster_name is registered in
    config.clusters only implicitly - the extracted config must still
    land."""
    host = _host(sos_mock_host)
    with capsys.disabled():
        host.merge_first_sosreport_cluster_config("hana_scaleout_cluster", "/tmp/serde/x")
    entry = host.config.clusters["hana_scaleout_cluster"]
    assert entry["sid"] == "S4D"
    assert entry["virtual_ip"] == "192.168.100.124"


def test_merge_updates_existing_entry_without_clobbering(tmp_path, capsys, sos_mock_host):
    host = _host(sos_mock_host)
    with capsys.disabled():
        host.config.clusters["clu1"] = {
            "nodes": ["n1", "n2"],
            "discovered_from": "sosreport",
        }
        host.merge_first_sosreport_cluster_config("clu1", "/tmp/serde/x")
    entry = host.config.clusters["clu1"]
    assert entry["nodes"] == ["n1", "n2"], "existing keys survive the merge"
    assert entry["sid"] == "S4D"


def test_no_extraction_yields_no_entry(tmp_path, capsys, sos_mock_host):
    # negative: when the CIB has nothing to say, do not invent an entry
    host = _host(sos_mock_host)
    host.extract_cluster_config_from_cib = lambda sosreport_path=None: {}

    with capsys.disabled():
        host.merge_first_sosreport_cluster_config("clu1", "/tmp/serde/x")

    assert "clu1" not in host.config.clusters, (
        "an empty extraction must not create a phantom cluster entry"
    )
