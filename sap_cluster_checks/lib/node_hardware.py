#!/usr/bin/env python3
"""Node hardware (CPU count, installed RAM) collection and parsing.

Sources follow the RHEL CPU/RAM inspection conventions:
- Live systems: lscpu and /proc/meminfo (no root privileges required)
- SOSreports: sos_commands/processor/lscpu and proc/meminfo

The parsers are pure functions so they can be unit tested without a
cluster; the collectors glue them to a data source.
"""

import logging
import re
from pathlib import Path
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

# lscpu summary lines we parse, by label
_LSCPU_FIELDS = {
    "cpus": r"^CPU\(s\):\s*(\d+)",
    "sockets": r"^Socket\(s\):\s*(\d+)",
    "cores_per_socket": r"^Core\(s\) per socket:\s*(\d+)",
    "threads_per_core": r"^Thread\(s\) per core:\s*(\d+)",
}

KIB_PER_GIB = 1024 * 1024


def parse_lscpu(text: str) -> Optional[Dict[str, int]]:
    """Parse lscpu summary output into CPU topology numbers.

    Accepts full lscpu output or a grep-filtered subset; field order does
    not matter. Returns None if the total CPU count cannot be determined,
    otherwise a dict with cpus, sockets, cores_per_socket, threads_per_core
    (missing labels are omitted).
    """
    if not text:
        return None

    result = {}
    for line in text.splitlines():
        for key, pattern in _LSCPU_FIELDS.items():
            if key not in result and re.match(pattern, line.strip()):
                result[key] = int(re.match(pattern, line.strip()).group(1))

    if "cpus" not in result:
        return None
    return result


def parse_meminfo_total_kib(text: str) -> Optional[int]:
    """Extract MemTotal (KiB) from /proc/meminfo content. None if absent."""
    if not text:
        return None
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", text, re.MULTILINE)
    return int(match.group(1)) if match else None


def kib_to_gib(kib: int) -> float:
    """Convert KiB to GiB, rounded to one decimal place."""
    return round(kib / KIB_PER_GIB, 1)


def build_hardware_info(lscpu_text: str, meminfo_text: str) -> Optional[Dict]:
    """Combine parsed lscpu and meminfo into the node hardware dict.

    Returns None if neither source yields data, otherwise:
    {cpus, sockets, cores_per_socket, threads_per_core, ram_gib}
    (CPU fields only when parsed, ram_gib only when MemTotal found).
    """
    hardware = {}
    cpu = parse_lscpu(lscpu_text)
    if cpu:
        hardware.update(cpu)
    total_kib = parse_meminfo_total_kib(meminfo_text)
    if total_kib:
        hardware["ram_gib"] = kib_to_gib(total_kib)
    return hardware or None


def collect_from_sosreport(sos_path) -> Optional[Dict]:
    """Read node hardware from an extracted SOSreport directory.

    Uses sos_commands/processor/lscpu and proc/meminfo (see the RHEL CPU
    and RAM inspection guide). Returns None when neither file exists.
    """
    sos_path = Path(sos_path)
    lscpu_file = sos_path / "sos_commands/processor/lscpu"
    meminfo_file = sos_path / "proc/meminfo"

    lscpu_text = meminfo_text = ""
    try:
        if lscpu_file.is_file():
            lscpu_text = lscpu_file.read_text(errors="replace")
        if meminfo_file.is_file():
            meminfo_text = meminfo_file.read_text(errors="replace")
    except OSError as e:  # noqa: BLE001 - E1-Rest: visible below
        logger.debug("hardware file read failed: %s", e)
        return None

    return build_hardware_info(lscpu_text, meminfo_text)


def parse_primary_ip(hostname_i_output: str) -> Optional[str]:
    """Extract the primary IPv4 from 'hostname -I' output (first address)."""
    if not hostname_i_output:
        return None
    for token in hostname_i_output.split():
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", token):
            return token
    return None


def collect_via_ssh(ssh_cmd: Callable[[str], str]) -> Optional[Dict]:
    """Collect node hardware on a live system through an SSH command runner.

    ssh_cmd runs a command on the target node and returns its stdout
    (empty string on failure). Uses lscpu and /proc/meminfo - both work
    without root privileges. Also collects the node's primary IP from
    'hostname -I' (first IPv4 address).
    """
    lscpu_text = ssh_cmd(
        "lscpu 2>/dev/null | grep -E "
        "'^(CPU\\(s\\)|Socket\\(s\\)|Core\\(s\\) per socket|Thread\\(s\\) per core):'"
    )
    meminfo_text = ssh_cmd("grep MemTotal /proc/meminfo 2>/dev/null")
    hardware = build_hardware_info(lscpu_text, meminfo_text)
    ip = parse_primary_ip(ssh_cmd("hostname -I 2>/dev/null"))
    if ip:
        if hardware is None:
            hardware = {}
        hardware["ip"] = ip
    return hardware
