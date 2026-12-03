"""Prefer-live-access tests (Stage 3 of the consolidation).

SSH is the preferred data source even when analysis starts from
SOSreports; archives are the fallback for unreachable nodes.
--offline forces archive-only analysis for historical SOSreports.
"""

from tool.sap_cluster_checks.access.discover_access import AccessDiscovery


def _discovery(tmp_path, **kwargs):
    return AccessDiscovery(config_dir=str(tmp_path), **kwargs)


# --- check_node_access preference ---


def test_check_node_access_prefers_ssh_over_sosreport(tmp_path, monkeypatch):
    """A node with an archive AND reachable SSH collects live."""
    disc = _discovery(tmp_path, sosreport_dir=str(tmp_path))
    monkeypatch.setattr(disc, "check_ssh_access", lambda host, user: (True, "root"))
    monkeypatch.setattr(disc, "get_machine_id", lambda host, user: "machine-id-x")

    node = disc.check_node_access("hana-03", None, str(tmp_path / "sos-hana-03"))

    assert node.ssh_reachable is True
    assert node.sosreport_path == str(tmp_path / "sos-hana-03")
    assert node.preferred_method == "ssh"


def test_check_node_access_falls_back_to_sosreport_when_ssh_unreachable(tmp_path, monkeypatch):
    """Unreachable node with an archive keeps offline analysis."""
    disc = _discovery(tmp_path, sosreport_dir=str(tmp_path))
    monkeypatch.setattr(disc, "check_ssh_access", lambda host, user: (False, None))

    node = disc.check_node_access("hana-03", None, str(tmp_path / "sos-hana-03"))

    assert node.preferred_method == "sosreport"


def test_check_node_access_force_offline_pins_sosreport(tmp_path, monkeypatch):
    """--offline forces archive-only analysis even when SSH is reachable."""
    disc = _discovery(tmp_path, sosreport_dir=str(tmp_path), force_offline=True)
    monkeypatch.setattr(disc, "check_ssh_access", lambda host, user: (True, "root"))
    monkeypatch.setattr(disc, "get_machine_id", lambda host, user: "machine-id-x")

    node = disc.check_node_access("hana-03", None, str(tmp_path / "sos-hana-03"))

    assert node.ssh_reachable is True  # SSH still probed and reported...
    assert node.preferred_method == "sosreport"  # ...but not used


# --- ClusterHealthCheck wiring ---


def test_cluster_health_check_stores_force_offline(tmp_path):
    from tool.sap_cluster_checks.cli import ClusterHealthCheck

    assert ClusterHealthCheck(config_dir=str(tmp_path)).force_offline is False
    assert (
        ClusterHealthCheck(config_dir=str(tmp_path), force_offline=True).force_offline
        is True
    )


def test_step_access_discovery_passes_force_offline(tmp_path, monkeypatch, capsys):
    import tool.sap_cluster_checks.lib.steps as steps_mod

    recorded = {}

    class FakeDiscovery:
        MAX_WORKERS = 1
        CONFIG_FILE = "cluster_access_config.yaml"

        def __init__(self, **kwargs):
            recorded.update(kwargs)

        def discover_all(self):
            return type(
                "AC",
                (),
                {
                    "nodes": {"h1": {"preferred_method": "ssh", "hostname": "h1"}},
                    "clusters": {},
                },
            )()

    monkeypatch.setattr(steps_mod, "AccessDiscovery", FakeDiscovery)
    from tool.sap_cluster_checks.cli import ClusterHealthCheck
    hc = ClusterHealthCheck(config_dir=str(tmp_path), force_offline=True)
    with capsys.disabled():
        assert hc.step_access_discovery() is True
    assert recorded["force_offline"] is True
