"""Unit tests for access/ssh_discovery.py (SSH/Ansible discovery mixin).

All SSH/local/Ansible execution is faked via monkeypatch - no live
cluster or network is touched (same replay philosophy as ssh_replay.py).
Covers the discovery branches that the scale-out replay corpus does not
reach: Ansible inventory fallbacks, service-state triage, static
corosync.conf parsing, stopped-cluster cib.xml extraction, and the
pcs-resource-config parse inside discover_hana_info.
"""

import subprocess
import types

import sap_cluster_checks.access.ssh_discovery as ssh_mod
import sap_cluster_checks.lib.cib_parser as _cib_parser_mod  # noqa: F401 (see below)
from sap_cluster_checks.access.discover_access import AccessDiscovery


def _discovery(tmp_path, **kwargs):
    return AccessDiscovery(config_dir=str(tmp_path), **kwargs)


def _fake_run_result(**kwargs):
    return types.SimpleNamespace(**kwargs)


def _script_run_ssh(monkeypatch, script, default=(True, "")):
    """script: list of (cmd substring, (success, output)) pairs; first match wins."""

    def fake_run_ssh(host, remote_cmd, **kwargs):
        for needle, result in script:
            if needle in remote_cmd:
                return result
        return default

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_run_ssh)


# --------------------------------------------------------------------------
# Ansible inventory discovery
# --------------------------------------------------------------------------


def test_discover_ansible_inventory_from_env(tmp_path, monkeypatch):
    inv = tmp_path / "inventory.yml"
    inv.write_text("all:\n")
    monkeypatch.setenv("ANSIBLE_INVENTORY", str(inv))

    disc = _discovery(tmp_path)
    assert disc.discover_ansible_inventory() == str(inv)
    assert disc.config.ansible_inventory_source == "environment"


def test_discover_ansible_inventory_from_cfg(tmp_path, monkeypatch):
    monkeypatch.delenv("ANSIBLE_INVENTORY", raising=False)
    inv = tmp_path / "hosts"
    inv.write_text("hana-03\n")
    cfg = tmp_path / "ansible.cfg"
    cfg.write_text(f"[defaults]\ninventory = {inv}\n")
    monkeypatch.setattr(AccessDiscovery, "ANSIBLE_CFG_LOCATIONS", [str(cfg)])

    disc = _discovery(tmp_path)
    assert disc.discover_ansible_inventory() == str(inv)
    assert disc.config.ansible_inventory_source == str(cfg)


def test_discover_ansible_inventory_from_default_location(tmp_path, monkeypatch):
    monkeypatch.delenv("ANSIBLE_INVENTORY", raising=False)
    # F12 (external audit 2026-12-16): without clearing the cfg locations
    # this test read the operator's real ~/.ansible.cfg and failed on
    # any machine whose cfg points to an existing inventory
    monkeypatch.setattr(AccessDiscovery, "ANSIBLE_CFG_LOCATIONS", [])
    default_inv = tmp_path / "default-hosts"
    default_inv.write_text("hana-03\n")

    disc = _discovery(tmp_path)
    monkeypatch.setattr(disc, "DEFAULT_ANSIBLE_INVENTORY", str(default_inv))

    assert disc.discover_ansible_inventory() == str(default_inv)
    assert disc.config.ansible_inventory_source == "default"


def test_discover_ansible_inventory_not_found(tmp_path, monkeypatch):
    monkeypatch.delenv("ANSIBLE_INVENTORY", raising=False)
    monkeypatch.setattr(AccessDiscovery, "ANSIBLE_CFG_LOCATIONS", [])
    disc = _discovery(tmp_path)
    monkeypatch.setattr(disc, "DEFAULT_ANSIBLE_INVENTORY", str(tmp_path / "missing"))

    assert disc.discover_ansible_inventory() is None


def test_discover_ansible_inventory_unreadable_cfg(tmp_path, monkeypatch):
    """A cfg location that exists but cannot be read must not crash discovery."""
    monkeypatch.delenv("ANSIBLE_INVENTORY", raising=False)
    # A directory passes os.path.exists but open() raises IsADirectoryError
    bad_cfg = tmp_path / "ansible.cfg"
    bad_cfg.mkdir()
    monkeypatch.setattr(AccessDiscovery, "ANSIBLE_CFG_LOCATIONS", [str(bad_cfg)])
    disc = _discovery(tmp_path)
    monkeypatch.setattr(disc, "DEFAULT_ANSIBLE_INVENTORY", str(tmp_path / "missing"))

    assert disc.discover_ansible_inventory() is None


def test_get_ansible_hosts_success(tmp_path, monkeypatch):
    inv_yaml = """
all:
  children:
    hana:
      hosts:
        node1:
          ansible_host: 10.0.0.1
          ansible_user: root
        node2:
"""
    monkeypatch.setattr(
        ssh_mod.executor, "run_ansible_inventory", lambda inv=None, timeout=60: (True, inv_yaml)
    )
    disc = _discovery(tmp_path)

    hosts = disc.get_ansible_hosts()
    assert hosts["node1"]["ansible_host"] == "10.0.0.1"
    assert hosts["node1"]["ansible_user"] == "root"
    assert hosts["node2"]["ansible_host"] == "node2"  # falls back to hostname


def test_get_ansible_hosts_malformed_yaml(tmp_path, monkeypatch):
    """yamllint-breaking inventory content resolves to no hosts, not a crash."""
    monkeypatch.setattr(
        ssh_mod.executor,
        "run_ansible_inventory",
        lambda inv=None, timeout=60: (False, "ERROR! unparseable"),
    )
    disc = _discovery(tmp_path)
    assert disc.get_ansible_hosts() == {}


def test_get_ansible_hosts_timeout_and_missing_binary(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)

    def raise_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="ansible-inventory", timeout=30)

    monkeypatch.setattr(ssh_mod.executor, "run_ansible_inventory", raise_timeout)
    assert disc.get_ansible_hosts() == {}

    def raise_not_found(*a, **kw):
        raise FileNotFoundError("ansible-inventory")

    monkeypatch.setattr(ssh_mod.executor, "run_ansible_inventory", raise_not_found)
    assert disc.get_ansible_hosts() == {}


def test_parse_ansible_inventory_rejects_non_dict(tmp_path):
    disc = _discovery(tmp_path)
    assert disc._parse_ansible_inventory("not-a-dict") == {}


# --------------------------------------------------------------------------
# Hosts file reading
# --------------------------------------------------------------------------


def test_get_hosts_from_file_skips_comments_and_columns(tmp_path):
    hosts_file = tmp_path / "hosts.txt"
    hosts_file.write_text("# comment\n\nhana-03 alias1\nhana-04\n")
    disc = _discovery(tmp_path, hosts_file=str(hosts_file))

    hosts = disc.get_hosts_from_file()
    assert hosts == ["hana-03", "hana-04"]
    assert disc.config.hosts_file == str(hosts_file)


def test_get_hosts_from_file_missing_file(tmp_path):
    disc = _discovery(tmp_path, hosts_file=str(tmp_path / "missing"))
    assert disc.get_hosts_from_file() == []


# --------------------------------------------------------------------------
# Local hostname and service triage
# --------------------------------------------------------------------------


def test_get_local_hostname_subprocess_and_socket_fallback(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        ssh_mod.executor, "run_local", lambda argv, timeout=None: (True, "hana-03\n")
    )
    assert disc.get_local_hostname() == "hana-03"

    def boom(*a, **kw):
        raise OSError("no hostname binary")

    monkeypatch.setattr(ssh_mod.executor, "run_local", boom)
    monkeypatch.setattr(ssh_mod.socket, "gethostname", lambda: "host.example.com")
    assert disc.get_local_hostname() == "host"


def test_check_cluster_services_running_local_states(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)

    def fake_shell(output):
        return lambda cmd, timeout=None: (True, output)

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell("active\nactive"))
    assert disc.check_cluster_services_running() == (True, True, "Cluster services running")

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell("inactive\ninactive"))
    assert disc.check_cluster_services_running() == (
        False,
        False,
        "Cluster is NOT running (pacemaker and corosync are stopped)",
    )

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell("inactive\nactive"))
    assert disc.check_cluster_services_running() == (False, True, "Pacemaker is NOT running")

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell("active\ninactive"))
    assert disc.check_cluster_services_running() == (True, False, "Corosync is NOT running")


def test_check_cluster_services_running_remote(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    _script_run_ssh(monkeypatch, [("systemctl is-active", (True, "active\nactive"))])
    assert disc.check_cluster_services_running("hana-03", "root")[:2] == (True, True)

    def boom(host, cmd, **kwargs):
        raise ConnectionRefusedError("no ssh")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", boom)
    # B1: undeterminable WITH the reason, not a cluster verdict
    assert disc.check_cluster_services_running("hana-03", "root") == (
        False,
        False,
        "Could not check service status on hana-03: no ssh",
    )


# --------------------------------------------------------------------------
# Static corosync.conf fallback
# --------------------------------------------------------------------------


def test_get_nodes_from_corosync_conf_remote(tmp_path, monkeypatch):
    conf = "nodelist {\n  node {\n    name: hana-03\n  }\n  node {\n    name: hana-04\n  }\n}\n"
    disc = _discovery(tmp_path)
    _script_run_ssh(monkeypatch, [("corosync.conf", (True, conf))])
    assert disc.get_nodes_from_corosync_conf("hana-03", "root") == ["hana-03", "hana-04"]

    # No name: entries -> fall back to ring0_addr
    conf_ring = "nodelist {\n  ring0_addr: 10.0.0.3\n  ring0_addr: 10.0.0.4\n}\n"
    _script_run_ssh(monkeypatch, [("corosync.conf", (True, conf_ring))])
    assert disc.get_nodes_from_corosync_conf("hana-03", "root") == ["10.0.0.3", "10.0.0.4"]

    # SSH refused, failed command, or empty file: no nodes, no crash
    _script_run_ssh(monkeypatch, [("corosync.conf", (False, ""))])
    assert disc.get_nodes_from_corosync_conf("hana-03", "root") == []


def test_get_nodes_from_corosync_conf_local_missing(tmp_path):
    disc = _discovery(tmp_path)
    # Workstation has no /etc/corosync/corosync.conf; if the test host
    # ever runs corosync the parse still proceeds - accept both shapes
    nodes = disc.get_nodes_from_corosync_conf()
    assert isinstance(nodes, list)
    assert all(isinstance(n, str) for n in nodes)


# --------------------------------------------------------------------------
# Machine IDs and access checks
# --------------------------------------------------------------------------


def test_get_machine_id_ssh_and_on_error(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    _script_run_ssh(monkeypatch, [("machine-id", (True, "abc123" * 5 + "x"))])
    assert disc.get_machine_id("hana-03", "root") == "abc123" * 5 + "x"

    def boom(host, cmd, **kwargs):
        raise TimeoutError("ssh timeout")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", boom)
    assert disc.get_machine_id("hana-03", "root") is None


def test_get_machine_id_sosreport(tmp_path):
    sos = tmp_path / "sos-hana-03"
    (sos / "etc").mkdir(parents=True)
    (sos / "etc" / "machine-id").write_text("0123456789abcdef0123456789abcdef\n")

    disc = _discovery(tmp_path)
    assert disc.get_machine_id_sosreport(str(sos)) == "0123456789abcdef0123456789abcdef"
    assert disc.get_machine_id_sosreport(str(tmp_path / "missing")) is None


def test_check_ssh_access_direct_and_via_ssh_config(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)

    # Port open, user-provided credentials work
    monkeypatch.setattr(disc, "_is_port_open", lambda host, port=22, timeout=2: True)
    _script_run_ssh(monkeypatch, [("echo ok", (True, "ok"))])
    assert disc.check_ssh_access("hana-03", "root") == (True, "root")

    # Port closed but ssh_config ProxyJump lets SSH through anyway
    monkeypatch.setattr(disc, "_is_port_open", lambda host, port=22, timeout=2: False)
    assert disc.check_ssh_access("hana-03", "root") == (True, "root")

    # No user reaches the host
    _script_run_ssh(monkeypatch, [("echo ok", (False, "Permission denied"))])
    assert disc.check_ssh_access("hana-03") == (False, None)

    def boom(host, cmd, **kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", boom)
    assert disc.check_ssh_access("hana-03") == (False, None)


def test_check_ssh_access_debug_log_not_truncated(tmp_path, monkeypatch, caplog):
    """--debug exists to see WHY access fails; the old [:60] cut hid
    the reason exactly when it was needed (user report, 2026-12-15)."""
    import logging as _logging

    disc = _discovery(tmp_path)
    reason = (
        "Permission denied (publickey,gssapi-keyex,gssapi-with-mic,password) "
        "AND THIS TAIL MUST SURVIVE THE LOG"
    )
    monkeypatch.setattr(disc, "_is_port_open", lambda host, port=22, timeout=2: True)
    _script_run_ssh(monkeypatch, [("echo ok", (False, reason))])

    with caplog.at_level(_logging.DEBUG, logger="sap_cluster_checks.access.ssh_discovery"):
        assert disc.check_ssh_access("hana-03") == (False, None)

    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert reason in joined, "the full failure reason must reach the debug log"


def test_check_ansible_access(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        ssh_mod.executor,
        "run_ansible",
        lambda host, cmd=None, timeout=15, module="shell", inventory=None: (
            True,
            "hana-03 | SUCCESS =>",
        ),
    )
    assert disc.check_ansible_access("hana-03") is True

    def boom(*a, **kw):
        raise FileNotFoundError("ansible")

    monkeypatch.setattr(ssh_mod.executor, "run_ansible", boom)
    assert disc.check_ansible_access("hana-03") is False


def test_check_node_access_ansible_fallback(tmp_path, monkeypatch):
    """SSH unreachable + Ansible working + no sosreport -> ansible preferred."""
    disc = _discovery(tmp_path)
    monkeypatch.setattr(disc, "check_ssh_access", lambda host, user=None: (False, None))
    monkeypatch.setattr(disc, "check_ansible_access", lambda host: True)
    monkeypatch.setattr(disc, "get_machine_id_ansible", lambda host: "ansible-machine-id")

    node = disc.check_node_access("hana-03", {"ansible_host": "hana-03", "ansible_user": "root"})

    assert node.ansible_reachable is True
    assert node.machine_id == "ansible-machine-id"
    assert node.preferred_method == "ansible"


# --------------------------------------------------------------------------
# Local cluster discovery (running and stopped clusters)
# --------------------------------------------------------------------------


def test_discover_cluster_nodes_local_running(tmp_path, monkeypatch):
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        disc,
        "check_cluster_services_running",
        lambda host=None, user=None: (True, True, "Cluster services running"),
    )

    def fake_shell(cmd, timeout=None):
        if cmd.startswith("crm_attribute"):
            return (True, "s4h-cluster")
        if cmd.startswith("crm_node"):
            return (True, "hana-03\nhana-04")
        return (False, "")

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell)

    cluster_name, nodes = disc.discover_cluster_nodes_local()

    assert cluster_name == "s4h-cluster"
    assert nodes == ["hana-03", "hana-04"]
    # entries are keyed by the cluster_id (multi-cluster work
    # instruction 2026-12-17); the name stays a display field
    cid = cluster_id_for("s4h-cluster", ["hana-03", "hana-04"])
    entry = disc.config.clusters[cid]
    assert entry["cluster_name"] == "s4h-cluster"
    assert entry["cluster_running"] is True


def test_discover_cluster_nodes_local_stopped_from_corosync_conf(tmp_path, monkeypatch):
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        disc,
        "check_cluster_services_running",
        lambda host=None, user=None: (False, False, "Cluster is NOT running"),
    )
    monkeypatch.setattr(
        disc, "get_nodes_from_corosync_conf", lambda host=None, user=None: ["hana-03", "hana-04"]
    )
    monkeypatch.setattr(
        disc,
        "extract_cluster_config_from_cib",
        lambda sosreport_path=None: {
            "sid": "RH1",
            "instance_number": "00",
            "virtual_ip": "10.1.1.5",
            "stonith_device": "fence_sbd",
        },
    )

    def fake_shell(cmd, timeout=None):
        if cmd.startswith("crm_attribute"):
            return (True, "s4h-cluster")
        return (False, "")  # cluster down: dynamic discovery commands fail

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell)

    cluster_name, nodes = disc.discover_cluster_nodes_local()

    assert cluster_name == "s4h-cluster"
    assert nodes == ["hana-03", "hana-04"]  # static corosync.conf fallback
    cid = cluster_id_for("s4h-cluster", ["hana-03", "hana-04"])
    assert disc.config.clusters[cid]["cluster_running"] is False
    assert disc.config.clusters[cid]["sid"] == "RH1"
    assert disc.config.clusters[cid]["stonith_device"] == "fence_sbd"


def test_discover_cluster_nodes_local_no_nodes_uses_localhost(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        disc,
        "check_cluster_services_running",
        lambda host=None, user=None: (False, False, "Cluster is NOT running"),
    )
    monkeypatch.setattr(disc, "get_nodes_from_corosync_conf", lambda host=None, user=None: [])
    monkeypatch.setattr(disc, "extract_cluster_config_from_cib", lambda sosreport_path=None: {})
    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", lambda cmd, timeout=None: (False, ""))
    monkeypatch.setattr(disc, "get_local_hostname", lambda: "hana-03")

    cluster_name, nodes = disc.discover_cluster_nodes_local()

    assert cluster_name is None  # cluster down, no name source
    assert nodes == ["hana-03"]  # localhost as the only node


# --------------------------------------------------------------------------
# Remote cluster discovery (SSH seed host)
# --------------------------------------------------------------------------


def test_discover_cluster_nodes_ssh_running(tmp_path, monkeypatch):
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _discovery(tmp_path)
    monkeypatch.setattr(
        disc, "discover_hana_info", lambda host, user=None, nodes=None: {"sid": "RH1"}
    )

    def fake_run_ssh(host, cmd, **kwargs):
        if "systemctl is-active" in cmd:
            return (True, "active\nactive")
        if "cluster-name" in cmd:
            return (True, "s4h-cluster")
        if cmd.startswith("crm_node"):
            return (True, "hana-03\nhana-04")
        return (False, "")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_run_ssh)

    cluster_name, nodes = disc.discover_cluster_nodes("hana-03")

    assert cluster_name == "s4h-cluster"
    assert nodes == ["hana-03", "hana-04"]
    cid = cluster_id_for("s4h-cluster", ["hana-03", "hana-04"])
    assert disc.config.clusters[cid]["sid"] == "RH1"
    assert disc.config.clusters[cid]["cluster_running"] is True


def test_discover_cluster_nodes_ssh_stopped_cib_extraction(tmp_path, monkeypatch):
    """Stopped cluster: scp the cib.xml and parse it locally for HANA info."""
    from sap_cluster_checks.access.cluster_id import cluster_id_for

    disc = _discovery(tmp_path)

    def fake_run_ssh(host, cmd, **kwargs):
        if "systemctl is-active" in cmd:
            return (True, "inactive\ninactive")
        if "cluster-name" in cmd:
            return (True, "s4h-cluster")
        return (False, "")  # crm_node/pcs down, corosync.conf unreadable

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_run_ssh)
    monkeypatch.setattr(ssh_mod.executor, "run_scp", lambda host, remote, local, **kw: (True, ""))
    monkeypatch.setattr(disc, "get_nodes_from_corosync_conf", lambda host=None, user=None: [])
    # NOTE: the function imports CIBParser lazily, so patch it on the
    # defining module before the call.
    #
    # C15 un-masking (Review Round 2): the fake previously encoded the
    # FLAT consumer form (sap_hana["sid"], sap_hana["attributes"], a
    # "vips" list) that the real CIBParser.get_resource_config has never
    # produced - the test passed while the real stopped-cluster seed-host
    # extraction silently returned nothing (tote Rechnung). The fake now
    # mirrors the real producer form (verified against a real TDC cib.xml
    # render): sap_hana keyed by resource name, entries carrying
    # _agent_type and raw key=value attributes, no vips key - so the
    # VIP assertions are gone too (the producer cannot deliver them).

    class FakeCIBParser:
        @staticmethod
        def from_file(path):
            return FakeCIBParser()

        def is_available(self):
            return True

        def get_resource_config(self):
            return {
                "success": True,
                "raw_output": "",
                "sap_hana": {
                    "msl_SAPHana_RH1_HDB00": {
                        "_agent_type": "SAPHana",
                        "SID": "RH1",
                        "InstanceNumber": "00",
                        "AUTOMATED_REGISTER": "true",
                        "PREFER_SITE_TAKEOVER": "false",
                        "DUPLICATE_PRIMARY_TIMEOUT": "7200",
                        "clone-max": "2",
                    },
                    "cln_SAPHanaTopology_RH1_HDB00": {
                        "_agent_type": "SAPHanaTopology",
                        "SID": "RH1",
                        "InstanceNumber": "00",
                        "clone-max": "2",
                    },
                },
            }

        def get_stonith(self):
            return {"devices": ["fence_sbd"]}

    monkeypatch.setattr(_cib_parser_mod, "CIBParser", FakeCIBParser)

    cluster_name, nodes = disc.discover_cluster_nodes("hana-03")

    assert cluster_name == "s4h-cluster"
    assert nodes == ["hana-03"]  # nothing discoverable: seed host only
    cid = cluster_id_for("s4h-cluster", ["hana-03"])
    data = disc.config.clusters[cid]
    assert data["cluster_running"] is False
    assert data["sid"] == "RH1", (
        "the seed-host CIB extraction must consume the real producer "
        "form (resource-keyed sap_hana with _agent_type and raw keys)"
    )
    assert data["instance_number"] == "00"
    assert data["resource_name"] == "msl_SAPHana_RH1_HDB00"
    assert data["resource_type"] == "SAPHana"
    assert data["topology_resource"] == "cln_SAPHanaTopology_RH1_HDB00"
    assert data["clone_max"] == 2
    assert data["automated_register"] is True
    assert data["prefer_site_takeover"] is False
    assert data["duplicate_primary_timeout"] == 7200
    assert data["stonith_device"] == "fence_sbd"


# --------------------------------------------------------------------------
# discover_hana_info: pcs resource config parsing
# --------------------------------------------------------------------------

# pcs resource config excerpt. Resource attributes appear as bare
# key=value lines - the format discover_hana_info parses with its
# leading-token (\S+)=(.+) match (prefixed "Attributes:" lines do NOT
# yield a leading-token match).
PCS_CONFIG = """ Resource: msl_SAPHana_RH1_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)
     SID=RH1
     InstanceNumber=00
 Resource: rsc_SAPHanaTopology_RH1_HDB00 (class=ocf provider=heartbeat type=SAPHanaTopology)
 Resource: rsc_ip_RH1_00 (class=ocf provider=heartbeat type=IPaddr2)
     ip=10.1.1.5
 Resource: rsc_ip_RH1_00_sec (class=ocf provider=heartbeat type=IPaddr2)
     ip=10.1.1.6
"""


def _hana_info_script(monkeypatch):
    """Fakes every run_ssh call discover_hana_info makes."""

    def fake_run_ssh(host, cmd, **kwargs):
        # The grep variants are remote pipelines; each returns already
        # filtered output, so they must be matched before the exact
        # plain "pcs resource config" query.
        if "AUTOMATED_REGISTER" in cmd:
            return (True, "true")
        if "migration-threshold" in cmd:
            return (True, "5000")
        if "PREFER_SITE_TAKEOVER" in cmd:
            return (True, "true")
        if "DUPLICATE_PRIMARY_TIMEOUT" in cmd:
            return (True, "7200")
        if cmd == "pcs resource config 2>/dev/null":
            return (True, PCS_CONFIG)
        if "hostname -f" in cmd:
            return (True, "node1.example.com")
        if "hostname -i" in cmd:
            return (True, "10.0.0.1")
        if "pcs stonith status" in cmd:
            # remote pipeline ends with awk '{print $2}': the name alone
            return (True, "fence_sbd")
        if "grep -oE 'stonith:" in cmd:
            # stonith type lookup, remote grep output
            return (True, "stonith:fence_sbd")
        if "pcs stonith config" in cmd:
            # fence parameter grep (ipaddr|login|passwd|ssl|pcmk_host), remote output
            return (True, "ipaddr=10.2.0.9\npasswd=secret")
        if "resource-stickiness" in cmd:
            return (True, "100")
        if "sync|syncmem|async" in cmd:
            return (True, "sync")
        if "logreplay|delta_datashipping" in cmd:
            return (True, "logreplay")
        if "/^global/" in cmd:
            return (True, "DC1 DC2")
        if "lscpu" in cmd or "meminfo" in cmd or "hostname -I" in cmd:
            return (True, "")  # hardware collection: no data
        return (True, "")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_run_ssh)


def test_discover_hana_info_full_parse(tmp_path, monkeypatch):
    disc = _discovery(tmp_path)
    _hana_info_script(monkeypatch)

    info = disc.discover_hana_info("hana-03", "root", ["hana-03", "hana-04"])

    assert info["resource_name"] == "msl_SAPHana_RH1_HDB00"
    assert info["resource_type"] == "SAPHanaController"
    assert info["topology_resource"] == "rsc_SAPHanaTopology_RH1_HDB00"
    assert info["sid"] == "RH1"
    assert info["instance_number"] == "00"
    assert info["virtual_ip"] == "10.1.1.5"
    assert info["vip_resource"] == "rsc_ip_RH1_00"
    assert info["secondary_vip"] == "10.1.1.6"
    assert info["secondary_read"] is True
    assert info["automated_register"] is True
    assert info["stonith_device"] == "fence_sbd"
    assert info["stonith_type"] == "fence_sbd"
    # never store fence credentials:
    assert "passwd" not in info.get("stonith_params", {})
    assert info["stonith_params"]["ipaddr"] == "10.2.0.9"
    assert info["resource_stickiness"] == 100
    assert info["migration_threshold"] == 5000
    assert info["replication_mode"] == "sync"
    assert info["operation_mode"] == "logreplay"
    assert info["sites"] == ["DC1", "DC2"]
    assert info["site1_name"] == "DC1"
    assert info["site2_name"] == "DC2"
    assert info["prefer_site_takeover"] is True
    assert info["duplicate_primary_timeout"] == 7200
    # Node identity for the ansible role parameters:
    assert info["node1_fqdn"] == "node1.example.com"
    assert info["node1_ip"] == "10.0.0.1"


# --------------------------------------------------------------------------
# Diagnostics go to logging, banners stay on stdout
# --------------------------------------------------------------------------


def test_discovery_failures_log_instead_of_printing(tmp_path, monkeypatch, caplog):
    """Operational failures emit logging records (visible on stderr),
    while the pretty discovery output stays on stdout."""
    disc = _discovery(tmp_path)

    monkeypatch.setattr(
        ssh_mod.executor,
        "run_ansible_inventory",
        lambda inv=None, timeout=60: (False, "ERROR! yaml"),
    )
    with caplog.at_level("WARNING", logger=ssh_mod.logger.name):
        assert disc.get_ansible_hosts() == {}
    assert any("ansible-inventory failed" in rec.message for rec in caplog.records)

    def boom(host, cmd, **kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", boom)
    caplog.clear()
    with caplog.at_level("WARNING", logger=ssh_mod.logger.name):
        assert disc.check_ssh_access("hana-03") == (False, None)
    # E1/T7 (review round 2): probe exceptions are never an ordinary
    # 'host down' and must be WARNING-visible
    assert any(
        "raised unexpectedly" in rec.message and "hana-03" in rec.message for rec in caplog.records
    )


def test_discover_hana_info_stonith_without_secondary_vip(tmp_path, monkeypatch):
    """Only one VIP -> no secondary_read; stonith absent -> no stonith keys."""
    pcs_only_hana = """ Resource: msl_SAPHana_RH1_HDB00 (class=ocf provider=heartbeat type=SAPHana)
     SID=RH1
     InstanceNumber=00
 Resource: rsc_ip_RH1_00 (class=ocf provider=heartbeat type=IPaddr2)
     ip=10.1.1.5
"""

    def fake_run_ssh(host, cmd, **kwargs):
        if cmd == "pcs resource config 2>/dev/null":
            return (True, pcs_only_hana)
        return (True, "")

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_run_ssh)
    disc = _discovery(tmp_path)

    info = disc.discover_hana_info("hana-03", "root")

    assert info["resource_type"] == "SAPHana"
    assert info["secondary_read"] is False
    assert "stonith_device" not in info
    assert "stonith_type" not in info
    assert "sites" not in info


class TestAnsibleGroupTracking:
    """C11 (Review Round 2): '--group <name>' compared against a
    'groups' key that the inventory parser never produced - the flag
    silently filtered out EVERY host unless the group was literally
    'all'. The parser now records each host's group chain (its nested
    groups plus implicit 'all')."""

    def _inventory(self):
        return {
            "all": {
                "hosts": {"jump": {"ansible_host": "192.168.1.99"}},
                "children": {
                    "hana": {
                        "hosts": {"hana-a": {}, "hana-b": {"ansible_user": "admin"}},
                        "children": {
                            "site1": {"hosts": {"hana-a": {}}},
                        },
                    },
                    "web": {"hosts": {"web-1": {}}},
                },
            }
        }

    def test_parser_records_group_membership(self, tmp_path):
        disc = _discovery(tmp_path)
        hosts = disc._parse_ansible_inventory(self._inventory())
        assert "hana" in hosts["hana-a"]["groups"], (
            "hosts under the hana group must carry that group - the "
            "--group filter needs membership data to work at all"
        )
        assert "site1" in hosts["hana-a"]["groups"], "nested child groups too"
        assert "all" in hosts["hana-a"]["groups"]
        assert "web" in hosts["web-1"]["groups"]
        # regression pins on the earlier keys
        assert hosts["hana-b"]["ansible_user"] == "admin"
        assert hosts["jump"]["ansible_host"] == "192.168.1.99"
        assert hosts["hana-a"]["ansible_host"] == "hana-a"  # fallback to hostname

    def test_host_without_group_key_does_not_match_specific_group(self):
        # negative: host info without groups (defense against old shape)
        from sap_cluster_checks.access.discover_access import filter_hosts_by_group

        hosts = {"old-style-host": {"ansible_host": "x"}}
        filtered = filter_hosts_by_group(hosts, "hana")
        assert filtered == {}, "a host with no group data cannot match"

    def test_group_filter_selects_members_only(self):
        from sap_cluster_checks.access.discover_access import filter_hosts_by_group

        hosts = {
            "hana-a": {"groups": ["all", "hana", "site1"]},
            "web-1": {"groups": ["all", "web"]},
        }
        assert set(filter_hosts_by_group(hosts, "hana")) == {"hana-a"}
        assert set(filter_hosts_by_group(hosts, "web")) == {"web-1"}
        assert set(filter_hosts_by_group(hosts, "all")) == {"hana-a", "web-1"}
        assert filter_hosts_by_group(hosts, "nonexistent") == {}


def test_check_cluster_services_running_remote_stopped_is_a_verdict(tmp_path, monkeypatch):
    """F6 (external audit 2026-12-16): systemctl is-active exits
    non-zero when NO unit is active, so the executor reported
    success=False and the B1 branch answered 'could not check' - the
    fully-stopped cluster landed in the undeterminable branch and
    'Cluster is NOT running' was unreachable. F-1 (re-review
    2026-12-17): the '|| true' answer made sudo denials exit 0 with
    empty output, so a RUNNING cluster read as 'NOT running'. The
    parse now decides: valid systemctl state lines are a verdict even
    on a non-zero exit, everything else is undeterminable."""
    disc = _discovery(tmp_path)
    captured = {}

    def fake_ssh(host, cmd, **kwargs):
        captured["cmd"] = cmd
        # realistic executor state: transport fine, systemctl exits 3
        return False, "inactive\ninactive"

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_ssh)
    assert disc.check_cluster_services_running("hana-03", "root") == (
        False,
        False,
        "Cluster is NOT running (pacemaker and corosync are stopped)",
    )
    assert "|| true" not in captured["cmd"], (
        "'|| true' swallows sudo denials into exit 0 with empty output - "
        "a running cluster then reads as 'NOT running' (C2-6)"
    )


def test_check_cluster_services_running_remote_sudo_denied_is_undeterminable(tmp_path, monkeypatch):
    """F-1: sudo denied behind the executor's 'sudo ' prefix writes its
    complaint to stderr and leaves stdout empty. With '|| true' that
    exited 0 and both services read 'inactive' - a running cluster got
    'Cluster is NOT running' plus start advice (a B1/F6-class wrong
    verdict through a new path)."""
    disc = _discovery(tmp_path)

    def fake_ssh(host, cmd, **kwargs):
        return True, ""

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_ssh)
    pm, cs, msg = disc.check_cluster_services_running("hana-03", "labuser")
    assert msg.startswith("Could not check service status on hana-03"), (
        "empty systemctl output must stay undeterminable, not 'NOT running'"
    )


def test_check_cluster_services_running_remote_transport_error_is_undeterminable(
    tmp_path, monkeypatch
):
    """F-1: a transport failure's error text (rc 255, stderr appended)
    is not systemctl output - no verdict about the cluster state."""
    disc = _discovery(tmp_path)

    def fake_ssh(host, cmd, **kwargs):
        return False, "ssh: connect to host hana-03 port 22: Connection timed out"

    monkeypatch.setattr(ssh_mod.executor, "run_ssh", fake_ssh)
    pm, cs, msg = disc.check_cluster_services_running("hana-03", "root")
    assert msg.startswith("Could not check service status on hana-03")
    assert "Connection timed out" in msg


def test_check_cluster_services_running_local_stopped_is_a_verdict(tmp_path, monkeypatch):
    """F6: the local branch carries the same verdict guarantee."""
    disc = _discovery(tmp_path)
    captured = {}

    def fake_shell(cmd, timeout=None):
        captured["cmd"] = cmd
        return False, "inactive\ninactive"

    monkeypatch.setattr(ssh_mod.executor, "run_local_shell", fake_shell)
    assert disc.check_cluster_services_running() == (
        False,
        False,
        "Cluster is NOT running (pacemaker and corosync are stopped)",
    )
    assert "|| true" not in captured["cmd"]


def test_parse_pcs_resource_config_reads_the_hana_clone_max():
    """F-4 follow-up (re-review 2026-12-17): --show-config needs the
    clone-max to apply THE landscape rule; the discovery parser dropped
    it (it lives in the Clone wrapper's meta block). Real recorded pcs
    output: hana2 = 2 (Scale-Up, ANGI controller), ndc scale-out = 4."""
    import json

    from ssh_replay import REPO_ROOT

    def pcs_output(corpus):
        path = REPO_ROOT / "tests" / "fixtures" / "ssh_replay" / f"{corpus}.jsonl"
        for line in path.read_text().splitlines():
            r = json.loads(line)
            if r.get("cmd", "").startswith("pcs resource config") and "Resource:" in r.get(
                "output", ""
            ):
                return r["output"]
        raise AssertionError(f"no pcs resource config in {corpus}")

    for corpus, expected in (("hana2_cluster", 2), ("ndc_scaleout_cluster", 4)):
        info = {}
        ssh_mod.SSHDiscoveryMixin._parse_pcs_resource_config(None, pcs_output(corpus), info)
        assert info["clone_max"] == expected, corpus
        assert info["resource_type"] == "SAPHanaController"
        assert info["sid"], "SID extraction unchanged"
        assert info["virtual_ip"], "VIP extraction unchanged"
