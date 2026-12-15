"""ClusterReportData model contract (coverage round 6).

The analysis YAML round-trips through this dataclass; every mutable
field must default to an empty container (None would crash every
consumer that iterates), and from_dict must ignore unknown keys so
older/newer report files still load.
"""

from sap_cluster_checks.lib.cluster_report import ClusterReportData


def test_mutable_fields_default_to_empty_containers():
    data = ClusterReportData()
    for name in ("nodes", "majority_makers", "sites", "results"):
        assert getattr(data, name) == [], name
    for name in (
        "node_hardware",
        "stonith_params",
        "resource_config",
        "hana_db_status",
        "install_status",
        "summary",
    ):
        assert getattr(data, name) == {}, name
    assert data.timestamp, "a timestamp is set when none is given"


def test_round_trip_ignores_unknown_keys():
    original = ClusterReportData(cluster_name="hana2", nodes=["hana-03"], summary={"total": 1})
    loaded = ClusterReportData.from_dict({**original.to_dict(), "field_from_the_future": 1})
    assert loaded.cluster_name == "hana2"
    assert loaded.nodes == ["hana-03"]
    assert loaded.summary == {"total": 1}
