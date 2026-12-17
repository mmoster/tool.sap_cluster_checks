"""SOSreport discovery edges (coverage round 5).

Pins two fixes found while covering the module - the etc/hostname
second pass now runs through the shared, S4-validating resolver, and
cluster-node matching compares short names instead of substrings
(hana1 must never take hana10's sosreport) - plus the honest debug
messages of the read-failure paths and the remaining branches.
"""

import logging

import sap_cluster_checks.access.sosreport_discovery as disc_mod

from test_sosreport_discovery import _corosync_conf, _Discovery, _make_tree

LOGGER = "sap_cluster_checks.access.sosreport_discovery"


def _tree(tmp_path, dirname, files=None, hostname=None):
    root = _make_tree(tmp_path, dirname, hostname=hostname)
    for relpath, content in (files or {}).items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


class TestHostnameSecondPass:
    """The 'also check etc/hostname' pass over non-sosreport-* dirs."""

    def test_plain_extracted_dir_is_found(self, tmp_path):
        _tree(tmp_path, "extracted-node", hostname="hana-05")
        found = _Discovery(str(tmp_path)).discover_sosreports()
        assert found == {"hana-05": str(tmp_path / "extracted-node")}

    def test_implausible_hostname_never_becomes_a_config_key(self, tmp_path):
        # S4: etc/hostname is remote-controlled content; the raw read
        # used to accept anything
        _tree(tmp_path, "evil-node", hostname="../../etc;rm -rf")
        assert _Discovery(str(tmp_path)).discover_sosreports() == {}

    def test_unreadable_hostname_does_not_crash_discovery(self, tmp_path):
        good = _tree(tmp_path, "good-node", hostname="hana-06")
        bad = _tree(tmp_path, "bad-node", hostname="hana-07")
        (bad / "etc" / "hostname").chmod(0o000)
        found = _Discovery(str(tmp_path)).discover_sosreports()
        assert found == {"hana-06": str(good)}


class TestClusterNodeMatching:
    def test_short_name_never_matches_a_longer_hostname(self, tmp_path):
        """hana1 must not resolve to hana10's sosreport."""
        disc = _Discovery()
        seed = _tree(
            tmp_path,
            "seed",
            {"etc/corosync/corosync.conf": _corosync_conf("clu", ["hana0", "hana1"])},
        )
        other = _tree(tmp_path, "other", hostname="hana10")
        disc.config.nodes["hana0"] = {"sosreport_path": str(seed)}

        discovered = disc._discover_cluster_from_sosreports(
            {"hana0": str(seed), "hana10": str(other)}
        )

        assert "hana1" not in discovered, "a substring match hands hana1 another node's data"

    def test_exact_match_dedup_and_known_nodes(self, tmp_path):
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        disc = _Discovery()
        conf = _corosync_conf("clu", ["hana-03", "hana-04", "hana-04"])
        seed = _tree(tmp_path, "seed", {"etc/corosync/corosync.conf": conf})
        peer = _tree(tmp_path, "peer", hostname="hana-04")
        disc.config.nodes["hana-03"] = {"sosreport_path": str(seed)}
        disc.config.nodes["no-archive"] = {}

        discovered = disc._discover_cluster_from_sosreports(
            {"hana-03": str(seed), "hana-04": str(peer)}
        )

        assert discovered == {"hana-04": str(peer)}
        cid = cluster_id_for("clu", ["hana-03", "hana-04"])
        assert disc.config.clusters[cid]["nodes"] == ["hana-03", "hana-04"]


class TestReadFailureMessages:
    """Every unreadable source logs a debug line that names WHAT failed
    - the cluster-name readers used to log copy-pasted 'hostname alias'
    and 'seed-host' messages."""

    def test_cluster_name_readers_name_their_source(self, tmp_path, caplog):
        root = _tree(
            tmp_path,
            "unreadable",
            {
                "etc/corosync/corosync.conf": "totem { cluster_name: clu }\n",
                "sos_commands/pacemaker/pcs_status": "Cluster name: clu\n",
                "sos_commands/pacemaker/crm_mon_-1": "Cluster clu status\n",
            },
        )
        for rel in (
            "etc/corosync/corosync.conf",
            "sos_commands/pacemaker/pcs_status",
            "sos_commands/pacemaker/crm_mon_-1",
        ):
            (root / rel).chmod(0o000)

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert _Discovery().get_cluster_name_from_sosreport(str(root)) is None

        logged = "\n".join(r.getMessage() for r in caplog.records)
        assert "corosync.conf cluster-name read failed" in logged
        assert "pcs status cluster-name read failed" in logged
        assert "crm_mon cluster-name read failed" in logged
        assert "hostname alias" not in logged
        assert "seed-host" not in logged

    def test_every_other_reader_degrades_to_a_debug_line(self, tmp_path, caplog):
        files = {
            "sos_commands/pacemaker/pcs_status": "Cluster name: clu\n",
            "sos_commands/pacemaker/crm_mon_-1": "2 nodes configured\n",
            "sos_commands/systemd/systemctl_status_pacemaker": "Active: active (running)\n",
            "etc/corosync/corosync.conf": "node { name: hana-03 }\n",
            "etc/hostname": "hana-03\n",
            "sos_commands/networking/ip_-o_addr": "inet 10.0.0.3/24\n",
            "sos_commands/pacemaker/pcs_config": "Resource: vip_x (type=IPaddr2) ip=10.0.0.9\n",
            "sos_commands/saphana/SAPHanaSR-showAttr": "srmode=sync\n",
            "sos_commands/saphana/SAPHanaSR-showAttr_--format_script": 'Host/h/site="S1"\n',
            "sos_commands/pacemaker/crm_report/x/cib.xml": '<x name="hana_s4d_site" value="S1"/>',
            "etc/redhat-release": "Red Hat Enterprise Linux release 9.6\n",
            "installed-rpms": "pacemaker-2.1.9-1.el9.x86_64\n",
        }
        root = _tree(tmp_path, "all-unreadable", files)
        for rel in files:
            (root / rel).chmod(0o000)
        disc = _Discovery()

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert disc.was_cluster_running_in_sosreport(str(root)) == (
                True,
                "cluster status unknown from sosreport",
            )
            assert disc.get_cluster_nodes_from_sosreport(str(root)) == []
            assert disc._get_sosreport_hostname_aliases(str(root)) == set()
            disc.extract_cluster_config_from_cib(str(root))

        logged = "\n".join(r.getMessage() for r in caplog.records)
        for fragment in (
            "pcs status cluster-running probe failed",
            "crm_mon cluster-running probe failed",
            "systemctl cluster-running probe failed",
            "corosync.conf node parse failed",
            "hostname alias resolution failed",
            "node IP probe failed",
            "pcs_config extraction produced nothing",
            "reading SAPHanaSR attributes failed",
            "parsing SR site names failed",
            "parsing CIB site attributes failed",
            "corosync ring0_addr IP probe failed",
            "redhat-release version probe failed",
            "pacemaker version probe failed",
        ):
            assert fragment in logged, f"missing debug line: {fragment}"


class TestRemainingBranches:
    def test_crm_mon_cluster_error(self, tmp_path):
        root = _tree(
            tmp_path,
            "err",
            {"sos_commands/pacemaker/crm_mon_-1": "error: cluster is not available\n"},
        )
        assert _Discovery().was_cluster_running_in_sosreport(str(root)) == (
            False,
            "crm_mon shows cluster error",
        )

    def test_aliases_from_etc_hosts_skip_comments(self, tmp_path):
        root = _tree(
            tmp_path,
            "alias",
            {
                "sos_commands/networking/ip_-o_addr": "2: eth0 inet 10.0.0.3/24 brd\n",
                "etc/hosts": "# comment\n\n10.0.0.3 app-host.example.com app-host\n",
            },
            hostname="aws-i-1234",
        )
        aliases = _Discovery()._get_sosreport_hostname_aliases(str(root))
        assert aliases == {"aws-i-1234", "app-host"}

    def test_no_missing_nodes_resolves_nothing(self):
        assert _Discovery()._resolve_sosreport_aliases({"a": "/x"}, set()) == {}

    def test_vip_fallback_and_srmode_fallback(self, tmp_path):
        """M1.3: shared VIP classification (C30). The legacy parser made
        the SECOND VIP in the list the secondary by position; the shared
        rule takes vip2_/secondary-marked names only, so a second
        primary-shaped VIP is simply ignored (first-wins)."""
        pcs_config = (
            "Resource: vipx_ip_one (class=ocf provider=heartbeat type=IPaddr2)\n"
            "  Attributes: vipx_ip_one-instance_attributes\n"
            "    ip=10.0.0.10\n"
            "Resource: vipx_ip_two (class=ocf provider=heartbeat type=IPaddr2)\n"
            "  Attributes: vipx_ip_two-instance_attributes\n"
            "    ip=10.0.0.11\n"
        )
        root = _tree(
            tmp_path,
            "vip",
            {
                "sos_commands/pacemaker/pcs_config": pcs_config,
                "sos_commands/saphana/SAPHanaSR-showAttr": "srmode = syncmem\n",
            },
        )
        config = _Discovery().extract_cluster_config_from_cib(str(root))
        assert config["virtual_ip"] == "10.0.0.10"
        assert "secondary_vip" not in config, "positional secondary assignment is gone"
        assert config["replication_mode"] == "syncmem"

    def test_extract_finds_a_differently_named_directory(self, tmp_path, monkeypatch):
        archive = tmp_path / "sosreport-hana-03-2026-12-15-abcdef.tar.xz"
        archive.write_bytes(b"")

        def fake_extract(path, base, expected_dir=None, timeout=300):
            # pre-B6 leftover shape: extraction landed under a slightly
            # different name; the caller's prefix scan still finds it
            (tmp_path / "sosreport-hana-03-2026-12-15-zzz").mkdir()
            return True, ""

        monkeypatch.setattr(disc_mod, "run_sosreport_extraction", fake_extract)
        ok, result = _Discovery()._extract_sosreport(str(archive))
        assert ok
        assert result.endswith("sosreport-hana-03-2026-12-15-zzz")

    def test_extract_listing_failure_is_a_clean_error(self, tmp_path, monkeypatch):
        archive = tmp_path / "sosreport-x.tar.xz"
        archive.write_bytes(b"")
        monkeypatch.setattr(
            disc_mod,
            "run_sosreport_extraction",
            lambda p, b, expected_dir=None, timeout=300: (True, ""),
        )

        def boom(path):
            raise PermissionError("listing denied")

        monkeypatch.setattr(disc_mod.os, "listdir", boom)
        assert _Discovery()._extract_sosreport(str(archive)) == (False, "listing denied")

    def test_raising_extraction_is_reported_per_archive(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "sosreport-hana-03.tar.xz").write_bytes(b"")

        def boom(self, path):
            raise RuntimeError("extractor exploded")

        monkeypatch.setattr(disc_mod.SOSReportDiscoveryMixin, "_extract_sosreport", boom)
        _Discovery(str(tmp_path)).discover_sosreports()
        assert "[ERROR] sosreport-hana-03.tar.xz: extractor exploded" in capsys.readouterr().out

    def test_unassigned_node_matched_through_nodelist(self, tmp_path, capsys):
        from sap_cluster_checks.access.cluster_id import cluster_id_for

        _tree(
            tmp_path,
            "sosreport-a-1",
            {"etc/corosync/corosync.conf": _corosync_conf("clu", ["hana-03", "hana-04"])},
            hostname="hana-03",
        )
        _tree(tmp_path, "sosreport-b-1", hostname="hana-04")

        clusters = _Discovery(str(tmp_path)).discover_sosreports_with_clusters()

        cid = cluster_id_for("clu", ["hana-03", "hana-04"])
        assert set(clusters[cid]["nodes"]) == {"hana-03", "hana-04"}
        # 'clu' as a BARE key no longer exists (ID-keyed); no unknown
        # bucket is created either
        assert not any(info.get("cluster_name") == "(unknown)" for info in clusters.values())
        assert "matched to cluster 'clu' (from nodelist)" in capsys.readouterr().out

    def test_merge_prints_the_virtual_ip(self, tmp_path, capsys, monkeypatch):
        disc = _Discovery()
        monkeypatch.setattr(
            disc, "extract_cluster_config_from_cib", lambda path: {"virtual_ip": "10.0.0.9"}
        )
        disc.merge_first_sosreport_cluster_config("clu", "/sos")
        assert "Virtual IP: 10.0.0.9" in capsys.readouterr().out
