#!/usr/bin/env python3
"""Unit tests for lib/node_hardware.py parsers and collectors.

Test data is verbatim output from the hana2_cluster example cluster
(node hana-03, RHEL 9.6 KubeVirt VM) and the s4_doc_clus SOSreport.
"""



from tool.sap_cluster_checks.lib.node_hardware import (  # noqa: E402
    build_hardware_info,
    collect_from_sosreport,
    collect_via_ssh,
    kib_to_gib,
    parse_lscpu,
    parse_meminfo_total_kib,
)

# Verbatim lscpu summary from hana-03 (note: field order differs from
# lscpu's default - the parser must not depend on order)
HANA03_LSCPU = """CPU(s):                                  4
Thread(s) per core:                      1
Core(s) per socket:                      4
Socket(s):                               1
"""

HANA03_MEMINFO = "MemTotal:       131357616 kB\n"


def test_parse_lscpu_real_output():
    result = parse_lscpu(HANA03_LSCPU)
    assert result == {
        "cpus": 4,
        "sockets": 1,
        "cores_per_socket": 4,
        "threads_per_core": 1,
    }


def test_parse_lscpu_full_output_ignores_extra_lines():
    full = """Architecture:        x86_64
CPU op-mode(s):      32-bit, 64-bit
Byte Order:          Little Endian
CPU(s):              8
On-line CPU(s) list: 0-7
Thread(s) per core:  2
Core(s) per socket:  4
Socket(s):           1
NUMA node(s):        1
Model name:          x86_64 KVM
"""
    result = parse_lscpu(full)
    assert result == {
        "cpus": 8,
        "sockets": 1,
        "cores_per_socket": 4,
        "threads_per_core": 2,
    }


def test_parse_lscpu_missing_cpu_count_returns_none():
    assert parse_lscpu("Socket(s): 1\n") is None
    assert parse_lscpu("") is None


def test_parse_meminfo():
    assert parse_meminfo_total_kib(HANA03_MEMINFO) == 131357616
    assert parse_meminfo_total_kib("MemFree: 123 kB\n") is None


def test_kib_to_gib():
    assert kib_to_gib(131357616) == 125.3
    assert kib_to_gib(1024 * 1024) == 1.0


def test_build_hardware_info():
    result = build_hardware_info(HANA03_LSCPU, HANA03_MEMINFO)
    assert result == {
        "cpus": 4,
        "sockets": 1,
        "cores_per_socket": 4,
        "threads_per_core": 1,
        "ram_gib": 125.3,
    }
    # Neither source yields data
    assert build_hardware_info("", "") is None


def test_collect_via_ssh_with_real_format():
    captured = {}

    def fake_ssh(cmd):
        captured[cmd] = True
        if cmd.startswith("lscpu"):
            return HANA03_LSCPU
        return HANA03_MEMINFO

    result = collect_via_ssh(fake_ssh)
    assert result["cpus"] == 4
    assert result["ram_gib"] == 125.3


def test_collect_via_ssh_failure_returns_none():
    assert collect_via_ssh(lambda cmd: "") is None


def test_collect_from_sosreport_missing_dir(tmp_path):
    assert collect_from_sosreport(tmp_path) is None


def test_collect_from_sosreport_real_layout(tmp_path):
    # SOSreport layout per the RHEL inspection guide
    (tmp_path / "sos_commands/processor").mkdir(parents=True)
    (tmp_path / "proc").mkdir()
    (tmp_path / "sos_commands/processor/lscpu").write_text(HANA03_LSCPU)
    (tmp_path / "proc/meminfo").write_text(HANA03_MEMINFO)
    result = collect_from_sosreport(tmp_path)
    assert result == {
        "cpus": 4,
        "sockets": 1,
        "cores_per_socket": 4,
        "threads_per_core": 1,
        "ram_gib": 125.3,
    }


# --- primary IP parsing (TSC extension) ---


def test_parse_primary_ip_first_ipv4():
    from tool.sap_cluster_checks.lib.node_hardware import parse_primary_ip

    assert parse_primary_ip("192.168.100.101 10.0.0.5 fe80::1\n") == "192.168.100.101"


def test_parse_primary_ip_skips_ipv6_and_garbage():
    from tool.sap_cluster_checks.lib.node_hardware import parse_primary_ip

    assert parse_primary_ip("fe80::1 not-an-ip") is None
    assert parse_primary_ip("") is None
    assert parse_primary_ip(None) is None


def test_collect_via_ssh_includes_ip():
    from tool.sap_cluster_checks.lib.node_hardware import collect_via_ssh

    def ssh_cmd(cmd):
        if "lscpu" in cmd:
            return "CPU(s):              8\nSocket(s):           1\n"
        if "MemTotal" in cmd:
            return "MemTotal:       16100000 kB\n"
        if "hostname -I" in cmd:
            return "192.168.100.101 "
        return ""

    hardware = collect_via_ssh(ssh_cmd)
    assert hardware["ip"] == "192.168.100.101"
    assert hardware["cpus"] == 8
    assert hardware["ram_gib"] == 15.4
