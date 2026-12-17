"""Config display coverage, round 2 (improvements plan rev 4, P2).

config_display.py is the presentation layer for --show-config / -E /
-D and sat at 24% coverage: the smoke test from T1-Rest only proved
the top of show_config. These tests drive the real render paths with
a realistic saved access config - cluster sections (with and without
SID), node summaries, quick commands, the Ansible group_vars export
and the delete flow - plus their negative paths (missing file, unknown
cluster, no-SID export, EOF-declined delete).
"""

import yaml

from sap_cluster_checks.access.config_display import (
    delete_config,
    export_ansible_vars,
    show_config,
)


def _sample_config(tmp_path, name="cluster_access_config.yaml"):
    """A realistic saved access config: two clusters, rich cluster
    info (SID + properties + stonith + sites + node hardware), a
    no-SID cluster (fresh discovery), accessible and no-access nodes."""
    config = {
        "clusters": {
            "s4h-prod": {
                "nodes": ["hana-03", "hana-04"],
                "cluster_running": True,
                "discovered_from": "hana-03",
                "sid": "S4D",
                "instance_number": "00",
                "virtual_ip": "192.168.5.231",
                "vip_resource": "vip_S4D_HDB00",
                "secondary_vip": "192.168.5.234",
                "secondary_vip_resource": "vip2_S4D_HDB00",
                "resource_name": "rsc_SAPHanaCon_S4D_HDB00",
                "resource_type": "SAPHanaController",
                "topology_resource": "rsc_SAPHanaTop_S4D_HDB00",
                "cluster_name": "s4_doc_clus",
                "stonith_device": "fence_sbd",
                "stonith_type": "external/sbd",
                "stonith_params": {"pcmk_host_map": "hana-03:hana-03;hana-04:hana-04"},
                "replication_mode": "sync",
                "operation_mode": "logreplay",
                "sites": ["SITE1", "SITE2"],
                "secondary_read": None,
                "resource_stickiness": 1000,
                "migration_threshold": 5000,
                "automated_register": True,
                "prefer_site_takeover": True,
                "duplicate_primary_timeout": 7200,
                "node1_hostname": "hana-03",
                "node1_fqdn": "hana-03.example.com",
                "node1_ip": "192.168.5.3",
                "node2_hostname": "hana-04",
                "node2_fqdn": "hana-04.example.com",
                "node2_ip": "192.168.5.4",
                "node_hardware": {
                    "hana-03": {"cpu_count": 16, "ram_gb": 256},
                    "hana-04": {"cpu_count": 16, "ram_gb": 256},
                },
                "hana_installed": True,
            },
            "lab-fresh": {
                "nodes": ["lab-01"],
                "cluster_running": False,
                "resource_type": "SAPHanaController",
                "node1_hostname": "lab-01",
                "stonith_device": "",
            },
        },
        "nodes": {
            "hana-03": {"preferred_method": "ssh", "machine_id": "aabbccddeeff0011"},
            "hana-04": {"preferred_method": "sosreport", "machine_id": "aabbccddeeff0022"},
            "lab-01": {"preferred_method": None, "machine_id": "aabbccddeeff0033"},
        },
        "sosreport_directory": "/tmp/sosreports",
        "ansible_inventory_path": "/etc/ansible/hosts",
        "ansible_inventory_source": "default",
        "discovery_timestamp": "2026-12-12T09:00:00",
    }
    path = tmp_path / name
    path.write_text(yaml.dump(config, default_flow_style=False))
    return path


class TestShowConfig:
    def test_missing_file_is_honest(self, tmp_path, capsys):
        ok = show_config(tmp_path / "nope.yaml", None, config_only=False)
        assert ok is False
        out = capsys.readouterr().out
        assert "No configuration file found" in out

    def test_full_render_names_clusters_and_nodes(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        ok = show_config(path, None, config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        assert "s4h-prod" in out, "cluster names render"
        assert "hana-03" in out, "node summary renders"
        assert "Accessible (2)" in out, "accessible node section renders"
        assert "No access (1)" in out, "no-access nodes render"
        assert "Quick Commands" in out
        assert "Force rediscover" in out
        assert "[aabbccdd]" in out, "machine-id prefix renders"

    def test_cluster_filter_by_name(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        # the legacy KEY still resolves (exact key match)
        ok = show_config(path, "s4h-prod", config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        # the DISPLAY name comes from the entry's cluster_name field
        # (multi-cluster work instruction 2026-12-17: the key is the ID)
        assert "Nodes in Cluster 's4_doc_clus'" in out, "filtered node table"
        assert "hana-04" in out
        assert "lab-fresh" not in out or "lab-01" not in out

        # ... and the cluster_name resolves too
        ok = show_config(path, "s4_doc_clus", config_only=False)
        assert ok is True
        assert "Nodes in Cluster 's4_doc_clus'" in capsys.readouterr().out

    def test_cluster_filter_by_node_hostname(self, tmp_path, capsys):
        # a hostname resolves to the cluster that contains it
        path = _sample_config(tmp_path)
        ok = show_config(path, "lab-01", config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        assert "Nodes in Cluster 'lab-fresh'" in out

    def test_rich_cluster_section_renders_hana_details(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        show_config(path, "s4h-prod", config_only=False)
        out = capsys.readouterr().out
        assert "sid: S4D" in out, "SID renders"
        assert "hostname: hana-03" in out, "node details render"
        assert "stonith_device" in out, "STONITH section renders"
        assert "SITE1" in out, "sites render"
        assert "resource_stickiness" in out, "cluster properties render"

    def test_no_sid_cluster_section_renders_what_it_has(self, tmp_path, capsys):
        # the SID-less branch: hana_landscape from resource_type etc.
        path = _sample_config(tmp_path)
        show_config(path, "lab-fresh", config_only=False)
        out = capsys.readouterr().out
        assert "SID not stored" in out, "fresh-discovery branch renders"
        assert "hana_landscape" in out, "resource_type-based landscape renders"

    def test_config_only_skips_node_and_command_sections(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        show_config(path, None, config_only=True)
        out = capsys.readouterr().out
        assert "s4_doc_clus" in out, "clusters still render (by display name)"
        assert "lab-fresh" in out
        assert "Quick Commands" not in out, "command section is skipped"
        assert "SOSreport Directory" not in out

    def test_no_clusters_and_no_nodes_configs(self, tmp_path, capsys):
        # negative: a config with neither clusters nor nodes renders
        # the honest "run discovery" hint, not a crash
        path = tmp_path / "cluster_access_config.yaml"
        path.write_text(yaml.dump({"sosreport_directory": None}))
        ok = show_config(path, None, config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        assert "No clusters discovered yet" in out


class TestExportAnsibleVars:
    def test_missing_file(self, tmp_path, capsys):
        ok = export_ansible_vars(tmp_path / "nope.yaml", "clu")
        assert ok is False

    def test_unknown_cluster_lists_available(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        ok = export_ansible_vars(path, "does-not-exist", None)
        assert ok is False
        out = capsys.readouterr().out
        assert "s4h-prod" in out, "the message names what IS available"

    def test_no_sid_cluster_refuses(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        ok = export_ansible_vars(path, "lab-fresh", None)
        assert ok is False
        assert "No SAP HANA configuration found" in capsys.readouterr().out

    def test_export_renders_group_vars_to_stdout(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        ok = export_ansible_vars(path, "s4h-prod", None)
        assert ok is True
        out = capsys.readouterr().out
        assert "sap_hana_ha_pacemaker_hana_sid: S4D" in out
        assert "sap_hana_ha_pacemaker_node1_fqdn: hana-03.example.com" in out
        assert "sap_hana_ha_pacemaker_vip: 192.168.5.231" in out
        assert "sap_hana_ha_pacemaker_cluster_name: s4h-prod" in out

    def test_export_writes_file(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        out_file = tmp_path / "group_vars" / "s4h.yml"
        out_file.parent.mkdir()
        ok = export_ansible_vars(path, "s4h-prod", str(out_file))
        assert ok is True
        content = out_file.read_text()
        assert "sap_hana_ha_pacemaker_hana_sid" in content
        out = capsys.readouterr().out
        assert "Written to" in out or str(out_file) in out


class TestDeleteConfig:
    def test_deletes_status_file_and_reports_on_confirm(self, tmp_path, capsys, monkeypatch):
        config = tmp_path / "cluster_access_config.yaml"
        config.write_text("clusters: {}")
        (tmp_path / "last_run_status.yaml").write_text("status: ok")
        for i in range(3):
            (tmp_path / f"health_check_report_{i}.yaml").write_text("r: 1")

        monkeypatch.setattr("builtins.input", lambda *a: "y")
        ok = delete_config(config)
        assert ok is True
        assert not (tmp_path / "last_run_status.yaml").exists()
        assert not list(tmp_path.glob("health_check_report_*.yaml"))
        assert config.exists(), "the access config itself is preserved"
        out = capsys.readouterr().out
        assert "preserved" in out, "the kept-config note renders"

    def test_eof_decline_keeps_report_files(self, tmp_path, capsys, monkeypatch):
        config = tmp_path / "cluster_access_config.yaml"
        config.write_text("clusters: {}")
        (tmp_path / "last_run_status.yaml").write_text("status: ok")
        (tmp_path / "health_check_report_1.yaml").write_text("r: 1")

        def eof(*args):
            raise EOFError()

        monkeypatch.setattr("builtins.input", eof)
        ok = delete_config(config)
        assert ok is True, "the status file alone was deleted"
        assert (tmp_path / "health_check_report_1.yaml").exists(), (
            "declined prompt keeps the reports"
        )

    def test_nothing_to_delete_returns_false(self, tmp_path, capsys):
        config = tmp_path / "cluster_access_config.yaml"
        config.write_text("clusters: {}")
        ok = delete_config(config)
        assert ok is False
        assert "No files deleted" in capsys.readouterr().out


class TestUnknownSelectorResolution:
    def test_unassigned_known_node_fails_with_context(self, tmp_path, capsys):
        # negative: a node that exists in `nodes` but belongs to no
        # cluster gets the honest not-assigned message
        path = _sample_config(tmp_path)
        config = yaml.safe_load(path.read_text())
        config["nodes"]["orphan-01"] = {"preferred_method": "ssh"}
        path.write_text(yaml.dump(config))

        ok = show_config(path, "orphan-01", config_only=False)
        assert ok is False
        out = capsys.readouterr().out
        assert "not assigned to any cluster" in out

    def test_totally_unknown_selector_lists_both(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        ok = show_config(path, "does-not-exist", config_only=False)
        assert ok is False
        out = capsys.readouterr().out
        assert "not found as cluster or node" in out
        # available clusters list display name AND key (the -C id)
        assert "s4_doc_clus (s4h-prod)" in out
        assert "lab-fresh (lab-fresh)" in out


class TestNoSidRichBranch:
    def test_sidless_cluster_with_full_details_renders_every_section(self, tmp_path, capsys):
        # the SID-not-stored branch has its own full render (node2,
        # VIP + secondary, system replication with named sites,
        # stonith params beyond pcmk_host_map) - drive them all
        path = _sample_config(tmp_path)
        config = yaml.safe_load(path.read_text())
        config["clusters"]["lab-fresh"] = {
            "nodes": ["lab-01", "lab-02"],
            "resource_type": "SAPHana",
            "node1_hostname": "lab-01",
            "node1_fqdn": "lab-01.example.com",
            "node1_ip": "192.168.5.101",
            "node2_hostname": "lab-02",
            "node2_fqdn": "lab-02.example.com",
            "node2_ip": "192.168.5.102",
            "virtual_ip": "192.168.5.200",
            "vip_resource": "vip_lab",
            "secondary_vip": "192.168.5.201",
            "secondary_vip_resource": "vip2_lab",
            "replication_mode": "async",
            "operation_mode": "offline",
            "site1_name": "DC1",
            "site2_name": "DC2",
            "stonith_device": "",
            "stonith_params": {"pcmk_host_map": "lab-01:lab-01", "ip": "10.0.0.9"},
        }
        path.write_text(yaml.dump(config))

        ok = show_config(path, "lab-fresh", config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        assert "node2_hostname: lab-02" in out, "node 2 details render"
        assert "secondary_vip: 192.168.5.201" in out, "secondary VIP renders"
        assert "secondary_vip_resource: vip2_lab" in out
        assert "replication_mode: async" in out
        assert "site2_name: DC2" in out, "named sites win over the sites list"
        assert "ip: 10.0.0.9" in out, "non-host-map stonith params render"
        assert "hana_landscape: Scale-Up" in out, "SAPHana agent -> Scale-Up"


class TestManyAccessibleNodes:
    def test_more_than_ten_accessible_nodes_gets_and_more(self, tmp_path, capsys):
        path = _sample_config(tmp_path)
        config = yaml.safe_load(path.read_text())
        for i in range(12):
            config["nodes"][f"extra-{i:02d}"] = {"preferred_method": "ssh"}
        path.write_text(yaml.dump(config))

        ok = show_config(path, None, config_only=False)
        assert ok is True
        out = capsys.readouterr().out
        assert "and" in out and "more" in out, "the >10-nodes summary line renders (truncated list)"


def test_export_ansible_vars_empty_config_degrades_not_crashes(tmp_path, capsys):
    """F14 (external audit 2026-12-16): a 0-byte config crashed with an
    AttributeError in export_ansible_vars (the show_config guard from
    review round 2 E3 existed; this handler was missed)."""
    from sap_cluster_checks.access.config_display import export_ansible_vars

    cfg = tmp_path / "cluster_access_config.yaml"
    cfg.write_text("")
    assert export_ansible_vars(cfg, "whatever") is False
    assert "not found in configuration" in capsys.readouterr().out
