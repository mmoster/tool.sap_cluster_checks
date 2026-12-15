"""extract_cluster_config source selection (coverage round 5).

The extraction picks its source per node: the SOSreport when the node
has one, else live SSH - running cluster first, offline (pcs -f
cib.xml) when the discovery marked the cluster stopped. Each path
writes a reference config YAML; a failed write must never abort the
extraction.
"""

from types import SimpleNamespace

import pytest

from sap_cluster_checks.lib import cluster_config as cc

EXTRACTED = {
    "cluster": {"rhel_version": "9.6", "pacemaker_version": "2.1.9"},
    "sap_hana": {"sid": "S4D", "instance_number": "00", "topology": {"resource_name": "topo"}},
    "stonith": {"device": "fence_kubevirt"},
    "constraints": {"majority_makers": ["mm1"]},
}


class _Extractor:
    def __init__(self, fail_write=False):
        self.fail_write = fail_write
        self.written = []

    def get_config(self):
        return EXTRACTED

    def write_yaml(self, path):
        if self.fail_write:
            raise OSError("disk full")
        self.written.append(path)


def _check(tmp_path, nodes, clusters=None):
    logs = []
    check = SimpleNamespace(
        access_config=SimpleNamespace(nodes=nodes, clusters=clusters or {}),
        config_dir=tmp_path,
        _debug_print=logs.append,
    )
    return check, logs


@pytest.fixture(autouse=True)
def _no_archive_hardware(monkeypatch):
    monkeypatch.setattr(
        "sap_cluster_checks.lib.node_hardware.collect_from_sosreport", lambda path: None
    )


class TestSosreportSource:
    def test_sosreport_node_is_extracted_and_reference_yaml_written(self, tmp_path, monkeypatch):
        extractor = _Extractor()
        monkeypatch.setattr(cc.ConfigExtractor, "from_sosreport", lambda path: extractor)
        check, logs = _check(tmp_path, {"hana-03": {"sosreport_path": "/sos/03"}})

        result = cc.extract_cluster_config(check, "hana2")

        assert result["sid"] == "S4D"
        assert result["topology_resource"] == "topo"
        assert result["majority_makers"] == ["mm1"]
        assert len(extractor.written) == 1
        assert extractor.written[0].endswith("_hana2_config.yaml")

    def test_failed_reference_write_never_aborts(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            cc.ConfigExtractor, "from_sosreport", lambda path: _Extractor(fail_write=True)
        )
        check, logs = _check(tmp_path, {"hana-03": {"sosreport_path": "/sos/03"}})

        result = cc.extract_cluster_config(check, None)

        assert result["sid"] == "S4D", "the extracted config survives the failed write"
        assert any("Failed to write config YAML: disk full" in m for m in logs)


class TestSshSource:
    def test_running_extraction_failure_falls_back_to_offline(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cc.ConfigExtractor, "from_running_cluster", lambda node, user: None)
        monkeypatch.setattr(cc.ConfigExtractor, "from_ssh_offline", lambda node, user: _Extractor())
        check, logs = _check(tmp_path, {"hana-03": {"preferred_method": "ssh"}})

        result = cc.extract_cluster_config(check, "hana2")

        assert result["sid"] == "S4D", "the offline (pcs -f cib.xml) path delivered"
        assert any("trying offline" in m for m in logs)

    def test_stopped_cluster_goes_straight_to_offline(self, tmp_path, monkeypatch):
        calls = []

        def running(node, user):
            calls.append("running")
            return _Extractor()

        def offline(node, user):
            calls.append("offline")
            return _Extractor(fail_write=True)

        monkeypatch.setattr(cc.ConfigExtractor, "from_running_cluster", running)
        monkeypatch.setattr(cc.ConfigExtractor, "from_ssh_offline", offline)
        check, logs = _check(
            tmp_path,
            {"hana-03": {"preferred_method": "ssh", "ssh_user": "root"}},
            clusters={"hana2": {"nodes": ["hana-03"], "cluster_running": False}},
        )

        result = cc.extract_cluster_config(check, "hana2")

        assert calls == ["offline"], "a stopped cluster never tries the running path"
        assert result["stonith_device"] == "fence_kubevirt"
        assert any("offline cluster via SSH" in m for m in logs)
        assert any("Failed to write config YAML" in m for m in logs)
