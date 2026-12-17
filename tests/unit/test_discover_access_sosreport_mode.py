"""AccessDiscovery.discover_all in SOSreport mode (-s), end to end.

The replay tests drive the hosts-file path; the -s orchestration -
cluster detection and selection, alias resolution, missing-node
handling, the live-preferred access check, live hardware collection,
and the saved config - only ran on real archives. These tests build
sosreport trees on disk and stub the SSH probe, so the whole path runs
offline (STATUS.md listed it as offline-untestable; it is not).
"""

import pytest

from sap_cluster_checks.access import discover_access as da_mod
from sap_cluster_checks.access.discover_access import AccessDiscovery


def _corosync(cluster, nodes):
    body = "".join(
        f"  node {{\n    ring0_addr: 10.0.0.{i + 1}\n    name: {n}\n  }}\n"
        for i, n in enumerate(nodes)
    )
    return f"totem {{\n  cluster_name: {cluster}\n}}\nnodelist {{\n{body}}}\n"


def _sos(base, dirname, hostname, files=None):
    root = base / dirname
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "hostname").write_text(hostname + "\n")
    for rel, content in (files or {}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def _discovery(tmp_path, monkeypatch, sos_dir, reachable=(), local="workstation", **kw):
    disc = AccessDiscovery(config_dir=str(tmp_path / "cfg"), sosreport_dir=str(sos_dir), **kw)
    monkeypatch.setattr(
        disc,
        "check_ssh_access",
        lambda host, user=None: (True, "root") if host in reachable else (False, None),
    )
    monkeypatch.setattr(disc, "get_machine_id", lambda host, user=None: None)
    monkeypatch.setattr(disc, "get_local_hostname", lambda: local)
    return disc


@pytest.fixture
def two_node_cluster(tmp_path):
    """hana-03 and hana-04 archives; corosync knows hana-05 too."""
    sos_dir = tmp_path / "sos"
    conf = _corosync("hana2", ["hana-03", "hana-04", "hana-05"])
    _sos(sos_dir, "sosreport-hana-03-1", "hana-03", {"etc/corosync/corosync.conf": conf})
    _sos(sos_dir, "sosreport-hana-04-1", "hana-04", {"etc/corosync/corosync.conf": conf})
    return sos_dir


class TestSingleCluster:
    def test_archive_only_nodes_and_a_missing_node(
        self, tmp_path, monkeypatch, capsys, two_node_cluster
    ):
        disc = _discovery(tmp_path, monkeypatch, two_node_cluster)

        config = disc.discover_all()

        out = capsys.readouterr().out
        assert "Single cluster detected: hana2" in out
        assert "Missing SOSreports for: hana-05" in out
        assert set(config.nodes) == {"hana-03", "hana-04", "hana-05"}
        assert config.nodes["hana-03"]["sosreport_path"]
        assert not config.nodes["hana-05"]["sosreport_path"]
        assert "hana-05: NO ACCESS" in out
        assert config.clusters["hana2"]["discovered_from"] == "sosreport"
        assert config.discovery_complete is True
        assert (tmp_path / "cfg" / "cluster_access_config.yaml").exists()

    def test_cluster_not_running_warns_once(self, tmp_path, monkeypatch, capsys, two_node_cluster):
        for d in ("sosreport-hana-03-1", "sosreport-hana-04-1"):
            pcs = two_node_cluster / d / "sos_commands" / "pacemaker" / "pcs_status"
            pcs.parent.mkdir(parents=True)
            pcs.write_text("Error: cluster is not currently running on this node\n")

        _discovery(tmp_path, monkeypatch, two_node_cluster).discover_all()

        out = capsys.readouterr().out
        assert out.count("Cluster was NOT running") == 1, "warned once, not per node"

    def test_reachable_node_is_live_and_local_node_is_local(
        self, tmp_path, monkeypatch, capsys, two_node_cluster
    ):
        collected = []

        def fake_collect(run):
            collected.append(run("hostname"))
            return {"cpus": 4, "ip": "10.0.0.4"}

        monkeypatch.setattr("sap_cluster_checks.lib.node_hardware.collect_via_ssh", fake_collect)
        monkeypatch.setattr(
            "sap_cluster_checks.executor.run_ssh", lambda host, cmd, **kw: (True, host)
        )
        disc = _discovery(
            tmp_path, monkeypatch, two_node_cluster, reachable={"hana-04"}, local="hana-03"
        )

        config = disc.discover_all()

        out = capsys.readouterr().out
        assert "hana-03: Local (this node) -> local" in out
        assert "hana-04: SOSreport + SSH(root) -> ssh (live)" in out
        assert config.clusters["hana2"]["node_hardware"] == {
            "hana-04": {"cpus": 4, "ip": "10.0.0.4"}
        }
        assert collected == ["hana-04"], "live hardware is collected for ssh nodes only"

    def test_offline_forced_keeps_the_archive_and_skips_live_hardware(
        self, tmp_path, monkeypatch, capsys, two_node_cluster
    ):
        def must_not_run(run):
            raise AssertionError("--offline must not collect live hardware")

        monkeypatch.setattr("sap_cluster_checks.lib.node_hardware.collect_via_ssh", must_not_run)
        disc = _discovery(
            tmp_path, monkeypatch, two_node_cluster, reachable={"hana-04"}, force_offline=True
        )

        disc.discover_all()

        assert "SOSreport + SSH(root) -> sosreport (offline forced)" in capsys.readouterr().out

    def test_access_probe_error_is_reported_per_node(
        self, tmp_path, monkeypatch, capsys, two_node_cluster
    ):
        disc = _discovery(tmp_path, monkeypatch, two_node_cluster)
        real = disc.check_node_access

        def flaky(hostname, ansible_info=None, sosreport_path=None):
            if hostname == "hana-04":
                raise RuntimeError("probe exploded")
            return real(hostname, ansible_info, sosreport_path)

        monkeypatch.setattr(disc, "check_node_access", flaky)

        config = disc.discover_all()

        assert "hana-04: Error - probe exploded" in capsys.readouterr().out
        assert "hana-04" not in config.nodes


class TestHostnameAliases:
    def test_corosync_name_replaces_the_etc_hostname_entry(self, tmp_path, monkeypatch, capsys):
        """corosync knows 'app-db1', the archive says 'aws-i-111' - the
        same host by /etc/hosts and its IP; register under the corosync
        name and drop the duplicate."""
        sos_dir = tmp_path / "sos"
        conf = _corosync("clu", ["app-db1", "app-db2"])
        _sos(
            sos_dir,
            "sosreport-aws-i-111-1",
            "aws-i-111",
            {
                "etc/corosync/corosync.conf": conf,
                "sos_commands/networking/ip_-o_addr": "2: eth0 inet 10.1.1.1/24\n",
                "etc/hosts": "10.1.1.1 app-db1.example.com app-db1\n",
            },
        )
        _sos(sos_dir, "sosreport-app-db2-1", "app-db2", {"etc/corosync/corosync.conf": conf})

        config = _discovery(tmp_path, monkeypatch, sos_dir).discover_all()

        out = capsys.readouterr().out
        assert "Hostname alias resolved: app-db1 = aws-i-111 (same host)" in out
        assert set(config.nodes) == {"app-db1", "app-db2"}
        assert sorted(config.clusters["clu"]["nodes"]) == ["app-db1", "app-db2"]
        assert "Missing SOSreports" not in out


class TestMultipleClusters:
    @pytest.fixture
    def two_clusters(self, tmp_path):
        sos_dir = tmp_path / "sos"
        _sos(
            sos_dir,
            "sosreport-a1-1",
            "a1",
            {"etc/corosync/corosync.conf": _corosync("clu-a", ["a1"])},
        )
        _sos(
            sos_dir,
            "sosreport-b1-1",
            "b1",
            {"etc/corosync/corosync.conf": _corosync("clu-b", ["b1"])},
        )
        return sos_dir

    def test_cancelled_selection_exits_cleanly(self, tmp_path, monkeypatch, two_clusters):
        disc = _discovery(tmp_path, monkeypatch, two_clusters)
        monkeypatch.setattr(disc, "prompt_cluster_selection", lambda c, default_cluster=None: None)
        with pytest.raises(SystemExit) as exc:
            disc.discover_all()
        assert exc.value.code == 0

    def test_selected_cluster_only(self, tmp_path, monkeypatch, two_clusters):
        disc = _discovery(tmp_path, monkeypatch, two_clusters)
        monkeypatch.setattr(
            disc, "prompt_cluster_selection", lambda c, default_cluster=None: "clu-b"
        )
        config = disc.discover_all()
        assert set(config.nodes) == {"b1"}
        assert config.clusters["clu-b"]["nodes"] == ["b1"]

    def test_analyze_all_registers_every_cluster(self, tmp_path, monkeypatch, two_clusters):
        """C23: 'all clusters together' must not discard per-cluster data."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters)
        monkeypatch.setattr(
            disc, "prompt_cluster_selection", lambda c, default_cluster=None: "__all__"
        )
        config = disc.discover_all()
        assert set(config.nodes) == {"a1", "b1"}
        assert {"clu-a", "clu-b"} <= set(config.clusters)

    def test_analyze_all_merges_each_clusters_own_config(self, tmp_path, monkeypatch, two_clusters):
        """F11 (external audit 2026-12-16): 'Analyze all clusters' used to
        merge the globally-first sosreport into the FIRST cluster key -
        after alias resolution that key can name a different cluster, so
        one cluster could receive another's SID/VIP/stonith while clusters
        2..N got no CIB config at all."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters)
        monkeypatch.setattr(
            disc, "prompt_cluster_selection", lambda c, default_cluster=None: "__all__"
        )

        def fake_extract(sos_path):
            # Distinguishable per-cluster config: the archive directory
            # name carries the node
            return {"sid": "SIDA" if "sosreport-a1" in sos_path else "SIDB"}

        monkeypatch.setattr(disc, "extract_cluster_config_from_cib", fake_extract)

        config = disc.discover_all()

        assert config.clusters["clu-a"]["sid"] == "SIDA", (
            "clu-a must receive its OWN sosreport's config"
        )
        assert config.clusters["clu-b"]["sid"] == "SIDB", (
            "every cluster gets its own merge - clusters 2..N used to get no CIB config at all"
        )

    def test_analyze_all_alias_resolution_keeps_nodes_per_cluster(self, tmp_path, monkeypatch):
        """F-2 (re-review 2026-12-17): 'Analyze all clusters' + alias
        resolution used to write the MERGED sosreport list into the
        FIRST cluster's entry, so the first cluster absorbed every node
        of every cluster (and, via the per-cluster hardware
        intersection, every node's hardware) - the 6f713e1/F11
        regression path. Each cluster keeps only its own members,
        renamed to the corosync names."""
        sos_dir = tmp_path / "sos"
        conf_a = _corosync("clu-a", ["app-db1"])
        _sos(
            sos_dir,
            "sosreport-aws-i-111-1",
            "aws-i-111",
            {
                "etc/corosync/corosync.conf": conf_a,
                "sos_commands/networking/ip_-o_addr": "2: eth0 inet 10.1.1.1/24\n",
                "etc/hosts": "10.1.1.1 app-db1.example.com app-db1\n",
            },
        )
        _sos(
            sos_dir,
            "sosreport-b1-1",
            "b1",
            {"etc/corosync/corosync.conf": _corosync("clu-b", ["b1"])},
        )

        disc = _discovery(tmp_path, monkeypatch, sos_dir)
        monkeypatch.setattr(
            disc, "prompt_cluster_selection", lambda c, default_cluster=None: "__all__"
        )
        config = disc.discover_all()

        assert config.clusters["clu-a"]["nodes"] == ["app-db1"], (
            "clu-a keeps its own member under the corosync name"
        )
        assert config.clusters["clu-b"]["nodes"] == ["b1"], (
            "clu-b must not absorb clu-a's nodes - the first cluster "
            "used to receive every node of every cluster"
        )
        assert set(config.nodes) == {"app-db1", "b1"}

    def test_hosts_file_preselects_the_matching_cluster(self, tmp_path, monkeypatch, two_clusters):
        hosts = tmp_path / "hosts.txt"
        hosts.write_text("# cli hosts\nb1\n")
        seen = {}

        def prompt(clusters, default_cluster=None):
            seen["default"] = default_cluster
            return default_cluster

        disc = _discovery(tmp_path, monkeypatch, two_clusters, hosts_file=str(hosts))
        monkeypatch.setattr(disc, "prompt_cluster_selection", prompt)
        disc.discover_all()
        assert seen["default"] == "clu-b"


def _plain(tmp_path, monkeypatch, reachable=(), **kw):
    """Discovery without a sosreport dir; SSH stubbed like above."""
    disc = AccessDiscovery(config_dir=str(tmp_path / "cfg"), **kw)
    monkeypatch.setattr(
        disc,
        "check_ssh_access",
        lambda host, user=None: (True, "root") if host in reachable else (False, None),
    )
    monkeypatch.setattr(disc, "get_machine_id", lambda host, user=None: None)
    monkeypatch.setattr(disc, "get_local_hostname", lambda: "workstation")
    return disc


class TestLocalMode:
    def test_local_node_runs_locally_and_peers_over_ssh(self, tmp_path, monkeypatch, capsys):
        disc = _plain(tmp_path, monkeypatch, reachable={"peer"}, local_mode=True)
        monkeypatch.setattr(disc, "get_local_hostname", lambda: "me")
        monkeypatch.setattr(disc, "discover_cluster_nodes_local", lambda: ("clu", ["me", "peer"]))

        config = disc.discover_all()

        out = capsys.readouterr().out
        assert "me: LOCAL (this node)" in out
        assert "peer: SSH(root)" in out
        assert config.nodes["me"]["preferred_method"] == "local"
        assert config.discovery_complete is True

    def test_no_cluster_nodes_is_an_error(self, tmp_path, monkeypatch, capsys):
        disc = _plain(tmp_path, monkeypatch, local_mode=True)
        monkeypatch.setattr(disc, "discover_cluster_nodes_local", lambda: (None, []))
        config = disc.discover_all()
        assert "Could not discover any cluster nodes" in capsys.readouterr().out
        assert config.nodes == {}


class TestHostsPath:
    def test_nothing_to_discover_explains_the_inputs(self, tmp_path, monkeypatch, capsys):
        _plain(tmp_path, monkeypatch, skip_ansible=True).discover_all()
        assert "No hosts discovered" in capsys.readouterr().out

    def test_saved_cluster_and_unknown_cluster(self, tmp_path, monkeypatch, capsys):
        disc = _plain(tmp_path, monkeypatch, skip_ansible=True, cluster_name="clu")
        disc.config.clusters["clu"] = {"nodes": ["n1"], "discovered_from": "ssh:n1"}
        config = disc.discover_all()
        out = capsys.readouterr().out
        assert "Using saved cluster: clu" in out
        assert "n1" in config.nodes

        disc = _plain(tmp_path, monkeypatch, skip_ansible=True, cluster_name="ghost")
        disc.discover_all()
        assert "Cluster 'ghost' not found in config" in capsys.readouterr().out

    def test_unreachable_seed_then_incomplete_cluster_discovery(self, tmp_path, monkeypatch):
        hosts = tmp_path / "hosts.txt"
        hosts.write_text("h1\nh2\n")
        disc = _plain(tmp_path, monkeypatch, reachable={"h2"}, hosts_file=str(hosts))
        monkeypatch.setattr(disc, "discover_cluster_nodes", lambda seed, user: ("clu", ["h2"]))

        config = disc.discover_all()

        assert set(config.nodes) == {"h1", "h2"}, "an incomplete discovery keeps the given hosts"

    def test_ansible_group_filter(self, tmp_path, monkeypatch):
        disc = _plain(tmp_path, monkeypatch, ansible_group="hana")
        monkeypatch.setattr(disc, "discover_ansible_inventory", lambda: None)
        monkeypatch.setattr(
            disc,
            "get_ansible_hosts",
            lambda: {"db1": {"groups": ["hana"]}, "web1": {"groups": ["web"]}},
        )
        monkeypatch.setattr(disc, "check_ansible_access", lambda host: True)
        monkeypatch.setattr(disc, "get_machine_id_ansible", lambda host: "0123456789abcdef")

        config = disc.discover_all()

        assert set(config.nodes) == {"db1"}
        assert config.nodes["db1"]["ansible_reachable"] is True

    def test_sosreports_below_the_config_dir_fill_in(self, tmp_path, monkeypatch, capsys):
        """Archives found recursively under the config dir attach to
        nodes without one, and their corosync nodelist adds peers."""
        hosts = tmp_path / "hosts.txt"
        hosts.write_text("hana-03\n")
        cfg = tmp_path / "cfg"
        conf = _corosync("hana2", ["hana-03", "hana-04"])
        _sos(cfg / "sos", "sosreport-hana-03-1", "hana-03", {"etc/corosync/corosync.conf": conf})
        _sos(cfg / "sos", "sosreport-hana-04-1", "hana-04")
        disc = _plain(tmp_path, monkeypatch, hosts_file=str(hosts))

        config = disc.discover_all()

        out = capsys.readouterr().out
        assert "Found 1 matching sosreports in subdirectories" in out
        assert config.nodes["hana-03"]["preferred_method"] == "sosreport"
        assert "Discovered hana-04 from SOSreport cluster info" in out
        assert config.nodes["hana-04"]["preferred_method"] == "sosreport"

    def test_multiple_known_clusters_prompt_and_filter(self, tmp_path, monkeypatch):
        hosts = tmp_path / "hosts.txt"
        hosts.write_text("a1\nb1\n")
        disc = _plain(tmp_path, monkeypatch, hosts_file=str(hosts))
        disc.config.clusters = {
            "clu-a": {"nodes": ["a1"]},
            "clu-b": {"nodes": ["b1"]},
            "(unknown)": {"nodes": ["x"]},
        }
        monkeypatch.setattr(
            disc, "prompt_cluster_selection", lambda c, default_cluster=None: "clu-b"
        )

        config = disc.discover_all()

        assert set(config.nodes) == {"b1"}
        assert set(config.clusters) == {"clu-b"}

    def test_multiple_known_clusters_cancel_exits(self, tmp_path, monkeypatch):
        hosts = tmp_path / "hosts.txt"
        hosts.write_text("a1\nb1\n")
        disc = _plain(tmp_path, monkeypatch, hosts_file=str(hosts))
        disc.config.clusters = {"clu-a": {"nodes": ["a1"]}, "clu-b": {"nodes": ["b1"]}}
        monkeypatch.setattr(disc, "prompt_cluster_selection", lambda c, default_cluster=None: None)
        with pytest.raises(SystemExit):
            disc.discover_all()


def test_module_exposes_the_discovery_class():
    # guards the import used by every test above
    assert da_mod.AccessDiscovery is AccessDiscovery


class TestF11SingleClusterMergeUnchanged:
    """F11 guard must not eat the single-cluster path's (correct)
    first-sosreport merge."""

    def test_single_cluster_merge_still_runs(self, tmp_path, monkeypatch, two_node_cluster):
        disc = _discovery(tmp_path, monkeypatch, two_node_cluster)

        def fake_extract(sos_path):
            return {"sid": "S4D"}

        monkeypatch.setattr(disc, "extract_cluster_config_from_cib", fake_extract)

        config = disc.discover_all()
        assert config.clusters["hana2"]["sid"] == "S4D"
