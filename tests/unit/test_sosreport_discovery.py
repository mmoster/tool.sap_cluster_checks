"""Unit tests for access/sosreport_discovery.py.

Everything runs on synthetic sosreport trees in tmp_path and real
tar archives created with the tarfile module - no live cluster, no
network. The CIBParser code paths use a fully faked parser; the
file-based config extraction paths exercise the real regexes against
representative sosreport file content.
"""

import tarfile
from pathlib import Path
from types import SimpleNamespace

import sap_cluster_checks.access.archive_safety as safety_mod
import sap_cluster_checks.lib.cib_parser as cib_parser_mod
from sap_cluster_checks.access.sosreport_discovery import SOSReportDiscoveryMixin


class _Discovery(SOSReportDiscoveryMixin):
    """Minimal host carrying the mixin."""

    def __init__(self, sosreport_dir=None, debug=False):
        self.sosreport_dir = sosreport_dir
        self.debug = debug
        self.config = SimpleNamespace(nodes={}, clusters={})


def _make_tree(sos_path, dirname, hostname=None):
    """Create an extracted-sosreport-shaped directory."""
    d = Path(sos_path) / dirname
    (d / "etc").mkdir(parents=True, exist_ok=True)
    if hostname is not None:
        (d / "etc" / "hostname").write_text(hostname + "\n")
    return d


def _make_archive(tmp_path, archive_name, top_dir_name, hostname="hana-03"):
    """Write a real .tar.xz archive with a sosreport-shaped top directory."""
    staging = tmp_path / ("src-" + archive_name)
    top = staging / top_dir_name
    (top / "etc").mkdir(parents=True)
    (top / "etc" / "hostname").write_text(hostname + "\n")
    archive_path = tmp_path / archive_name
    with tarfile.open(archive_path, "w:xz") as tf:
        tf.add(top, arcname=top_dir_name)
    return archive_path


def _corosync_conf(cluster_name, nodes):
    lines = [f"totem {{\n  cluster_name: {cluster_name}\n}}\nnodelist {{\n"]
    for i, node in enumerate(nodes):
        lines.append(f"  node {{\n    ring0_addr: 10.0.0.{i + 1}\n    name: {node}\n  }}\n")
    lines.append("}\n")
    return "".join(lines)


# --------------------------------------------------------------------------
# _extract_sosreport
# --------------------------------------------------------------------------


def test_extract_already_extracted_dir(tmp_path):
    disc = _Discovery(str(tmp_path))
    _make_tree(tmp_path, "sosreport-hana-03-12345", hostname="hana-03")

    ok, result = disc._extract_sosreport(str(tmp_path / "sosreport-hana-03-12345.tar.xz"))
    assert ok is True
    assert result == str(tmp_path / "sosreport-hana-03-12345")


def test_extract_real_archive_happy_path(tmp_path):
    disc = _Discovery(str(tmp_path))
    archive = _make_archive(tmp_path, "sosreport-hana-03-12345.tar.xz", "sosreport-hana-03-12345")

    ok, result = disc._extract_sosreport(str(archive))
    assert ok is True
    assert result == str(tmp_path / "sosreport-hana-03-12345")
    assert (tmp_path / "sosreport-hana-03-12345" / "etc" / "hostname").exists()


def test_extract_archive_with_mismatched_top_dir(tmp_path):
    """Valid sosreport shape, but the top dir name does not match the
    expected name and its prefix does not match either -> honest failure."""
    disc = _Discovery(str(tmp_path))
    archive = _make_archive(tmp_path, "sosreport-hana-03-12345.tar.xz", "sosreport-node9")

    ok, result = disc._extract_sosreport(str(archive))
    assert ok is False
    assert "no sosreport directory" in result


def test_extract_rejects_non_sosreport_shape(tmp_path):
    disc = _Discovery(str(tmp_path))
    archive = _make_archive(tmp_path, "sosreport-random-1.tar.xz", "randomstuff")

    ok, result = disc._extract_sosreport(str(archive))
    assert ok is False
    assert "Archive rejected" in result
    assert "does not look like a sosreport" in result


def test_extract_rejects_path_traversal(tmp_path):
    staging = tmp_path / "src-bad"
    staging.mkdir()
    (staging / "payload").write_text("x")
    archive_path = tmp_path / "sosreport-evil-1.tar.xz"
    with tarfile.open(archive_path, "w:xz") as tf:
        tf.add(staging / "payload", arcname="../escape")

    disc = _Discovery(str(tmp_path))
    ok, result = disc._extract_sosreport(str(archive_path))
    assert ok is False
    assert "escapes" in result


def test_extract_unknown_format_after_validation(tmp_path, monkeypatch):
    """Validation (faked OK) passes but the extension has no tar variant."""
    weird = tmp_path / "sosreport-hana-03-12345.rar"
    weird.write_bytes(b"not a tar")
    monkeypatch.setattr(safety_mod, "validate_sosreport_archive", lambda p: (True, ""))

    disc = _Discovery(str(tmp_path))
    ok, result = disc._extract_sosreport(str(weird))
    assert ok is False
    assert "Unknown archive format" in result


def test_extract_tar_failure_and_exceptions(tmp_path, monkeypatch):
    disc = _Discovery(str(tmp_path))

    safety = safety_mod
    monkeypatch.setattr(safety, "validate_sosreport_archive", lambda p: (True, ""))

    # S-5: the tar call runs through executor.run_local
    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, "corrupt archive"),
    )
    ok, result = disc._extract_sosreport(str(tmp_path / "sosreport-a-1.tar"))
    assert ok is False and "Extract failed" in result

    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, f"Command timed out after {timeout}s"),
    )
    ok, result = disc._extract_sosreport(str(tmp_path / "sosreport-a-1.tar"))
    assert ok is False and "timed out" in result

    # run_local's own boundary catches everything; the fake mirrors
    # its contract: (False, reason), never a raise
    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, "Command failed: no space left"),
    )
    ok, result = disc._extract_sosreport(str(tmp_path / "sosreport-a-1.tar"))
    assert ok is False and "no space left" in result


# --------------------------------------------------------------------------
# discover_sosreports + extended data
# --------------------------------------------------------------------------


def test_discover_sosreports_empty_and_missing(tmp_path):
    assert _Discovery(str(tmp_path)).discover_sosreports() == {}
    assert _Discovery(str(tmp_path / "missing")).discover_sosreports() == {}


def test_discover_sosreports_extracts_archives_and_reports_failures(tmp_path, capsys):
    disc = _Discovery(str(tmp_path))
    _make_archive(tmp_path, "sosreport-hana-03-12345.tar.xz", "sosreport-hana-03-12345")
    _make_archive(tmp_path, "sosreport-hana-04-12345.tar.xz", "bogus-top-dir")
    _make_tree(tmp_path, "sosreport-hana-05-12345", hostname="hana-05")

    found = disc.discover_sosreports()

    assert found == {
        "hana-03": str(tmp_path / "sosreport-hana-03-12345"),
        "hana-05": str(tmp_path / "sosreport-hana-05-12345"),
    }
    assert disc.config.sosreport_directory == str(tmp_path)
    out = capsys.readouterr().out
    assert "[OK] sosreport-hana-03-12345.tar.xz" in out
    assert "[FAIL] sosreport-hana-04-12345.tar.xz" in out
    assert "Found 2 SOSreports" in out


def test_check_sosreport_extended_data_suggestion(tmp_path, capsys):
    disc = _Discovery(str(tmp_path))

    base = _make_tree(tmp_path, "sosreport-hana-03-12345", hostname="hana-05")
    disc._check_sosreport_extended_data({"hana-05": str(base)})
    out = capsys.readouterr().out
    assert "[SUGGESTION]" in out
    assert "-R --configure-extensions" in out

    # With SAPHanaSR-showAttr present there is no suggestion
    extras = base / "sos_commands" / "sos_extras" / "sap_hana_ha"
    extras.mkdir(parents=True)
    (extras / "SAPHanaSR-showAttr").write_text("global: sync\n")
    disc._check_sosreport_extended_data({"hana-05": str(base)})
    assert "[SUGGESTION]" not in capsys.readouterr().out


def test_check_sosreport_extended_data_mixed_no_suggestion(tmp_path, capsys):
    """Some nodes have extended data -> no global suggestion."""
    disc = _Discovery(str(tmp_path))
    with_ext = _make_tree(tmp_path, "sosreport-a-1", hostname="a")
    extras = with_ext / "sos_commands" / "sos_extras" / "sap_hana_ha"
    extras.mkdir(parents=True)
    (extras / "SAPHanaSR-showAttr").write_text("x")
    without_ext = _make_tree(tmp_path, "sosreport-b-1", hostname="b")

    disc._check_sosreport_extended_data({"a": str(with_ext), "b": str(without_ext)})
    assert "[SUGGESTION]" not in capsys.readouterr().out


def test_check_sosreport_extended_hadr_styles(tmp_path, capsys):
    """Old-style (collect-hadr script) and new-style (command files)
    both count as extended data."""
    disc = _Discovery(str(tmp_path))

    old_style = _make_tree(tmp_path, "sosreport-a-1", hostname="a")
    extras = old_style / "sos_commands" / "sos_extras" / "sap_hana_ha"
    extras.mkdir(parents=True)
    (extras / "usr.local.sbin.sap-ha-collect-hadr").write_text("data")

    new_style = _make_tree(tmp_path, "sosreport-b-1", hostname="b")
    extras_new = new_style / "sos_commands" / "sos_extras" / "sap_hana_ha"
    extras_new.mkdir(parents=True)
    (extras_new / "rpm_-q_sap-hana-ha").write_text("sap-hana-ha-2.4.0")

    disc._check_sosreport_extended_data({"a": str(old_style), "b": str(new_style)})
    assert "[SUGGESTION]" not in capsys.readouterr().out


def test_scan_sosreports_recursive(tmp_path):
    disc = _Discovery()
    nested = tmp_path / "deep" / "deeper"
    nested.mkdir(parents=True)
    _make_tree(tmp_path / "deep", "sosreport-hana-03-12345", hostname="hana-03")
    _make_tree(nested, "sosreport-hana-04-12345", hostname="hana-04")
    # filename fallback via the shared resolver: segment before the
    # numeric case ID (C24 - the old parts[1] split)
    _make_tree(tmp_path / "deep", "sosreport-simple-12345678-abc", hostname=None)
    # unresolvable name (no case ID, no etc/hostname, no collector):
    # must yield NO entry rather than a parts[1] phantom
    _make_tree(tmp_path / "deep", "sosreport-unresolvable-9", hostname=None)
    (tmp_path / "deep" / ".hidden").mkdir()
    (tmp_path / "deep" / "venv").mkdir()

    found = disc.scan_sosreports_recursive(str(tmp_path))

    assert found["hana-03"] == str(tmp_path / "deep" / "sosreport-hana-03-12345")
    assert found["hana-04"] == str(nested / "sosreport-hana-04-12345")
    assert found.get("simple") == str(tmp_path / "deep" / "sosreport-simple-12345678-abc")
    assert "unresolvable" not in found, (
        "a name with no hostname source must map to nothing - the old "
        "parts[1] split would have invented the node 'unresolvable'"
    )
    assert not any(v.startswith(str(tmp_path / "deep" / ".hidden")) for v in found.values())
    assert not any("venv" in v for v in found.values())


# --------------------------------------------------------------------------
# Cluster-state probes from sosreport files
# --------------------------------------------------------------------------


def _probe_tree(tmp_path, dirname, files, hostname="hana-03"):
    d = _make_tree(tmp_path, dirname, hostname=hostname)
    for relpath, content in files.items():
        target = d / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return str(d)


def test_was_cluster_running_sosreport_all_sources(tmp_path):
    disc = _Discovery()

    stopped = _probe_tree(
        tmp_path,
        "s-1",
        {"sos_commands/pacemaker/pcs_status": "Error: cluster is not currently running"},
    )
    assert disc.was_cluster_running_in_sosreport(stopped) == (
        False,
        "pcs status shows cluster connection failed",
    )

    error = _probe_tree(
        tmp_path,
        "s-2",
        {"sos_commands/pacemaker/pcs_status": "ERROR: cluster connection refused"},
    )
    assert disc.was_cluster_running_in_sosreport(error) == (False, "pcs status shows cluster error")

    running = _probe_tree(
        tmp_path,
        "s-3",
        {"sos_commands/pacemaker/pcs_status": "Cluster name: s4h\n2 nodes configured"},
    )
    assert disc.was_cluster_running_in_sosreport(running) == (
        True,
        "pcs status shows cluster was running",
    )

    crm_down = _probe_tree(
        tmp_path, "s-4", {"sos_commands/pacemaker/crm_mon_-1": "Connection to cluster failed"}
    )
    assert disc.was_cluster_running_in_sosreport(crm_down) == (
        False,
        "crm_mon shows cluster connection failed",
    )

    crm_up = _probe_tree(
        tmp_path, "s-5", {"sos_commands/pacemaker/crm_mon_-1": "2 nodes configured online"}
    )
    assert disc.was_cluster_running_in_sosreport(crm_up) == (
        True,
        "crm_mon shows cluster was running",
    )

    systemd_up = _probe_tree(
        tmp_path,
        "s-6",
        {"sos_commands/systemd/systemctl_status_pacemaker.service": "Active: active (running)"},
    )
    assert disc.was_cluster_running_in_sosreport(systemd_up) == (
        True,
        "systemctl shows pacemaker was running",
    )

    systemd_down = _probe_tree(
        tmp_path,
        "s-7",
        {"sos_commands/systemd/systemctl_status_pacemaker.service": "Active: inactive (dead)"},
    )
    assert disc.was_cluster_running_in_sosreport(systemd_down) == (
        False,
        "systemctl shows pacemaker was not running",
    )

    empty = _probe_tree(tmp_path, "s-8", {})
    assert disc.was_cluster_running_in_sosreport(empty) == (
        True,
        "cluster status unknown from sosreport",
    )


def test_was_cluster_running_error_line_with_positive_markers(tmp_path):
    """F-3 (re-review 2026-12-17): pcs status and crm_mon output can
    carry error/warning lines while the cluster runs (crm_mon start-up
    warnings, resource errors). The generic 'error:' check ran before
    the positive markers and reported a healthy capture as 'cluster
    NOT running', so discovery warned about incomplete data for a
    cluster that was up when captured."""
    disc = _Discovery()

    noisy_pcs = _probe_tree(
        tmp_path,
        "n-1",
        {
            "sos_commands/pacemaker/pcs_status": (
                "Cluster name: s4h\n"
                "  * ERROR: cluster connection re-established after warning\n"
                "2 nodes configured\n"
            )
        },
    )
    assert disc.was_cluster_running_in_sosreport(noisy_pcs) == (
        True,
        "pcs status shows cluster was running",
    )

    noisy_crm = _probe_tree(
        tmp_path,
        "n-2",
        {
            "sos_commands/pacemaker/crm_mon_-1": (
                "2 nodes configured\n"
                "  error: cluster is in maintenance mode\n"
                "Online: [ hana-03 hana-04 ]\n"
            )
        },
    )
    assert disc.was_cluster_running_in_sosreport(noisy_crm) == (
        True,
        "crm_mon shows cluster was running",
    )


def test_get_cluster_name_from_sosreport_sources(tmp_path):
    disc = _Discovery()

    via_corosync = _probe_tree(
        tmp_path, "c-1", {"etc/corosync/corosync.conf": "totem {\n cluster_name: s4h-cluster\n}"}
    )
    assert disc.get_cluster_name_from_sosreport(via_corosync) == "s4h-cluster"

    via_pcs = _probe_tree(
        tmp_path, "c-2", {"sos_commands/pacemaker/pcs_status": "Cluster name: pc-cluster"}
    )
    assert disc.get_cluster_name_from_sosreport(via_pcs) == "pc-cluster"

    via_crm = _probe_tree(
        tmp_path, "c-3", {"sos_commands/pacemaker/crm_mon_-1": "Cluster s4hc status\n"}
    )
    assert disc.get_cluster_name_from_sosreport(via_crm) == "s4hc"

    assert disc.get_cluster_name_from_sosreport(str(_make_tree(tmp_path, "c-4"))) is None


def test_get_cluster_nodes_from_sosreport(tmp_path):
    disc = _Discovery()

    with_names = _probe_tree(
        tmp_path,
        "n-1",
        {"etc/corosync/corosync.conf": _corosync_conf("cl", ["hana-03", "hana-04"])},
    )
    assert disc.get_cluster_nodes_from_sosreport(with_names) == ["hana-03", "hana-04"]

    conf = "nodelist {\n  ring0_addr: 10.0.0.3\n  ring0_addr: 10.0.0.4\n}\n"
    with_rings = _probe_tree(tmp_path, "n-2", {"etc/corosync/corosync.conf": conf})
    assert disc.get_cluster_nodes_from_sosreport(with_rings) == ["10.0.0.3", "10.0.0.4"]

    assert disc.get_cluster_nodes_from_sosreport(str(_make_tree(tmp_path, "n-3"))) == []


# --------------------------------------------------------------------------
# Hostname aliases
# --------------------------------------------------------------------------


def test_get_sosreport_hostname_aliases(tmp_path):
    sos = _probe_tree(
        tmp_path,
        "a-1",
        {
            "sos_commands/networking/ip_-o_addr": (
                "2: eth0    inet 10.0.0.3/24 brd ...\n2: eth0    inet 127.0.0.1/8 scope host lo\n"
            ),
            "etc/hosts": ("10.0.0.3 hana-03 hana-03.example.com alias03\n10.0.0.9 otherhost\n"),
        },
    )
    disc = _Discovery()
    aliases = disc._get_sosreport_hostname_aliases(sos)
    assert aliases == {"hana-03", "alias03"}  # 'otherhost' not our IP; loopback skipped


def test_resolve_sosreport_aliases(tmp_path, caplog):
    """A corosync node name that differs from etc/hostname resolves via
    /etc/hosts, with the resolution logged as a debug record."""
    sos = _probe_tree(
        tmp_path,
        "a-1",
        {
            "sos_commands/networking/ip_-o_addr": "2: eth0    inet 10.0.0.3/24\n",
            "etc/hosts": "10.0.0.3 hana-03 aws-instance-999\n",
        },
    )
    disc = _Discovery(debug=True)
    with caplog.at_level("DEBUG"):
        resolved = disc._resolve_sosreport_aliases({"hana-03": sos}, {"aws-instance-999"})

    assert resolved == {"aws-instance-999": sos}
    assert any("aws-instance-999" in rec.message for rec in caplog.records)


# --------------------------------------------------------------------------
# extract_cluster_config_from_cib (file-based parsing)
# --------------------------------------------------------------------------

# Real pcs config shape (Attribute set headers + one attribute per line),
# as sos_commands/pacemaker/pcs_config captures it
PCS_CONFIG = """Cluster Properties:
  Properties: cluster-recheck-interval=60s
Resource: vip_RH1_00 (class=ocf provider=heartbeat type=IPaddr2)
  Attributes: vip_RH1_00-instance_attributes
    ip=10.1.1.5
    cidr_netmask=24
  Operations:
    monitor: vip_RH1_00-monitor-interval-10s
      interval=10s timeout=20s
Resource: vip2_RH1_00 (class=ocf provider=heartbeat type=IPaddr2)
  Attributes: vip2_RH1_00-instance_attributes
    ip=10.1.1.6
    cidr_netmask=24
Resource: rsc_SAPHana_RH1 (class=ocf provider=heartbeat type=SAPHana)
  Attributes: rsc_SAPHana_RH1-instance_attributes
    SID=RH1
    InstanceNumber=00
Resource: fence_sbd (class=stonith type=fence_sbd)
  Attributes: fence_sbd-instance_attributes
    pcmk_host_map=hana-03:0;hana-04:1
"""

SR_SHOWATTR = """Global: sync_state:sync
  Host             srmode:sync
  Host             op_mode:logreplay
"""

SR_SCRIPT = """0 Host/hana-03/site="DC1"
0 Host/hana-04/site="DC2"
"""


def _config_tree(tmp_path, name):
    return _probe_tree(
        tmp_path,
        name,
        {
            "sos_commands/pacemaker/pcs_config": PCS_CONFIG,
            "etc/corosync/corosync.conf": _corosync_conf("s4h-cluster", ["hana-03", "hana-04"]),
            "etc/redhat-release": "Red Hat Enterprise Linux release 9.4 (Plow)",
            "installed-rpms": "pacemaker-2.1.7-5.el9.x86_64\n",
        },
    )


def test_extract_cluster_config_from_files(tmp_path):
    disc = _Discovery()
    sos = _config_tree(tmp_path, "cfg-1")

    config = disc.extract_cluster_config_from_cib(sos)

    assert config["virtual_ip"] == "10.1.1.5"
    assert config["vip_resource"] == "vip_RH1_00"
    assert config["secondary_vip"] == "10.1.1.6"
    assert config["secondary_vip_resource"] == "vip2_RH1_00"
    assert config["sid"] == "RH1"
    assert config["instance_number"] == "00"
    assert config["stonith_device"] == "fence_sbd"
    assert config["stonith_params"]["pcmk_host_map"] == "hana-03:0;hana-04:1"
    assert config["node1_hostname"] == "hana-03"
    assert config["node1_ip"] == "10.0.0.1"
    assert config["rhel_version"] == "RHEL 9.4"
    assert config["pacemaker_version"] == "2.1.7"


def test_extract_cluster_config_replication_and_sites(tmp_path):
    disc = _Discovery()
    sos = _probe_tree(
        tmp_path,
        "cfg-2",
        {
            "sos_commands/sos_extras/sap_hana_ha/SAPHanaSR-showAttr": SR_SHOWATTR,
            "sos_commands/sos_extras/sap_hana_ha/SAPHanaSR-showAttr_--format_script": SR_SCRIPT,
        },
    )

    config = disc.extract_cluster_config_from_cib(str(sos))

    assert config["replication_mode"] == "sync"
    assert config["operation_mode"] == "logreplay"
    assert config["sites"] == ["DC1", "DC2"]
    assert config["site1_name"] == "DC1"
    assert config["site2_name"] == "DC2"


def test_extract_cluster_config_sites_from_cib_fallback(tmp_path):
    """No showAttr output at all -> sites come from the crm_report cib.xml."""
    disc = _Discovery()
    sos = str(_make_tree(tmp_path, "cfg-3"))
    cib = Path(sos) / "sos_commands" / "pacemaker" / "crm_report" / "node1"
    cib.mkdir(parents=True)
    (cib / "cib.xml").write_text(
        '<nvpair name="hana_RH1_site" value="DC1"/>\n<nvpair name="hana_RH1_site" value="DC2"/>\n'
    )

    config = disc.extract_cluster_config_from_cib(sos)
    assert config["sites"] == ["DC1", "DC2"]


def test_extract_cluster_config_with_cibparser(tmp_path, monkeypatch):
    disc = _Discovery()

    class FakeParser:
        @staticmethod
        def from_sosreport(path):
            return FakeParser()

        def is_available(self):
            return True

        def get_resource_config(self):
            return {
                "success": True,
                "sap_hana": {
                    "rsc_SAPHanaTopology_RH1": {"_agent_type": "SAPHanaTopology"},
                    "msl_SAPHana_RH1_HDB00": {
                        "_agent_type": "SAPHana",
                        "SID": "RH1",
                        "InstanceNumber": "00",
                        "clone-max": "2",
                        "AUTOMATED_REGISTER": "true",
                        "PREFER_SITE_TAKEOVER": "false",
                        "DUPLICATE_PRIMARY_TIMEOUT": "7200",
                    },
                },
            }

        def get_stonith(self):
            return {"enabled": True, "devices": ["fence_sbd"]}

    monkeypatch.setattr(cib_parser_mod, "CIBParser", FakeParser)
    config = disc.extract_cluster_config_from_cib(str(_make_tree(tmp_path, "cfg-4")))

    assert config["topology_resource"] == "rsc_SAPHanaTopology_RH1"
    assert config["resource_name"] == "msl_SAPHana_RH1_HDB00"
    assert config["resource_type"] == "SAPHana"
    assert config["sid"] == "RH1"
    assert config["instance_number"] == "00"
    assert config["clone_max"] == 2
    assert config["automated_register"] is True
    assert config["prefer_site_takeover"] is False
    assert config["duplicate_primary_timeout"] == 7200
    assert config["stonith_enabled"] is True
    assert config["stonith_device"] == "fence_sbd"


def test_extract_cluster_config_local_mode(tmp_path, monkeypatch):
    """sosreport_path=None: live cib.xml via CIBParser, no file parsing."""

    class FakeParser:
        @staticmethod
        def from_live_system():
            return FakeParser()

        def is_available(self):
            return True

        def get_resource_config(self):
            return {"success": False}

        def get_stonith(self):
            return {}

    monkeypatch.setattr(cib_parser_mod, "CIBParser", FakeParser)
    config = _Discovery().extract_cluster_config_from_cib(None)
    assert config == {}

    # Local mode without any reachable cib.xml returns empty config too
    monkeypatch.setattr(cib_parser_mod, "CIBParser", None)  # parser import fails
    config = _Discovery().extract_cluster_config_from_cib(None)
    assert config == {}


def test_extract_cluster_config_silent_on_garbage(tmp_path):
    """Unparsable/partial sosreport trees return what they can, no crash."""
    disc = _Discovery()
    sos = str(_make_tree(tmp_path, "cfg-5"))
    (Path(sos) / "etc" / "redhat-release").write_text("Not a RHEL system")

    config = disc.extract_cluster_config_from_cib(sos)
    assert config == {}


# --------------------------------------------------------------------------
# Cluster membership across sosreports
# --------------------------------------------------------------------------


def test_discover_cluster_from_sosreports(tmp_path, capsys):
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _Discovery()
    sos_by_name = _probe_tree(
        tmp_path,
        "m-1",
        {"etc/corosync/corosync.conf": _corosync_conf("s4h-cluster", ["hana-03", "hana-04"])},
    )
    sos_by_fqdn = _probe_tree(tmp_path, "m-2", {}, hostname="hana-04.example.com")

    disc.config.nodes["hana-03"] = {"sosreport_path": str(sos_by_name)}
    available = {"hana-03": str(sos_by_name), "hana-04.example.com": str(sos_by_fqdn)}

    discovered = disc._discover_cluster_from_sosreports(available)

    # 'hana-04' resolved to the FQDN-named sosreport via partial matching
    assert discovered["hana-04"] == str(sos_by_fqdn)
    # entries are keyed by the cluster_id (multi-cluster work
    # instruction 2026-12-17), derived from name + configured nodelist
    cid = cluster_id_for("s4h-cluster", ["hana-03", "hana-04"])
    assert disc.config.clusters[cid]["nodes"] == ["hana-03", "hana-04"]
    assert disc.config.clusters[cid]["cluster_name"] == "s4h-cluster"
    assert "[CLUSTER] Detected cluster name: s4h-cluster" in capsys.readouterr().out


def test_discover_sosreports_with_clusters_grouping(tmp_path):
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _Discovery(str(tmp_path))
    _make_tree(tmp_path, "sosreport-a-1", hostname="hana-03")
    _make_tree(tmp_path, "sosreport-b-1", hostname="hana-04")
    corosync_dir = tmp_path / "sosreport-a-1" / "etc" / "corosync"
    corosync_dir.mkdir(parents=True, exist_ok=True)
    (corosync_dir / "corosync.conf").write_text("totem {\n cluster_name: cluster-one\n}\n")

    clusters = disc.discover_sosreports_with_clusters()

    # keyed by cluster_id; the ID hashes name + configured membership
    # (no nodelist here, so the archive hostname is the member base)
    cid = cluster_id_for("cluster-one", ["hana-03"])
    assert clusters[cid]["cluster_name"] == "cluster-one"
    assert clusters[cid]["nodes"] == {"hana-03": str(tmp_path / "sosreport-a-1")}
    # hana-04 has no cluster info -> unknown bucket (its ID hashes the
    # unassigned archive hostname)
    unknown_id = cluster_id_for("(unknown)", ["hana-04"])
    assert clusters[unknown_id]["cluster_name"] == "(unknown)"
    assert clusters[unknown_id]["nodes"] == {"hana-04": str(tmp_path / "sosreport-b-1")}


def test_discover_sosreports_with_clusters_no_reports(tmp_path):
    assert _Discovery(str(tmp_path)).discover_sosreports_with_clusters() == {}


# --------------------------------------------------------------------------
# prompt_cluster_selection
# --------------------------------------------------------------------------


def test_prompt_cluster_selection_single_or_empty():
    disc = _Discovery()
    assert disc.prompt_cluster_selection({}) is None
    only = {"cl": {"nodes": {"n1": "/p"}}}
    assert disc.prompt_cluster_selection(only) == "cl"


def test_prompt_cluster_selection_choices(tmp_path, monkeypatch):
    disc = _Discovery()
    clusters = {
        "cl-one": {"nodes": {"n1": "/p1"}},
        "cl-two": {"nodes": {"n2": "/p2"}},
    }

    def fake_input(answer):
        return lambda: answer

    import builtins

    monkeypatch.setattr(builtins, "input", fake_input("2"))
    assert disc.prompt_cluster_selection(clusters) == "cl-two"

    monkeypatch.setattr(builtins, "input", fake_input("q"))
    assert disc.prompt_cluster_selection(clusters) is None

    # Invalid first, then valid
    answers = iter(["99", "1"])
    monkeypatch.setattr(builtins, "input", lambda: next(answers))
    assert disc.prompt_cluster_selection(clusters) == "cl-one"

    # 'a' (analyze all) no longer exists (multi-cluster work
    # instruction 2026-12-17: single-cluster by design) - it is an
    # invalid choice, the prompt keeps asking
    answers = iter(["a", "1"])
    monkeypatch.setattr(builtins, "input", lambda: next(answers))
    assert disc.prompt_cluster_selection(clusters) == "cl-one"


def test_prompt_cluster_selection_lists_cluster_ids(monkeypatch, capsys):
    """The selection list shows cluster_name AND cluster_id per entry
    (multi-cluster work instruction 2026-12-17)."""
    disc = _Discovery()
    clusters = {
        "prod-1a2b3c4d": {
            "cluster_name": "prod",
            "cluster_id": "prod-1a2b3c4d",
            "nodes": {"n1": "/p1"},
        },
        "prod-9f8e7d6c": {
            "cluster_name": "prod",
            "cluster_id": "prod-9f8e7d6c",
            "nodes": {"n2": "/p2"},
        },
    }

    import builtins

    monkeypatch.setattr(builtins, "input", lambda: "1")
    assert disc.prompt_cluster_selection(clusters) == "prod-1a2b3c4d"
    out = capsys.readouterr().out
    assert "cluster_id: prod-1a2b3c4d" in out
    assert "cluster_id: prod-9f8e7d6c" in out
    assert "Analyze all" not in out

    # Enter selects the default (derived from CLI hosts); there is NO
    # timeout auto-select anymore - an idle prompt simply waits
    monkeypatch.setattr(builtins, "input", lambda: "")
    assert disc.prompt_cluster_selection(clusters, default_cluster="prod-9f8e7d6c") == (
        "prod-9f8e7d6c"
    )


def test_extract_cluster_config_uses_the_shared_vip_classification(tmp_path):
    """M1.3 (five-pillar review): the VIP classification drifted between
    this path and ConfigExtractor. Real clusters name their primary VIP
    rsc_vip_<SID>_<INST>_primary - the legacy regex here required the
    name to START with 'vip' and produced no virtual_ip at all."""
    disc = _Discovery()
    sos = _probe_tree(
        tmp_path,
        "cfg-vip",
        {
            "sos_commands/pacemaker/pcs_config": (
                "Resource: rsc_vip_S4D_HDB00_primary (class=ocf provider=heartbeat"
                " type=IPaddr2)\n"
                "  Attributes: rsc_vip_S4D_HDB00_primary-instance_attributes\n"
                "    ip=192.168.5.56\n"
            ),
            "etc/corosync/corosync.conf": _corosync_conf("clu", ["hana-03"]),
        },
    )
    config = disc.extract_cluster_config_from_cib(sos)
    assert config["virtual_ip"] == "192.168.5.56"
    assert config["vip_resource"] == "rsc_vip_S4D_HDB00_primary"
