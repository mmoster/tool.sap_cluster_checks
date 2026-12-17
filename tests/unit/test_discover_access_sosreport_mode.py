"""AccessDiscovery.discover_all in SOSreport mode (-s), end to end.

The replay tests drive the hosts-file path; the -s orchestration -
cluster detection and selection, alias resolution, missing-node
handling, the live-preferred access check, live hardware collection,
and the saved config - only ran on real archives. These tests build
sosreport trees on disk and stub the SSH probe, so the whole path runs
offline (an earlier state doc listed it as offline-untestable; it is not).
"""

from pathlib import Path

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
        # single cluster by design: exactly one entry, keyed by the
        # cluster_id, carrying the display name (multi-cluster work
        # instruction 2026-12-17)
        assert len(config.clusters) == 1
        entry = next(iter(config.clusters.values()))
        assert entry["cluster_name"] == "hana2"
        assert entry["cluster_id"] in config.clusters
        assert entry["discovered_from"] == "sosreport"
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
        entry = next(iter(config.clusters.values()))
        assert entry["node_hardware"] == {"hana-04": {"cpus": 4, "ip": "10.0.0.4"}}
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
        entry = next(iter(config.clusters.values()))
        assert sorted(entry["nodes"]) == ["app-db1", "app-db2"]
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
        """The selection prompt returns the cluster_id key; only that
        cluster's nodes remain (single-cluster by design)."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters)

        def select(clusters, default_cluster=None):
            assert all(info.get("cluster_id") for info in clusters.values()), (
                "the selection list carries cluster_id/cluster_name per entry"
            )
            return next(k for k, i in clusters.items() if i["cluster_name"] == "clu-b")

        monkeypatch.setattr(disc, "prompt_cluster_selection", select)
        config = disc.discover_all()
        assert set(config.nodes) == {"b1"}
        entry = next(iter(config.clusters.values()))
        assert entry["cluster_name"] == "clu-b"
        assert entry["nodes"] == ["b1"]

    def test_noninteractive_multi_cluster_aborts_with_the_list(
        self, tmp_path, monkeypatch, two_clusters, capsys
    ):
        """Multi-cluster work instruction (2026-12-17): a non-interactive
        run (cron, CI) must not pick a cluster and must not hang on a
        prompt - it aborts with exit code 2 and lists every cluster
        with its cluster_id so the call can be corrected."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters, noninteractive=True)

        def must_not_prompt(*a, **kw):
            raise AssertionError("non-interactive runs must never reach the prompt")

        monkeypatch.setattr(disc, "prompt_cluster_selection", must_not_prompt)
        with pytest.raises(SystemExit) as exc:
            disc.discover_all()
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "non-interactive" in err
        assert "cluster_id" in err
        assert "clu-a" in err and "clu-b" in err

    def test_explicit_cluster_name_preselects(self, tmp_path, monkeypatch, two_clusters, capsys):
        """-C/--cluster with a unique cluster_name skips the prompt."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters, cluster_name="clu-b")

        def must_not_prompt(*a, **kw):
            raise AssertionError("an explicit -C must not prompt")

        monkeypatch.setattr(disc, "prompt_cluster_selection", must_not_prompt)
        config = disc.discover_all()
        assert set(config.nodes) == {"b1"}
        assert next(iter(config.clusters.values()))["cluster_name"] == "clu-b"

    def test_explicit_cluster_id_preselects(self, tmp_path, monkeypatch, two_clusters):
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        disc = _discovery(
            tmp_path, monkeypatch, two_clusters, cluster_name=cluster_id_for("clu-a", ["a1"])
        )
        monkeypatch.setattr(
            disc,
            "prompt_cluster_selection",
            lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("an explicit -C must not prompt")
            ),
        )
        config = disc.discover_all()
        assert set(config.nodes) == {"a1"}

    def test_unknown_explicit_cluster_aborts(self, tmp_path, monkeypatch, two_clusters, capsys):
        """An explicit -C that matches nothing fails fast with the list
        (no silent fallthrough to a prompt or first cluster)."""
        disc = _discovery(tmp_path, monkeypatch, two_clusters, cluster_name="ghost")
        with pytest.raises(SystemExit) as exc:
            disc.discover_all()
        assert exc.value.code == 2
        assert "ghost" in capsys.readouterr().err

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
        assert seen["default"] is not None and seen["default"].startswith("clu-b-"), (
            "the Enter-default is the cluster_id of the cluster containing the CLI nodes"
        )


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
        entry = next(iter(config.clusters.values()))
        assert entry["sid"] == "S4D"


class TestSameNamedClusters:
    """Acceptance criterion 2 of the multi-cluster work instruction
    (2026-12-17): two clusters with an identical name must stay
    distinguishable by cluster_id - no overwriting in maps or report
    filenames."""

    def _same_name_dir(self, tmp_path):
        sos_dir = tmp_path / "sos"
        _sos(
            sos_dir,
            "sosreport-a1-1",
            "a1",
            {"etc/corosync/corosync.conf": _corosync("prod", ["a1", "a2"])},
        )
        _sos(
            sos_dir,
            "sosreport-b1-1",
            "b1",
            {"etc/corosync/corosync.conf": _corosync("prod", ["b1", "b2"])},
        )
        return sos_dir

    def test_same_name_different_nodelists_stay_separate(self, tmp_path, monkeypatch):
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        disc = _discovery(tmp_path, monkeypatch, self._same_name_dir(tmp_path))

        clusters = disc.discover_sosreports_with_clusters()

        assert len(clusters) == 2, "same name, different nodelists: two clusters"
        assert {c["cluster_name"] for c in clusters.values()} == {"prod"}
        assert len({c["cluster_id"] for c in clusters.values()}) == 2, (
            "the cluster_id distinguishes same-named clusters"
        )
        assert cluster_id_for("prod", ["a1", "a2"]) in clusters
        assert cluster_id_for("prod", ["b1", "b2"]) in clusters

    def test_same_name_selection_by_id_analyzes_the_right_one(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        disc = _discovery(tmp_path, monkeypatch, self._same_name_dir(tmp_path))
        disc.cluster_name = cluster_id_for("prod", ["b1", "b2"])

        config = disc.discover_all()

        out = capsys.readouterr().out
        assert "Analyzing cluster 'prod' only" in out
        entry = next(iter(config.clusters.values()))
        assert entry["cluster_id"] == cluster_id_for("prod", ["b1", "b2"])
        assert entry["nodes"] == ["b1"], "the b-side cluster, not the same-named a-side"

    def test_same_name_selection_by_name_demands_the_id(self, tmp_path, monkeypatch, capsys):
        """-C prod with two clusters named prod: fail-fast, demand the
        unique cluster_id, list both."""
        disc = _discovery(tmp_path, monkeypatch, self._same_name_dir(tmp_path))
        disc.cluster_name = "prod"

        with pytest.raises(SystemExit) as exc:
            disc.discover_all()

        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "matches several clusters" in err
        assert err.count("cluster_id: prod-") == 2

    def test_unreadable_corosync_joins_by_listed_membership(self, tmp_path, monkeypatch):
        """User note 2026-12-17: every member archive carries the cluster
        name AND the full member list - so membership is verified from
        both. An archive whose corosync.conf is unreadable (no nodelist
        evidence) still joins the same-named group that lists its
        hostname as a member, instead of forming a spurious second
        cluster."""
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        sos_dir = tmp_path / "sos"
        conf = _corosync("hana2", ["hana-03", "hana-04"])
        _sos(sos_dir, "sosreport-hana-03-1", "hana-03", {"etc/corosync/corosync.conf": conf})
        # hana-04: name only from pcs status, no nodelist evidence
        _sos(
            sos_dir,
            "sosreport-hana-04-1",
            "hana-04",
            {"sos_commands/pacemaker/pcs_status": "Cluster name: hana2\n2 nodes configured\n"},
        )

        disc = _discovery(tmp_path, monkeypatch, sos_dir)
        clusters = disc.discover_sosreports_with_clusters()

        assert len(clusters) == 1, "hana-04 is a listed member of hana2 - one cluster"
        entry = next(iter(clusters.values()))
        assert entry["cluster_name"] == "hana2"
        assert set(entry["nodes"]) == {"hana-03", "hana-04"}
        assert cluster_id_for("hana2", ["hana-03", "hana-04"]) in clusters

    def _twin_clusters(self, tmp_path, key_a=b"KEY-A" * 26, key_b=b"KEY-B" * 26):
        """Two clusters named 'prod', both with nodes node1/node2 - only
        the corosync authkey (and the ring addresses) differ."""
        sos_dir = tmp_path / "sos"
        for side, key, net in (("a", key_a, "10.1.0"), ("b", key_b, "10.2.0")):
            conf = (
                "totem {\n cluster_name: prod\n}\nnodelist {\n"
                f"  node {{\n    ring0_addr: {net}.1\n    name: node1\n  }}\n"
                f"  node {{\n    ring0_addr: {net}.2\n    name: node2\n  }}\n}}\n"
            )
            for node in ("node1", "node2"):
                d = _sos(
                    sos_dir,
                    f"sosreport-{node}-{side}-1",
                    node,
                    {"etc/corosync/corosync.conf": conf},
                )
                if key is not None:
                    (d / "etc" / "corosync" / "authkey").write_bytes(key)
        return sos_dir

    def test_same_name_and_same_hostnames_split_by_authkey(self, tmp_path, monkeypatch):
        """User note 2026-12-17: different clusters can have the same
        cluster name AND the same hostnames. Name and nodelist cannot
        separate them - the corosync authkey (identical within a
        cluster, different between clusters) does. Both clusters keep
        BOTH of their archives; nothing collapses per hostname."""
        disc = _discovery(tmp_path, monkeypatch, self._twin_clusters(tmp_path))

        clusters = disc.discover_sosreports_with_clusters()

        assert len(clusters) == 2, "same name + same hosts, different authkey: two clusters"
        assert len(set(clusters)) == 2, "distinct cluster_ids despite identical name+members"
        for entry in clusters.values():
            assert entry["cluster_name"] == "prod"
            assert set(entry["nodes"]) == {"node1", "node2"}
        paths = {p for e in clusters.values() for p in e["nodes"].values()}
        assert len(paths) == 4, "all four archives survive (no per-hostname collapse)"
        sides = {
            frozenset(Path(p).name.split("-")[2] for p in e["nodes"].values())
            for e in clusters.values()
        }
        assert sides == {frozenset({"a"}), frozenset({"b"})}, (
            "each cluster holds only its own side's archives"
        )

    def test_same_name_and_hosts_without_authkey_split_by_corosync_conf(
        self, tmp_path, monkeypatch
    ):
        """No authkey in the archives: the normalized corosync.conf
        (different ring addresses) still separates the twins."""
        sos_dir = self._twin_clusters(tmp_path, key_a=None, key_b=None)
        disc = _discovery(tmp_path, monkeypatch, sos_dir)

        clusters = disc.discover_sosreports_with_clusters()

        assert len(clusters) == 2

    def test_twin_clusters_by_name_demand_the_id(self, tmp_path, monkeypatch, capsys):
        disc = _discovery(tmp_path, monkeypatch, self._twin_clusters(tmp_path), cluster_name="prod")
        with pytest.raises(SystemExit) as exc:
            disc.discover_all()
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "matches several clusters" in err
        assert err.count("cluster_id: prod-") == 2

    def test_authkey_fingerprint_never_exposes_the_key(self, tmp_path):
        from sap_cluster_checks.access.sosreport_discovery import SOSReportDiscoveryMixin

        d = tmp_path / "s" / "etc" / "corosync"
        d.mkdir(parents=True)
        (d / "authkey").write_bytes(b"SUPERSECRETKEY" * 9)
        akey, cfp = SOSReportDiscoveryMixin.corosync_fingerprints(str(tmp_path / "s"))
        assert akey and len(akey) == 16 and "SUPERSECRET" not in akey
        assert cfp is None, "no corosync.conf, no conf fingerprint"

    def test_report_filename_always_carries_name_and_id(self):
        """The report filename embeds the cluster name AND the
        cluster_id ('hc' marker, ID always - user decision 2026-12-17):
        {ts}_{cluster}_hc_{hash8}.yaml."""
        from sap_cluster_checks.access.cluster_id import (
            cluster_id_for,
            id_suffix,
            report_file_identity,
        )

        cid = cluster_id_for("hana2", ["hana-03", "hana-04"])
        clusters = {cid: {"cluster_name": "hana2", "cluster_id": cid, "nodes": ["hana-03"]}}
        name, rid = report_file_identity(clusters)
        assert name == "hana2"
        assert rid == cid
        assert id_suffix(cid) == f"_hc_{cid.rsplit('-', 1)[-1]}"
        assert len(id_suffix(cid)) == len("_hc_") + 8

    def test_legacy_name_keyed_config_is_migrated(self):
        """Legacy cluster_access_config.yaml files keyed by cluster_name
        are migrated on load (AccessConfig.__post_init__ is the single
        choke point): entries get a cluster_id, are re-keyed, and keep
        their data."""
        from sap_cluster_checks.access.cluster_id import cluster_id_for
        from sap_cluster_checks.access.models import AccessConfig

        data = {
            "clusters": {"hana2": {"nodes": ["hana-03", "hana-04"], "discovered_from": "ssh"}},
            "nodes": {},
        }
        config = AccessConfig(**data)

        cid = cluster_id_for("hana2", ["hana-03", "hana-04"])
        assert list(config.clusters) == [cid]
        entry = config.clusters[cid]
        assert entry["cluster_name"] == "hana2"
        assert entry["cluster_id"] == cid
        assert entry["nodes"] == ["hana-03", "hana-04"]
