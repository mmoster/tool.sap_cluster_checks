"""
SAP Pacemaker Cluster Health Check - SOSreport Discovery

Mixin class providing SOSreport discovery, extraction, and cluster analysis
methods for AccessDiscovery.
"""

import logging
import hashlib
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from .archive_safety import run_sosreport_extraction
from .cluster_id import cluster_id_for, cluster_members
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)


def read_cluster_name_from_sosreport(sosreport_path: str) -> Optional[str]:
    """Cluster name of a sosreport: corosync.conf, then pcs status, then crm_mon.

    THE single implementation: the access discovery and the interactive
    startup (lib/interactive.py) both use it - the startup used to keep
    its own copy without the crm_mon fallback (review plan V3).
    """
    sos_path = Path(sosreport_path)

    # Try corosync.conf first
    corosync_conf = sos_path / "etc/corosync/corosync.conf"
    if corosync_conf.exists():
        try:
            content = corosync_conf.read_text()
            # Look for cluster_name: <name> in totem section
            match = re.search(r"cluster_name:\s*(\S+)", content)
            if match:
                return match.group(1)
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("corosync.conf cluster-name read failed: %s", e)
    # Try pcs status output
    pcs_status = sos_path / "sos_commands/pacemaker/pcs_status"
    if pcs_status.exists():
        try:
            content = pcs_status.read_text()
            match = re.search(r"Cluster name:\s*(\S+)", content)
            if match:
                return match.group(1)
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("pcs status cluster-name read failed: %s", e)
    # Try crm_mon output
    crm_mon = sos_path / "sos_commands/pacemaker/crm_mon_-1"
    if crm_mon.exists():
        try:
            content = crm_mon.read_text()
            # Some versions show cluster name in the header
            match = re.search(r"Cluster\s+(\S+)\s+status", content, re.IGNORECASE)
            if match:
                return match.group(1)
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("crm_mon cluster-name read failed: %s", e)
    return None


class SOSReportDiscoveryMixin:
    """Mixin providing SOSreport discovery methods for AccessDiscovery."""

    def _extract_sosreport(self, archive_path: str) -> tuple:
        """
        Extract a single SOSreport archive if not already extracted.
        Returns (success: bool, extracted_dir: str or error_msg: str)
        """
        archive_name = os.path.basename(archive_path)
        base_dir = os.path.dirname(archive_path)

        # Determine the expected directory name (remove .tar.xz, .tar.gz, etc.)
        dir_name = archive_name
        for ext in [".tar.xz", ".tar.gz", ".tar.bz2", ".tgz", ".txz", ".tar"]:
            if dir_name.endswith(ext):
                dir_name = dir_name[: -len(ext)]
                break

        expected_dir = os.path.join(base_dir, dir_name)

        # Check if already extracted
        if os.path.isdir(expected_dir):
            return (True, expected_dir)

        # Untrusted input: validation AND extraction go through the
        # single hardened entry (run_sosreport_extraction in
        # archive_safety) - validate before extracting, tar with
        # privilege-stripping flags. Never build a raw tar command here.
        # B6: atomic - a partial tree can no longer sit at expected_dir
        ok, message = run_sosreport_extraction(archive_path, base_dir, expected_dir=expected_dir)
        if not ok:
            return (False, message)

        try:
            # Find the extracted directory
            if os.path.isdir(expected_dir):
                return (True, expected_dir)
            # Sometimes the directory name differs slightly, look for it
            for item in os.listdir(base_dir):
                item_path = os.path.join(base_dir, item)
                if (
                    os.path.isdir(item_path)
                    and item.startswith("sosreport-")
                    and dir_name.startswith(item[:20])
                ):
                    return (True, item_path)
            # Extraction succeeded but produced nothing recognizable:
            # report what IS there instead of pretending success
            found = ", ".join(sorted(os.listdir(base_dir))[:5]) or "(empty)"
            return (
                False,
                f"Extraction produced no sosreport directory (expected {dir_name}); "
                f"entries in {base_dir}: {found}",
            )
        except Exception as e:
            return (False, str(e))

    def discover_sosreports(self) -> Dict[str, str]:
        """Discover SOSreport directories and map to hostnames."""
        sosreports = {}
        if not self.sosreport_dir or not os.path.exists(self.sosreport_dir):
            return sosreports

        print(f"\n=== Discovering SOSreports in {self.sosreport_dir} ===")
        self.config.sosreport_directory = self.sosreport_dir

        # First, find and extract any compressed SOSreports (multithreaded)
        archives = []
        archive_extensions = (".tar.xz", ".tar.gz", ".tar.bz2", ".tgz", ".txz", ".tar")
        for item in os.listdir(self.sosreport_dir):
            if item.startswith("sosreport-") and item.endswith(archive_extensions):
                archive_path = os.path.join(self.sosreport_dir, item)
                archives.append(archive_path)

        if archives:
            print(f"  Found {len(archives)} compressed sosreports, checking/extracting...")
            with ThreadPoolExecutor(max_workers=min(len(archives), 4)) as executor:
                futures = {
                    executor.submit(self._extract_sosreport, arch): arch for arch in archives
                }
                for future in as_completed(futures):
                    archive = futures[future]
                    archive_name = os.path.basename(archive)
                    try:
                        success, result = future.result()
                        if success:
                            print(f"    [OK] {archive_name}")
                        else:
                            print(f"    [FAIL] {archive_name}: {result}")
                    except Exception as e:
                        print(f"    [ERROR] {archive_name}: {e}")

        # Every archive directory as (hostname, path), one entry per
        # DIRECTORY. Multi-cluster work instruction (2026-12-17):
        # different clusters can share the cluster name AND the
        # hostnames, so the per-hostname map below must not be the only
        # view - discover_sosreports_with_clusters groups this list by
        # the corosync fingerprints instead.
        entries = []
        seen_paths = set()
        # Look for sosreport directories (pattern: sosreport-<hostname>-<id>)
        # and extracted trees carrying etc/hostname. Shared resolver
        # (review round 2, C24 / S4): /etc/hostname inside the archive
        # is authoritative, filename and crm_report collector are
        # fallbacks, and every value passes the plausibility check
        for item in sorted(os.listdir(self.sosreport_dir)):
            item_path = os.path.join(self.sosreport_dir, item)
            if not os.path.isdir(item_path) or item_path in seen_paths:
                continue
            if not (
                item.startswith("sosreport-")
                or os.path.exists(os.path.join(item_path, "etc/hostname"))
            ):
                continue
            hostname = self._resolve_sosreport_hostname(item_path, item)
            if hostname:
                seen_paths.add(item_path)
                entries.append((hostname, item_path))
                print(f"  Found: {hostname} -> {item}")
        self._last_sosreport_entries = entries

        for hostname, item_path in entries:
            if hostname in sosreports:
                # same hostname twice: a re-capture of one node, or a
                # same-named node of ANOTHER cluster - the cluster
                # grouping tells them apart by fingerprint; this flat
                # map keeps the first archive
                logger.info(
                    "two sosreports for hostname %s (%s, %s) - grouped by cluster fingerprint",
                    hostname,
                    os.path.basename(sosreports[hostname]),
                    os.path.basename(item_path),
                )
                continue
            sosreports[hostname] = item_path

        print(f"Found {len(entries)} SOSreports")

        # Check for extended SAP HANA HA data and suggest configuration if missing
        if sosreports:
            self._check_sosreport_extended_data(sosreports)

        return sosreports

    def _resolve_sosreport_hostname(self, item_path: str, dirname: str) -> Optional[str]:
        """Authoritative hostname for a sosreport directory.

        THE single resolver behind discover_sosreports AND
        scan_sosreports_recursive (review round 2, C24): the recursive
        scanner kept the old parts[1] split that discover_sosreports had
        explicitly fixed and invented phantom nodes for every hyphenated
        hostname ('sosreport-s4-hana-12-...' -> 's4').

        Order: /etc/hostname (authoritative), then the filename segment
        before the numeric case ID, then the crm_report collector config.
        Returns None when no source yields a name - callers must not
        invent an entry from the directory name alone.

        S4 (review round 2): every source is remote-controlled content
        (a compromised node writes its own /etc/hostname) - only
        plausible hostnames become config keys.
        """
        from ..executor import valid_hostname

        hostname = None
        hostname_file = os.path.join(item_path, "etc", "hostname")
        if os.path.exists(hostname_file):
            try:
                with open(hostname_file, "r", encoding="utf-8") as f:
                    candidate = f.read().strip().split(".")[0]
                    if valid_hostname(candidate):
                        hostname = candidate
                    elif candidate:
                        logger.warning(
                            "sosreport %s: implausible etc/hostname content %r ignored",
                            dirname,
                            candidate,
                        )
            except OSError as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("hostname source read failed: %s", e)
                hostname = None
        if not hostname:
            match = re.match(r"^sosreport-(.+?)-\d{5,}-", dirname)
            hostname = match.group(1) if match else None
            if hostname and not valid_hostname(hostname):
                hostname = None
        if not hostname:
            # sos 4.x + --label naming has no 5-digit case ID and cannot
            # split host from label in the filename; the crm_report
            # collector config names the collecting node
            hostname = self._hostname_from_crm_report(item_path)
        return hostname

    @staticmethod
    def _hostname_from_crm_report(item_path: str):
        """Extract the collecting node from a crm_report 'collector' file.

        sos 4.x archives collected with a minimal plugin set lack
        etc/hostname (no host plugin), and a --label in the run makes the
        filename ambiguous. The crm_report collector config records
        REPORT_TARGET/REPORT_MASTER - the node the report was collected
        on. Returns None when no collector file exists.
        """
        from ..executor import valid_hostname

        for collector in sorted(
            Path(item_path).glob("sos_commands/pacemaker/crm_report*/collector")
        ):
            try:
                content = collector.read_text(encoding="utf-8", errors="replace")
            except OSError as e:  # noqa: BLE001 - E1-Rest: visible below
                logger.debug("crm_report collector read failed: %s", e)
                continue
            for source in ("REPORT_TARGET", "REPORT_MASTER"):
                match = re.search(rf'{source}="([^"]+)"', content)
                if not match:
                    continue
                candidate = match.group(1).split(".")[0]
                # R-3 (re-review 2026-12-17): the collector file is
                # remote-controlled archive content - the same S4 rule
                # as every other hostname source. A hostile archive
                # must not smuggle an injection-shaped value into the
                # saved config (it becomes an SSH target later).
                if valid_hostname(candidate):
                    return candidate
                if candidate:
                    logger.warning(
                        "crm_report collector carries implausible %s %r - ignored",
                        source,
                        candidate,
                    )
        return None

    def _check_sosreport_extended_data(self, sosreports: Dict[str, str]) -> None:
        """
        Check if SOSreports have extended SAP HANA HA data.
        Print suggestions if the data is missing.
        """
        missing_extended = []
        has_extended = []

        for hostname, sos_path in sosreports.items():
            extras_path = Path(sos_path) / "sos_commands/sos_extras/sap_hana_ha"
            # Check for extended data: SAPHanaSR-showAttr or HADR data
            # (old-style: single script output, new-style: individual command files)
            has_sr_attr = (
                (extras_path / "SAPHanaSR-showAttr").exists() if extras_path.exists() else False
            )
            has_hadr = False
            if extras_path.exists():
                # Old-style: single script output
                if (extras_path / "usr.local.sbin.sap-ha-collect-hadr").exists():
                    has_hadr = True
                else:
                    # New-style: individual command files (check for redhat-release
                    # or rpm output as indicators)
                    has_hadr = bool(
                        list(extras_path.glob("cat_*redhat-release*"))
                        or list(extras_path.glob("rpm_*sap-hana*"))
                    )

            if has_sr_attr or has_hadr:
                has_extended.append(hostname)
            else:
                missing_extended.append(hostname)

        if missing_extended and not has_extended:
            # All SOSreports are missing extended data
            print("\n" + "=" * 63)
            print(" [SUGGESTION] SOSreports missing extended SAP HANA HA data")
            print("=" * 63)
            print("""
  The SOSreports do not contain SAPHanaSR-showAttr output, which is
  critical for analyzing SAP HANA System Replication cluster state.

  To collect extended SAP HANA HA data in future SOSreports, deploy
  the following configuration to all cluster nodes:

  Run: ./sap_cluster_checks.py -R --configure-extensions
  Or:  ./sap_cluster_checks.py -R <node>

  This will configure SAP HANA HA data collection (global.ini,
  sudoers, SAPHanaSR-showAttr, cluster state) and create SOSreports.
""")
            print("=" * 63)

    def scan_sosreports_recursive(self, base_dir: str = ".") -> Dict[str, str]:
        """
        Recursively scan base_dir and subdirectories for SOSreport directories.
        Returns dict mapping hostname -> sosreport_path.
        """
        sosreports = {}
        base_path = Path(base_dir).resolve()

        # Walk through all subdirectories
        for root, dirs, _files in os.walk(base_path):
            # Skip hidden directories and common non-sosreport dirs
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".") and d not in ["__pycache__", "venv", ".git"]
            ]

            for d in dirs:
                if d.startswith("sosreport-"):
                    dir_path = os.path.join(root, d)
                    # Shared resolver (review round 2, C24): the inline
                    # parts[1] split invented phantom nodes for every
                    # hyphenated hostname and mapped unrelated fragments
                    # to real sosreports
                    hostname = self._resolve_sosreport_hostname(dir_path, d)
                    if hostname and hostname not in sosreports:
                        sosreports[hostname] = dir_path

        return sosreports

    def was_cluster_running_in_sosreport(self, sosreport_path: str) -> tuple:
        """
        Check if the cluster was running when the SOSreport was captured.
        Returns tuple: (was_running, reason_message)
        """
        sos_path = Path(sosreport_path)

        # Check pcs status output for connection errors
        for pcs_file in [
            "sos_commands/pacemaker/pcs_status",
            "sos_commands/pacemaker/pcs_status_--full",
        ]:
            pcs_status = sos_path / pcs_file
            if pcs_status.exists():
                try:
                    content = pcs_status.read_text()
                    # F-3 (re-review 2026-12-17): positive markers decide
                    # FIRST. pcs status can carry error/warning lines while
                    # the cluster itself runs (crm_mon start-up warnings,
                    # resource errors) - the old generic 'error:' check
                    # ran first and reported a healthy capture as
                    # 'cluster NOT running'.
                    if "Cluster name:" in content or "nodes configured" in content:
                        return (True, "pcs status shows cluster was running")
                    # Check for connection failure messages
                    if (
                        "Connection to cluster failed" in content
                        or "Error: cluster is not currently running" in content
                    ):
                        return (False, "pcs status shows cluster connection failed")
                    if "error:" in content.lower() and "cluster" in content.lower():
                        return (False, "pcs status shows cluster error")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("pcs status cluster-running probe failed: %s", e)
        # Check crm_mon output
        crm_mon = sos_path / "sos_commands/pacemaker/crm_mon_-1"
        if crm_mon.exists():
            try:
                content = crm_mon.read_text()
                # F-3: positive markers first (see the pcs branch above)
                if "nodes configured" in content.lower() or "online" in content.lower():
                    return (True, "crm_mon shows cluster was running")
                if "Connection to cluster failed" in content or "Could not connect" in content:
                    return (False, "crm_mon shows cluster connection failed")
                if "error:" in content.lower() and "cluster" in content.lower():
                    return (False, "crm_mon shows cluster error")
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("crm_mon cluster-running probe failed: %s", e)
        # Check systemd service status if available
        systemd_dir = sos_path / "sos_commands/systemd"
        if systemd_dir.exists():
            for service_file in systemd_dir.glob("systemctl_status_*pacemaker*"):
                try:
                    content = service_file.read_text()
                    if "Active: active (running)" in content:
                        return (True, "systemctl shows pacemaker was running")
                    if "Active: inactive" in content or "Active: failed" in content:
                        return (False, "systemctl shows pacemaker was not running")
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("systemctl cluster-running probe failed: %s", e)
        # Default: unknown, assume running (to avoid false positives)
        return (True, "cluster status unknown from sosreport")

    @staticmethod
    def corosync_fingerprints(sosreport_path: str) -> tuple:
        """(authkey_fp, conf_fp) of an archive - membership evidence.

        Different clusters can share the cluster name AND the hostnames
        (multi-cluster work instruction 2026-12-17), so the name and the
        nodelist cannot separate them. Two files can:
        - etc/corosync/authkey: the shared secret, identical on every
          member and different between clusters - authoritative. Only a
          truncated SHA-256 fingerprint is returned; the key itself
          never leaves this function (it is never stored or printed).
        - etc/corosync/corosync.conf: pcs distributes it verbatim to all
          members; normalized (comments and blank lines dropped,
          whitespace stripped) it also carries the ring addresses that
          differ between same-named clusters.
        Either is None when the file is missing, empty or unreadable.
        """
        sos_path = Path(sosreport_path)
        authkey_fp = None
        conf_fp = None
        try:
            key = (sos_path / "etc/corosync/authkey").read_bytes()
            if key:
                authkey_fp = hashlib.sha256(key).hexdigest()[:16]
        except OSError as e:
            logger.debug("corosync authkey fingerprint unavailable: %s", e)
        try:
            text = (sos_path / "etc/corosync/corosync.conf").read_text(
                encoding="utf-8", errors="replace"
            )
            lines = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
            normalized = "\n".join(ln for ln in lines if ln)
            if normalized:
                conf_fp = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        except OSError as e:
            logger.debug("corosync.conf fingerprint unavailable: %s", e)
        return authkey_fp, conf_fp

    def get_cluster_name_from_sosreport(self, sosreport_path: str) -> Optional[str]:
        """Cluster name of a sosreport - see read_cluster_name_from_sosreport."""
        return read_cluster_name_from_sosreport(sosreport_path)

    def get_cluster_nodes_from_sosreport(self, sosreport_path: str) -> List[str]:
        """Extract cluster node list from a sosreport's corosync.conf."""
        sos_path = Path(sosreport_path)
        nodes = []

        # Try corosync.conf
        corosync_conf = sos_path / "etc/corosync/corosync.conf"
        if corosync_conf.exists():
            try:
                content = corosync_conf.read_text()
                # Look for ring0_addr or name in nodelist section
                # Pattern: ring0_addr: <hostname/ip> or name: <hostname>
                ring_matches = re.findall(r"ring0_addr:\s*(\S+)", content)
                name_matches = re.findall(r"^\s*name:\s*(\S+)", content, re.MULTILINE)

                # Prefer name matches as they're usually hostnames
                if name_matches:
                    nodes = name_matches
                elif ring_matches:
                    nodes = ring_matches
                # S4/M5: corosync.conf comes from an untrusted sosreport;
                # node names become config keys and must pass the same
                # plausibility filter as the twin parser in ssh_discovery
                from ..executor import valid_hostname

                rejected = [n for n in nodes if not valid_hostname(n)]
                if rejected:
                    logger.warning(
                        "sosreport corosync.conf: implausible node names excluded: %r",
                        rejected,
                    )
                nodes = [n for n in nodes if valid_hostname(n)]
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("corosync.conf node parse failed: %s", e)
        return nodes

    def _get_sosreport_hostname_aliases(self, sosreport_path: str) -> set:
        """
        Get all hostname aliases for a sosreport node by parsing /etc/hosts
        and matching against the node's own IP addresses.

        Returns a set of all hostnames (short names) that resolve to this node,
        including the etc/hostname value itself.
        """
        sos_path = Path(sosreport_path)
        aliases = set()

        # Get the primary hostname
        hostname_file = sos_path / "etc/hostname"
        if hostname_file.exists():
            try:
                primary = hostname_file.read_text().strip().split(".")[0]
                if primary:
                    aliases.add(primary)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("hostname alias resolution failed: %s", e)
        # Collect this node's IP addresses from network interface data
        node_ips = set()
        ip_addr_files = [
            sos_path / "sos_commands/networking/ip_-o_addr",
            sos_path / "sos_commands/networking/ip_addr",
        ]
        for ip_file in ip_addr_files:
            if ip_file.exists():
                try:
                    content = ip_file.read_text()
                    # Match inet <ip>/prefix patterns
                    for match in re.findall(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", content):
                        if not match.startswith("127."):
                            node_ips.add(match)
                    break  # Use first available file
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("node IP probe failed: %s", e)
        if not node_ips:
            return aliases

        # Parse /etc/hosts and find all hostnames mapping to this node's IPs
        hosts_file = sos_path / "etc/hosts"
        if hosts_file.exists():
            try:
                for line in hosts_file.read_text().splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    if len(parts) >= 2 and parts[0] in node_ips:
                        # Add all hostnames for this IP (short names only)
                        for name in parts[1:]:
                            short = name.split(".")[0]
                            if short:
                                aliases.add(short)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("short hostname aliases failed: %s", e)
        return aliases

    def _resolve_sosreport_aliases(
        self, sosreports: Dict[str, str], missing_nodes: set
    ) -> Dict[str, str]:
        """
        Resolve missing corosync node names to existing sosreports by hostname alias.

        When /etc/hostname differs from corosync nodelist names (e.g., AWS instance
        name vs application hostname), this method matches them via /etc/hosts.

        Returns dict: {corosync_name: sosreport_path} for resolved nodes.
        """
        if not missing_nodes:
            return {}

        resolved = {}

        # Build alias map: for each sosreport, get all hostname aliases
        sos_alias_map = {}  # alias -> (primary_hostname, sosreport_path)
        for hostname, sos_path in sosreports.items():
            aliases = self._get_sosreport_hostname_aliases(sos_path)
            for alias in aliases:
                sos_alias_map[alias] = (hostname, sos_path)

        # Try to resolve each missing node
        for node_name in list(missing_nodes):
            short_name = node_name.split(".")[0]
            if short_name in sos_alias_map:
                primary_hostname, sos_path = sos_alias_map[short_name]
                resolved[node_name] = sos_path
                logger.debug("Resolved %s -> %s (same host)", node_name, primary_hostname)

        return resolved

    def extract_cluster_config_from_cib(self, sosreport_path: str = None) -> dict:
        """
        Extract detailed cluster configuration from cib.xml.

        Works with both:
        - SOSreport directory (pass sosreport_path)
        - Live/stopped cluster (pass sosreport_path=None to use local cib.xml)

        Parses cib.xml and other files to extract:
        - HANA SID and instance number
        - VIP configuration
        - STONITH configuration
        - Replication mode and operation mode
        - Node hostnames, IPs, FQDNs
        - Cluster properties (automated_register, prefer_site_takeover, etc.)

        Returns:
            Dict with cluster configuration suitable for storing in self.config.clusters
        """
        sos_path = Path(sosreport_path) if sosreport_path else None
        config = {}

        # Try to use CIBParser for detailed config
        try:
            from ..lib.cib_parser import CIBParser

            # Use SOSreport or local cib.xml
            if sosreport_path:
                parser = CIBParser.from_sosreport(sosreport_path)
            else:
                parser = CIBParser.from_live_system()

            if parser and parser.is_available():
                cib_config = parser.get_resource_config()
                if cib_config.get("success"):
                    # Shared consumer mapping (review round 2, C15) - the
                    # remote scp path in ssh_discovery uses the same
                    # helper so the producer/consumer shapes cannot
                    # drift apart again
                    from ..lib.cib_parser import sap_hana_info_from_resource_config

                    config.update(sap_hana_info_from_resource_config(cib_config))

                # Get STONITH config
                stonith_config = parser.get_stonith()
                if stonith_config.get("enabled") is not None:
                    config["stonith_enabled"] = stonith_config["enabled"]
                if stonith_config.get("devices"):
                    config["stonith_device"] = (
                        stonith_config["devices"][0] if stonith_config["devices"] else None
                    )
        except Exception as e:  # noqa: BLE001 - the boundary is logged
            # The whole CIB extraction (SID, resource names, stonith)
            # used to vanish into a silent pass - a crash here decides
            # whether cluster config appears in the report at all, so
            # it must be diagnosable (review round 2, E1)
            logger.warning("CIB config extraction failed for %s: %s", sosreport_path, e)

        # Parse additional files (only for SOSreport mode)
        if not sos_path:
            return config  # For local mode, CIBParser has all we need

        # Parse pcs_config for additional info (VIPs, etc.) - M1.3
        # (five-pillar review): THE pcs_config parser is ConfigExtractor.
        # The hand-rolled text regexes here had drifted from it: the VIP
        # classification required the resource name to START with 'vip'
        # (so rsc_vip_S4D_HDB00_primary, the real primary VIP name,
        # produced no virtual_ip at all), and 'vip_S4D_HDB00' was primary
        # here while the C30 rules in the extractor excluded it.
        try:
            from ..lib.config_extractor import ConfigExtractor

            extractor = ConfigExtractor.from_sosreport(sosreport_path)
            if extractor:
                extracted = extractor.get_config()
                hana = extracted.get("sap_hana", {})
                for key in (
                    "sid",
                    "instance_number",
                    "virtual_ip",
                    "vip_resource",
                    "secondary_vip",
                    "secondary_vip_resource",
                ):
                    if hana.get(key) and not config.get(key):
                        config[key] = hana[key]
                stonith = extracted.get("stonith", {})
                if not config.get("stonith_device") and stonith.get("device"):
                    config["stonith_device"] = stonith["device"]
                if stonith.get("pcmk_host_map"):
                    config.setdefault("stonith_params", {})["pcmk_host_map"] = stonith[
                        "pcmk_host_map"
                    ]
            else:
                # unreadable (the extractor logged its own warning) or
                # simply absent - distinguishable in the debug log (E1)
                logger.debug("pcs_config extraction produced nothing for %s", sosreport_path)
        except Exception as e:  # noqa: BLE001 - boundary is logged
            logger.warning("pcs_config extraction failed for %s: %s", sosreport_path, e)

        # Parse SAPHanaSR-showAttr for replication info (ANGI / Scale-Out only)
        sr_attr_paths = [
            sos_path / "sos_commands/sos_extras/sap_hana_ha/SAPHanaSR-showAttr",
            sos_path / "sos_commands/saphana/SAPHanaSR-showAttr",
        ]
        sr_script_paths = [
            sos_path / "sos_commands/sos_extras/sap_hana_ha/SAPHanaSR-showAttr_--format_script",
            sos_path / "sos_commands/saphana/SAPHanaSR-showAttr_--format_script",
        ]

        for sr_attr_path in sr_attr_paths:
            if sr_attr_path.exists():
                try:
                    content = sr_attr_path.read_text()

                    # Extract replication mode (sync, syncmem, async)
                    mode_match = re.search(r"sync_state\s*:\s*(\w+)", content, re.IGNORECASE)
                    if not mode_match:
                        mode_match = re.search(r"srmode\s*[=:]\s*(\w+)", content, re.IGNORECASE)
                    if mode_match:
                        mode = mode_match.group(1).lower()
                        if mode in ("sync", "syncmem", "async"):
                            config["replication_mode"] = mode

                    # Extract operation mode (logreplay, delta_datashipping)
                    op_match = re.search(r"op_mode\s*[=:]\s*(\w+)", content, re.IGNORECASE)
                    if op_match:
                        config["operation_mode"] = op_match.group(1)

                    break  # Found SR attr, stop looking
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("reading SAPHanaSR attributes failed: %s", e)
        # Extract site names from SAPHanaSR-showAttr --format script
        # Format: "0 Host/<hostname>/site="<SITE_NAME>""
        if not config.get("sites"):
            for sr_script_path in sr_script_paths:
                if sr_script_path.exists():
                    try:
                        content = sr_script_path.read_text()
                        site_matches = re.findall(r'Host/\S+/site="(\w+)"', content)
                        site_names = [s for s in dict.fromkeys(site_matches) if not s.isdigit()]
                        if site_names:
                            config["sites"] = site_names
                        break
                    except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                        logger.debug("parsing SR site names failed: %s", e)
        # Fallback: extract sites from CIB node attributes (hana_<sid>_site)
        # Works for both legacy and ANGI clusters
        if not config.get("sites"):
            cib_paths = sorted(sos_path.glob("sos_commands/pacemaker/crm_report/*/cib.xml"))
            for cib_path in cib_paths[:1]:
                try:
                    content = cib_path.read_text()
                    site_matches = re.findall(r'name="hana_\w+_site"\s+value="(\w+)"', content)
                    site_names = [s for s in dict.fromkeys(site_matches) if not s.isdigit()]
                    if site_names:
                        config["sites"] = site_names
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("parsing CIB site attributes failed: %s", e)
        # Set site1_name/site2_name from sites list
        sites = config.get("sites", [])
        if len(sites) >= 1 and not config.get("site1_name"):
            config["site1_name"] = sites[0]
        if len(sites) >= 2 and not config.get("site2_name"):
            config["site2_name"] = sites[1]

        # Extract node info from corosync.conf
        corosync_conf = sos_path / "etc/corosync/corosync.conf"
        if corosync_conf.exists():
            try:
                content = corosync_conf.read_text()

                # Extract node hostnames and IPs
                node_blocks = re.findall(r"node\s*\{([^}]+)\}", content, re.DOTALL)
                nodes = []
                for i, block in enumerate(node_blocks):
                    name_match = re.search(r"name:\s*(\S+)", block)
                    ring_match = re.search(r"ring0_addr:\s*(\S+)", block)
                    if name_match:
                        node_name = name_match.group(1)
                        nodes.append(node_name)
                        # Store node info
                        node_key = f"node{i + 1}_hostname"
                        config[node_key] = node_name
                        if ring_match:
                            config[f"node{i + 1}_ip"] = ring_match.group(1)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("corosync ring0_addr IP probe failed: %s", e)
        # Get RHEL version
        redhat_release = sos_path / "etc/redhat-release"
        if redhat_release.exists():
            try:
                content = redhat_release.read_text().strip()
                match = re.search(r"release\s+(\d+\.?\d*)", content)
                if match:
                    config["rhel_version"] = f"RHEL {match.group(1)}"
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("redhat-release version probe failed: %s", e)
        # Get Pacemaker version
        installed_rpms = sos_path / "installed-rpms"
        if installed_rpms.exists():
            try:
                content = installed_rpms.read_text()
                match = re.search(r"pacemaker-(\d+\.\d+\.\d+)", content)
                if match:
                    config["pacemaker_version"] = match.group(1)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("pacemaker version probe failed: %s", e)
        return config

    def _discover_cluster_from_sosreports(
        self, available_sosreports: Dict[str, str]
    ) -> Dict[str, str]:
        """
        From the SOSreports of nodes we already have, discover other cluster nodes
        and find their matching SOSreports. Also extracts cluster name.

        Args:
            available_sosreports: Dict of hostname -> sosreport_path for all available sosreports

        Returns:
            Dict of newly discovered hostname -> sosreport_path
        """
        discovered = {}
        cluster_name = None
        cluster_key = None

        # Get cluster nodes from existing node's sosreport
        for hostname, node_info in self.config.nodes.items():
            sos_path = node_info.get("sosreport_path")
            if not sos_path:
                continue

            # Get cluster name from this sosreport (if not already found)
            if not cluster_name:
                cluster_name = self.get_cluster_name_from_sosreport(sos_path)
                if cluster_name:
                    # Multi-cluster work instruction (2026-12-17): the
                    # entry is keyed by cluster_id (name + configured
                    # nodelist), never the bare name
                    nodelist = self.get_cluster_nodes_from_sosreport(sos_path) or [hostname]
                    cluster_key = cluster_id_for(cluster_name, nodelist)
                    if cluster_key not in self.config.clusters:
                        self.config.clusters[cluster_key] = {
                            "cluster_name": cluster_name,
                            "cluster_id": cluster_key,
                            "nodes": [hostname],
                            "discovered_from": f"sosreport:{hostname}",
                        }
                        print(f"  [CLUSTER] Detected cluster name: {cluster_name}")
                    # Add existing node to cluster
                    if hostname not in cluster_members(
                        self.config.clusters[cluster_key].get("nodes")
                    ):
                        self.config.clusters[cluster_key].setdefault("nodes", []).append(hostname)

            # Get cluster nodes from this sosreport
            cluster_nodes = self.get_cluster_nodes_from_sosreport(sos_path)
            if not cluster_nodes:
                continue

            # Find matching sosreports for cluster nodes
            for cluster_node in cluster_nodes:
                if cluster_node in self.config.nodes:
                    continue  # Already have this node
                if cluster_node in discovered:
                    continue  # Already discovered

                # Look for matching sosreport
                if cluster_node in available_sosreports:
                    discovered[cluster_node] = available_sosreports[cluster_node]
                    # Add to cluster nodes list
                    if cluster_key and cluster_key in self.config.clusters:
                        if cluster_node not in cluster_members(
                            self.config.clusters[cluster_key].get("nodes")
                        ):
                            self.config.clusters[cluster_key].setdefault("nodes", []).append(
                                cluster_node
                            )
                else:
                    # Short name vs FQDN ('hana-04' vs 'hana-04.example.com'):
                    # compare the first DNS label. A substring test matched
                    # 'hana1' to 'hana10' and handed one node another
                    # node's sosreport (the C7/A3 class, fixed in the engine
                    # resolver but missed here)
                    node_short = cluster_node.split(".")[0]
                    for sos_hostname, sos_path_match in available_sosreports.items():
                        if sos_hostname.split(".")[0] == node_short:
                            discovered[cluster_node] = sos_path_match
                            # Add to cluster nodes list
                            if cluster_key and cluster_key in self.config.clusters:
                                if cluster_node not in cluster_members(
                                    self.config.clusters[cluster_key].get("nodes")
                                ):
                                    self.config.clusters[cluster_key].setdefault(
                                        "nodes", []
                                    ).append(cluster_node)
                            break

        return discovered

    def discover_sosreports_with_clusters(self) -> Dict[str, Dict[str, Any]]:
        """
        Discover SOSreports and group them by cluster.
        Returns dict: {cluster_id: {'cluster_name': str, 'cluster_id': str,
                                    'nodes': {hostname: sosreport_path}}}

        Multi-cluster work instruction (2026-12-17): keyed by the unique
        cluster_id, never the bare name - two same-named clusters with
        different members stay separate entries instead of merging.

        Membership evidence, strongest first (multi-cluster work
        instruction + user notes 2026-12-17 - different clusters can
        share the cluster name AND the hostnames, so neither separates
        them on its own):
        1. corosync authkey fingerprint - identical on every member,
           different between clusters: decides whenever both sides
           carry one (equal joins, different splits)
        2. corosync.conf fingerprint - pcs distributes the file
           verbatim; decides when no authkey comparison is possible
        3. name + nodelist - an archive joins a same-named group when
           the nodelists overlap or its hostname is a listed member;
           only evidence-free archives group by name alone
        Grouping runs over every archive DIRECTORY (not the per-hostname
        map), so same-named nodes of different clusters both survive.
        """
        groups = []  # [{"name", "members": set, "nodes": {host: path}, "akeys", "cfps"}]
        unassigned = []  # [(hostname, path, authkey_fp)] without cluster info

        # First discover all sosreports (extracts archives, fills the
        # per-directory entry list)
        sosreports = self.discover_sosreports()
        if not sosreports:
            return {}
        entries = getattr(self, "_last_sosreport_entries", None) or list(sosreports.items())

        print("\n=== Detecting cluster membership from SOSreports ===")

        def _known_members(group):
            return group["members"] | set(group["nodes"])

        def _compatible(group, hostname, nodelist, akey, cfp):
            if akey and group["akeys"]:
                return akey in group["akeys"]
            if cfp and group["cfps"]:
                return cfp in group["cfps"]
            known = _known_members(group)
            if nodelist:
                return bool(known & (nodelist | {hostname}))
            return hostname in known or not group["members"]

        for hostname, sos_path in entries:
            cluster_name = self.get_cluster_name_from_sosreport(sos_path)
            akey, cfp = self.corosync_fingerprints(sos_path)

            if cluster_name:
                nodelist = set(self.get_cluster_nodes_from_sosreport(sos_path) or [])
                group = next(
                    (
                        g
                        for g in groups
                        if g["name"] == cluster_name
                        and _compatible(g, hostname, nodelist, akey, cfp)
                    ),
                    None,
                )
                if group is None:
                    group = {
                        "name": cluster_name,
                        "members": set(),
                        "nodes": {},
                        "akeys": set(),
                        "cfps": set(),
                    }
                    groups.append(group)
                if hostname in group["nodes"] and group["nodes"][hostname] != sos_path:
                    # same node captured twice in one cluster: keep the
                    # later archive (sorted names carry the capture date)
                    logger.info(
                        "cluster '%s': two sosreports for %s - using %s",
                        cluster_name,
                        hostname,
                        os.path.basename(sos_path),
                    )
                group["members"] |= nodelist
                group["nodes"][hostname] = sos_path
                if akey:
                    group["akeys"].add(akey)
                if cfp:
                    group["cfps"].add(cfp)
                print(f"  {hostname}: cluster '{cluster_name}'")
            else:
                unassigned.append((hostname, sos_path, akey))
                print(f"  {hostname}: (no cluster info)")

        # Unassigned archives: an authkey match is decisive; otherwise
        # the hostname must be a listed member of exactly ONE group
        # (same hostnames in two clusters stay unknown, never guessed)
        if unassigned and groups:
            expected = {}
            for idx, group in enumerate(groups):
                nodes = set(group["members"])
                # Prefer the cib.xml node list of the first archive in
                # this group (more accurate than corosync.conf)
                first_sos_path = list(group["nodes"].values())[0]
                try:
                    from ..lib.cib_parser import CIBParser

                    parser = CIBParser.from_sosreport(first_sos_path)
                    if parser and parser.is_available():
                        cib_nodes = parser.get_nodes()
                        if cib_nodes.get("success") and cib_nodes.get("nodes"):
                            nodes = set(cib_nodes["nodes"])
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    # fall back to the corosync.conf nodes
                    logger.debug("cib.xml node list for cluster matching failed: %s", e)
                expected[idx] = nodes

            still_unassigned = []
            for hostname, sos_path, akey in unassigned:
                matches = [g for g in groups if akey and akey in g["akeys"]]
                how = "authkey"
                if not matches:
                    matches = [g for i, g in enumerate(groups) if hostname in expected[i]]
                    how = "nodelist"
                if len(matches) == 1:
                    matches[0]["nodes"][hostname] = sos_path
                    print(f"  {hostname}: matched to cluster '{matches[0]['name']}' (from {how})")
                else:
                    if len(matches) > 1:
                        logger.warning(
                            "sosreport %s: hostname %s is listed in %d clusters - left unassigned",
                            os.path.basename(sos_path),
                            hostname,
                            len(matches),
                        )
                    still_unassigned.append((hostname, sos_path, akey))
            unassigned = still_unassigned

        # Put remaining unassigned in 'unknown' cluster
        if unassigned:
            groups.append(
                {
                    "name": "(unknown)",
                    "members": {h for h, _p, _k in unassigned},
                    "nodes": {h: p for h, p, _k in unassigned},
                    "akeys": set(),
                    "cfps": set(),
                }
            )

        # Re-key by cluster_id (name + configured membership). Two
        # clusters with the same name AND the same members get the
        # fingerprint as salt, so their IDs never collide.
        clusters: Dict[str, Dict[str, Any]] = {}
        for group in groups:
            members = sorted(_known_members(group))
            cluster_id = cluster_id_for(group["name"], members)
            if cluster_id in clusters:
                salt = (
                    (min(group["akeys"]) if group["akeys"] else "")
                    or (min(group["cfps"]) if group["cfps"] else "")
                    or str(len(clusters))
                )
                cluster_id = cluster_id_for(group["name"], members, salt=salt)
            clusters[cluster_id] = {
                "cluster_name": group["name"],
                "cluster_id": cluster_id,
                "nodes": group["nodes"],
            }
        return clusters

    def merge_first_sosreport_cluster_config(self, cluster_key: str, first_sosreport: str):
        """Extract and merge the first sosreport's cluster configuration.

        cluster_key is the cluster_id key in config.clusters (the entry
        must already carry cluster_name/cluster_id - the selection flow
        registers it before merging). C23 (review round 2): the merge
        used to be guarded by membership and '(unknown)' selections
        discarded the extracted SID/VIP/stonith config; the entry is
        created when missing, an empty extraction creates nothing.
        """
        cluster_config = self.extract_cluster_config_from_cib(first_sosreport)
        if not cluster_config:
            return
        entry = self.config.clusters.setdefault(
            cluster_key,
            {
                "nodes": [],
                "discovered_from": "sosreport",
                "discovered_at": datetime.now().isoformat(),
            },
        )
        entry.update(cluster_config)
        if cluster_config.get("sid"):
            print(
                f"  SAP HANA SID: {cluster_config.get('sid')}, "
                f"Instance: {cluster_config.get('instance_number', 'N/A')}"
            )
        if cluster_config.get("virtual_ip"):
            print(f"  Virtual IP: {cluster_config.get('virtual_ip')}")
        if cluster_config.get("replication_mode"):
            print(f"  Replication Mode: {cluster_config.get('replication_mode')}")
        if cluster_config.get("stonith_device"):
            print(f"  STONITH Device: {cluster_config.get('stonith_device')}")

    def prompt_cluster_selection(
        self, clusters: Dict[str, Dict[str, Any]], default_cluster: str = None
    ) -> Optional[str]:
        """
        Interactive prompt: which cluster to analyze when several were found.

        Multi-cluster work instruction (2026-12-17): single-cluster by
        design - there is no 'analyze all' option, and no timeout
        auto-select (that was a blind fallback). Non-interactive runs
        must never reach this prompt; callers abort before it (exit 2
        with the cluster list).

        Returns the selected cluster_id key or None if the user cancels.
        """
        if len(clusters) <= 1:
            return list(clusters.keys())[0] if clusters else None

        cluster_list = list(clusters.keys())
        default_idx = None
        for i, cluster_id in enumerate(cluster_list, 1):
            info = clusters[cluster_id]
            cluster_name = info.get("cluster_name", cluster_id)
            nodes = list(info.get("nodes", {}).keys())
            marker = " (default)" if cluster_id == default_cluster else ""
            print(f"\n  [{i}] Cluster: {cluster_name}{marker}")
            print(f"      cluster_id: {cluster_id}")
            print(f"      Nodes ({len(nodes)}): {', '.join(sorted(nodes))}")
            if cluster_id == default_cluster:
                default_idx = i

        print("\n  [q] Quit")

        if default_idx:
            prompt = f"\nSelect cluster to analyze [1-{len(cluster_list)}, Enter={default_idx}]: "
        else:
            prompt = f"\nSelect cluster to analyze [1-{len(cluster_list)}]: "

        while True:
            try:
                sys.stdout.write(prompt)
                sys.stdout.flush()
                choice = input().strip().lower()
            except (EOFError, KeyboardInterrupt):
                return None

            if choice == "" and default_idx:
                selected = cluster_list[default_idx - 1]
                print(f"\n  Selected: {selected}")
                return selected
            if choice == "q":
                return None
            if choice.isdigit():
                idx = int(choice)
                if 1 <= idx <= len(cluster_list):
                    selected = cluster_list[idx - 1]
                    print(f"\n  Selected: {selected}")
                    return selected

            print(f"  Invalid choice. Enter 1-{len(cluster_list)} or 'q' to quit.")
