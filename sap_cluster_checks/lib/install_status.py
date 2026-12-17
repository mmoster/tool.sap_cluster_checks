"""
SAP Pacemaker Cluster Health Check - Installation Status

Mixin class providing installation status checking methods
for ClusterHealthCheck. Checks both live nodes and SOSreports.
"""

import re
from pathlib import Path

from .install_checks import make_status_dict

from .. import executor
import logging

logger = logging.getLogger(__name__)


class InstallStatusMixin:
    """Mixin providing installation status checking for ClusterHealthCheck."""

    def check_install_status_sosreport(self, node: str, sosreport_path: str) -> dict:
        """
        Check installation status from a SOSreport directory.
        Returns dict with status of each installation step based on captured data.
        """
        sos_path = Path(sosreport_path)

        status = make_status_dict(node, "sosreport")

        # Detect RHEL version from redhat-release
        redhat_release = sos_path / "etc/redhat-release"
        if redhat_release.exists():
            try:
                content = redhat_release.read_text().strip()
                match = re.search(r"release\s+(\d+\.?\d*)", content)
                if match:
                    status["rhel_version"] = f"RHEL {match.group(1)}"
                else:
                    status["rhel_version"] = content[:50]
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("reading etc/redhat-release failed: %s", e)
        # Detect Pacemaker version from installed-rpms
        installed_rpms = sos_path / "installed-rpms"
        if installed_rpms.exists():
            try:
                content = installed_rpms.read_text()
                match = re.search(r"pacemaker-(\d+\.\d+\.\d+)", content)
                if match:
                    status["pacemaker_version"] = match.group(1)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("reading installed-rpms for pacemaker failed: %s", e)
        # Fallback: extract RHEL version and Pacemaker version from crm_report/sysinfo.txt
        # This file contains os-release data and package list when installed-rpms is absent
        if not status["rhel_version"] or not status["pacemaker_version"]:
            sysinfo_candidates = (
                list((sos_path / "sos_commands/pacemaker/crm_report").glob("sysinfo.txt"))
                if (sos_path / "sos_commands/pacemaker/crm_report").exists()
                else []
            )
            for sysinfo in sysinfo_candidates:
                try:
                    content = sysinfo.read_text()
                    if not status["rhel_version"]:
                        match = re.search(r'VERSION_ID="(\d+\.?\d*)"', content)
                        if match:
                            status["rhel_version"] = f"RHEL {match.group(1)}"
                    if not status["pacemaker_version"]:
                        match = re.search(r"Pacemaker\s+(\d+\.\d+\.\d+)", content)
                        if match:
                            status["pacemaker_version"] = match.group(1)
                    break
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("crm_report sysinfo pacemaker parse failed: %s", e)
        # Check if corosync.conf exists
        corosync_conf = sos_path / "etc/corosync/corosync.conf"
        status["corosync_conf_exists"] = corosync_conf.exists()

        # Check if cib.xml exists (cluster configuration exists)
        cib_xml = sos_path / "var/lib/pacemaker/cib/cib.xml"
        status["cib_exists"] = cib_xml.exists()

        # Extract cluster name from corosync.conf
        if corosync_conf.exists():
            try:
                content = corosync_conf.read_text()
                match = re.search(r"cluster_name:\s*(\S+)", content)
                if match:
                    status["cluster_name"] = match.group(1)
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("corosync.conf cluster-name parse failed: %s", e)
        # Check packages from installed-rpms or sysinfo.txt fallback
        pkg_content = None
        installed_rpms = sos_path / "installed-rpms"
        if installed_rpms.exists():
            try:
                pkg_content = installed_rpms.read_text()
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("reading installed-rpms failed: %s", e)
        # Fallback: sysinfo.txt has full package list when installed-rpms is absent
        if not pkg_content:
            sysinfo_path = sos_path / "sos_commands/pacemaker/crm_report/sysinfo.txt"
            if sysinfo_path.exists():
                try:
                    pkg_content = sysinfo_path.read_text()
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("reading crm_report sysinfo.txt failed: %s", e)
        if pkg_content:
            try:
                required_packages = ["pacemaker", "corosync", "pcs"]
                sap_packages = [
                    "sap-hana-ha",
                    "resource-agents-sap-hana",
                    "resource-agents-sap-hana-scaleout",
                ]

                lines = pkg_content.splitlines()

                def _pkg_installed(pkg):
                    """Match 'pkg-version' (installed-rpms) or 'pkg version'
                    (sysinfo.txt). A digit must follow the dash (B10:
                    'pacemaker-libs-*' used to count as 'pacemaker'; the
                    live rpm -q path has always been exact)."""
                    return any(
                        re.match(rf"^{re.escape(pkg)}-\d", line) or line.startswith(f"{pkg} ")
                        for line in lines
                    )

                missing = []
                for pkg in required_packages:
                    if not _pkg_installed(pkg):
                        missing.append(pkg)

                sap_found = any(_pkg_installed(pkg) for pkg in sap_packages)
                if not sap_found:
                    missing.append("sap-hana-ha")

                status["missing_packages"] = missing
                status["packages_installed"] = len(missing) == 0
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("package presence evaluation failed: %s", e)
        # Check pcs status output (try different filename variants)
        pcs_status = sos_path / "sos_commands/pacemaker/pcs_status_--full"
        if not pcs_status.exists():
            pcs_status = sos_path / "sos_commands/pacemaker/pcs_status"
        if pcs_status.exists():
            try:
                content = pcs_status.read_text()
                status["cluster_configured"] = (
                    "Cluster name:" in content or "nodes configured" in content
                )

                # Check for online/standby/offline nodes - handle both formats:
                # Old format: "Online: [ node1 node2 ]", "Standby: [ node3 ]"
                # New format: "Node nodename (id): online|standby|offline"
                # 'Offline:' must be parsed as well - without it a cluster
                # with offline nodes is reported as 'all nodes online'
                # (C3, Review Round 2; the live path already parses it).
                if "Online:" in content or "Offline:" in content:
                    match = re.search(r"Online:\s*\[\s*(.*?)\s*\]", content)
                    if match:
                        status["cluster_nodes"] = [
                            n for n in match.group(1).split() if n and not re.match(r"\(\d+\)", n)
                        ]
                    standby_match = re.search(r"Standby:\s*\[\s*(.*?)\s*\]", content)
                    if standby_match:
                        status["standby_nodes"] = [
                            n
                            for n in standby_match.group(1).split()
                            if n and not re.match(r"\(\d+\)", n)
                        ]
                    offline_match = re.search(r"Offline:\s*\[\s*(.*?)\s*\]", content)
                    if offline_match:
                        status["offline_nodes"] = [
                            n
                            for n in offline_match.group(1).split()
                            if n and not re.match(r"\(\d+\)", n)
                        ]
                    else:
                        # [ \t]* instead of \s* to avoid crossing newlines
                        # (same as the live path)
                        offline_match = re.search(r"Offline:[ \t]*(.+?)(?:\n|$)", content)
                        if offline_match:
                            status["offline_nodes"] = [
                                n.strip()
                                for n in offline_match.group(1).split()
                                if n.strip() and ":" not in n
                            ]

                # New pcs status format: "Node nodename (id): online|standby"
                # Also handles crm_mon format: "Node nodename: online|standby"
                node_online = re.findall(
                    r"Node\s+(\S+?)(?:\s+\(\d+\))?:\s+online",
                    content,
                    re.IGNORECASE,
                )
                node_standby = re.findall(
                    r"Node\s+(\S+?)(?:\s+\(\d+\))?:\s+standby",
                    content,
                    re.IGNORECASE,
                )
                node_offline = re.findall(
                    r"Node\s+(\S+?)(?:\s+\(\d+\))?:\s+offline",
                    content,
                    re.IGNORECASE,
                )
                if node_online:
                    status["cluster_nodes"] = node_online
                if node_standby:
                    status["standby_nodes"] = node_standby
                if node_offline:
                    status["offline_nodes"] = node_offline

                status["cluster_online"] = bool(
                    status.get("cluster_nodes") or status.get("standby_nodes")
                ) and not status.get("offline_nodes")
                # Nice-to-have (external audit 2026-12-16): a standby node
                # is online for installation purposes - requiring zero
                # standby nodes made a healthy cluster show '[--] All
                # nodes online' and suppressed the stonith suggestions

                # Check STONITH - property and device status
                if (
                    "stonith-enabled=false" in content.lower()
                    or "stonith-enabled: false" in content.lower()
                ):
                    status["stonith_enabled"] = False
                else:
                    # Default is true in pacemaker
                    status["stonith_enabled"] = True

                # Check if a STONITH device is actually configured and
                # running: the DEVICE line itself ('(stonith:...)' class
                # marker) must carry 'Started'. The old check matched
                # 'stonith:' anywhere plus ANY 'Started' line - an
                # unrelated started resource flipped a stopped fence to
                # 'configured' (review round 2, C20).
                fence_lines = [line for line in content.lower().splitlines() if "(stonith:" in line]
                if fence_lines:
                    if any("started" in line for line in fence_lines):
                        status["stonith_configured"] = True
                    else:
                        # Device exists but is stopped/disabled
                        status["stonith_configured"] = False
                        status["stonith_disabled"] = True

                # Check HANA resources
                if "SAPHana" in content:
                    status["hana_resources"] = True
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                # M4: the block covers STONITH and HANA resources
                logger.debug("pcs status parse for stonith/HANA resources failed: %s", e)
        # Check systemctl output for service status
        systemctl_output = sos_path / "sos_commands/systemd/systemctl_list-units_--all"
        if systemctl_output.exists():
            try:
                content = systemctl_output.read_text()
                # Match pacemaker.service line specifically for 'running'
                for line in content.splitlines():
                    line_lower = line.lower()
                    if "corosync.service" in line and "running" in line_lower:
                        status["corosync_running"] = True
                    if "pacemaker.service" in line and "running" in line_lower:
                        status["pacemaker_running"] = True
                    if "pcsd.service" in line and "running" in line_lower:
                        status["pcsd_running"] = True
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("systemctl unit parse failed: %s", e)
        # Fallback: if systemd check didn't determine pacemaker_running,
        # infer from cluster_online (if nodes are online, pacemaker is running)
        if status.get("pacemaker_running") is None and status.get("cluster_online"):
            status["pacemaker_running"] = True
            status["corosync_running"] = True

        # Check for HANA installation. /usr/sap is the install marker
        # (like the live 'ls /usr/sap/*/HDB*' probe), and an actual HDB
        # instance directory is the proof (a collected ASCS-only app
        # server also has /usr/sap). A bare /hana/ mount is the SHARED
        # filesystem, mounted cluster-wide including majority makers,
        # and proved nothing (review round 2, C36).
        hana_check = sos_path / "usr/sap"
        if hana_check.exists():
            status["hana_installed"] = any(hana_check.glob("*/HDB[0-9][0-9]"))
        else:
            # Try alternative location in sos data
            proc_mounts = sos_path / "proc/mounts"
            if proc_mounts.exists():
                try:
                    content = proc_mounts.read_text()
                    # mount lines: '/dev/... /usr/sap xfs ...' - the
                    # mountpoint is a whitespace-delimited field, so no
                    # trailing slash
                    status["hana_installed"] = bool(re.search(r"/usr/sap(\s|/)", content))
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("proc/mounts hana-install parse failed: %s", e)
        return status

    def _probe_packages(self, status: dict, node: str, method: str, user: str) -> None:
        """Packages, subscription/repos and version probes.
        Verbatim from _check_install_status_uncached (M2, five-pillar
        review)."""
        # Check packages FIRST (if installed, subscription/repos don't matter)
        # Note: rpm -q returns exit code 1 if ANY package is missing, but still outputs info
        # SAP resource agent packages (any one is OK):
        #   - sap-hana-ha: RHEL 9/10, Scale-Up & Scale-Out (recommended, required for RHEL 10)
        #   - resource-agents-sap-hana: legacy Scale-Up (RHEL 8/9)
        #   - resource-agents-sap-hana-scaleout: legacy Scale-Out (RHEL 8/9)
        required_packages = ["pacemaker", "corosync", "pcs"]
        sap_packages = [
            "sap-hana-ha",
            "resource-agents-sap-hana",
            "resource-agents-sap-hana-scaleout",
        ]
        success, output = self._execute_check_cmd(
            "rpm -q pacemaker corosync pcs sap-hana-ha resource-agents-sap-hana resource-agents-sap-hana-scaleout 2>/dev/null",
            node,
            method,
            user,
        )
        # Parse output even if exit code is non-zero (rpm returns 1 if any package missing)
        if output:
            lines = output.strip().splitlines()
            for pkg in required_packages:
                # Package is installed if any line starts with the package name
                # (rpm -q outputs "pkg-version" or "package pkg is not installed")
                installed = any(
                    line.startswith(f"{pkg}-") and "is not installed" not in line for line in lines
                )
                if not installed:
                    status["missing_packages"].append(pkg)
            # Check if at least one SAP package is installed
            sap_pkg_found = any(
                any(line.startswith(f"{pkg}-") and "is not installed" not in line for line in lines)
                for pkg in sap_packages
            )
            if not sap_pkg_found:
                status["missing_packages"].append("sap-hana-ha")  # Recommend newer package
            status["packages_installed"] = len(status["missing_packages"]) == 0
        else:
            status["packages_installed"] = False
            status["missing_packages"] = required_packages + ["sap-hana-ha"]

        # Detect RHEL version from /etc/redhat-release
        success, output = self._execute_check_cmd(
            "cat /etc/redhat-release 2>/dev/null", node, method, user
        )
        if success and output:
            # Extract version like "Red Hat Enterprise Linux release 9.5 (Plow)" -> "RHEL 9.5"
            match = re.search(r"release\s+(\d+\.?\d*)", output)
            if match:
                status["rhel_version"] = f"RHEL {match.group(1)}"
            else:
                status["rhel_version"] = output.strip()[:50]  # Fallback to raw output

        # Detect Pacemaker version
        success, output = self._execute_check_cmd(
            "rpm -q pacemaker 2>/dev/null | head -1", node, method, user
        )
        if success and output and "not installed" not in output:
            # Extract version like "pacemaker-2.1.8-3.el9.x86_64" -> "2.1.8"
            match = re.search(r"pacemaker-(\d+\.\d+\.\d+)", output)
            if match:
                status["pacemaker_version"] = match.group(1)
            else:
                status["pacemaker_version"] = output.strip()[:30]

        # If packages are installed, subscription/repos are OK (could be local repo)
        if status["packages_installed"]:
            status["subscription_registered"] = True
            status["repos_enabled"] = True
        else:
            # Check subscription status. Registered proof only (review
            # round 2, C22): the bare 'Overall Status:' grep swallowed
            # the UNREGISTERED 'Overall Status: Unknown', and the
            # 'test -f *.repo' fallback claimed registration from any
            # vendored repo file.
            success, output = self._execute_check_cmd(
                "subscription-manager identity 2>/dev/null | grep -qE 'system identity|org ID' && echo 'registered' || "
                "subscription-manager status 2>/dev/null | grep -qE 'Overall Status: (Current|Insufficient|Invalid)' && echo 'registered'",
                node,
                method,
                user,
            )
            status["subscription_registered"] = success and "registered" in output

            # Check required repos
            success, output = self._execute_check_cmd(
                # B9: no bare 'ha' alternative - it matched "Red Hat" in
                # every repo name and enabled this branch exactly on
                # unregistered systems
                "subscription-manager repos --list-enabled 2>/dev/null | grep -E 'highavailability|sap' || "
                "dnf repolist 2>/dev/null | grep -iE 'highavailability|sap'",
                node,
                method,
                user,
            )
            status["repos_enabled"] = success and output.strip() != ""
            if not status["repos_enabled"]:
                status["missing_repos"] = ["highavailability", "sap-solutions"]

    def _probe_services(self, status: dict, node: str, method: str, user: str) -> None:
        """Firewall, hacluster, pcsd and node-authentication probes.
        Verbatim from _check_install_status_uncached."""
        # Check firewall configuration
        success, output = self._execute_check_cmd(
            "firewall-cmd --list-services 2>/dev/null | grep -q high-availability && echo 'configured' || "
            "systemctl is-active firewalld 2>/dev/null | grep -q inactive && echo 'configured'",
            node,
            method,
            user,
        )
        status["firewall_configured"] = success and "configured" in output

        # Check hacluster user password is set (can login)
        success, output = self._execute_check_cmd(
            "getent shadow hacluster 2>/dev/null | grep -v '!' | grep -q ':' && echo 'password_set'",
            node,
            method,
            user,
        )
        status["hacluster_password"] = success and "password_set" in output

        # Check pcsd service running
        success, output = self._execute_check_cmd(
            "systemctl is-active pcsd 2>/dev/null", node, method, user
        )
        status["pcsd_running"] = success and "active" in output

        # Check pcsd service enabled
        success, output = self._execute_check_cmd(
            "systemctl is-enabled pcsd 2>/dev/null", node, method, user
        )
        status["pcsd_enabled"] = success and "enabled" in output

        # Check if nodes are authenticated (known-hosts has multiple nodes)
        # pcs host auth stores tokens in /var/lib/pcsd/known-hosts
        success, output = self._execute_check_cmd(
            "cat /var/lib/pcsd/known-hosts 2>/dev/null | grep -c '\"token\"' || echo '0'",
            node,
            method,
            user,
        )
        try:
            token_count = int(output.strip())
            status["nodes_authenticated"] = token_count >= 2  # At least 2 nodes authenticated
        except (ValueError, AttributeError):
            # S-9: named, not silently "not authenticated"
            logger.debug("install status: pcsd token count unparsable: %r", output[:80])
            status["nodes_authenticated"] = False

    def _probe_cluster(self, status: dict, node: str, method: str, user: str) -> None:
        """Cluster configuration, services, node states, STONITH and
        HANA probes. Verbatim from _check_install_status_uncached."""
        # Check if corosync.conf exists (cluster was set up)
        success, output = self._execute_check_cmd(
            "test -f /etc/corosync/corosync.conf && echo 'exists'", node, method, user
        )
        status["corosync_conf_exists"] = success and "exists" in output

        # Check if cib.xml exists (cluster configuration exists - even if not running)
        success, output = self._execute_check_cmd(
            "test -f /var/lib/pacemaker/cib/cib.xml && echo 'exists'",
            node,
            method,
            user,
        )
        status["cib_exists"] = success and "exists" in output

        # Check cluster configured and get cluster name
        success, output = self._execute_check_cmd(
            "pcs cluster status 2>/dev/null | head -10", node, method, user
        )
        status["cluster_configured"] = success and "Cluster" in output
        if success:
            # Try to extract cluster name
            match = re.search(r"Cluster name:\s*(\S+)", output)
            if match:
                status["cluster_name"] = match.group(1)

        # Check corosync service
        success, output = self._execute_check_cmd(
            "systemctl is-active corosync 2>/dev/null", node, method, user
        )
        status["corosync_running"] = success and "active" in output

        # Check pacemaker service
        success, output = self._execute_check_cmd(
            "systemctl is-active pacemaker 2>/dev/null", node, method, user
        )
        status["pacemaker_running"] = success and "active" in output

        # Check cluster enabled (auto-start on boot): BOTH units must be
        # enabled (review round 2, C21) - the old 'grep -q enabled' was
        # satisfied by either unit and called a cluster with disabled
        # pacemaker 'enabled'. is-enabled prints one line per unit, and
        # only pure 'enabled' lines count.
        success, output = self._execute_check_cmd(
            "[ \"$(systemctl is-enabled corosync pacemaker 2>/dev/null | grep -c '^enabled')\" = \"2\" ] && echo 'enabled'",
            node,
            method,
            user,
        )
        status["cluster_enabled"] = success and "enabled" in output

        # Check if nodes are online
        success, output = self._execute_check_cmd(
            "pcs status nodes 2>/dev/null", node, method, user
        )
        if success:
            # Parse node categories: Online, Standby, Offline
            # Handles both "Category: [ node1 node2 ]" and "Category: node1 node2"
            for category, key in [
                ("Online", "cluster_nodes"),
                ("Standby", "standby_nodes"),
                ("Offline", "offline_nodes"),
            ]:
                match = re.search(rf"{category}:\s*\[\s*(.*?)\s*\]", output)
                if match:
                    status[key] = [
                        n for n in match.group(1).split() if n and not re.match(r"\(\d+\)", n)
                    ]
                else:
                    # [ \t]* instead of \s* to avoid crossing newlines into
                    # "Standby with resource(s)..." or "Pacemaker Remote Nodes:"
                    match = re.search(rf"{category}:[ \t]*(.+?)(?:\n|$)", output)
                    if match:
                        status[key] = [
                            n.strip() for n in match.group(1).split() if n.strip() and ":" not in n
                        ]
            status["cluster_online"] = (
                bool(status["cluster_nodes"] or status["standby_nodes"])
                and not status["offline_nodes"]
            )
            # Nice-to-have (external audit 2026-12-16): standby nodes count
            # as online here too (see the live path above)

        # Check STONITH enabled (default is true if not explicitly set in modern pacemaker)
        success, output = self._execute_check_cmd(
            "pcs property show stonith-enabled 2>/dev/null", node, method, user
        )
        # If stonith-enabled is explicitly set to false, it's disabled
        # If not set or set to true, it's enabled
        if success:
            if "false" in output.lower():
                status["stonith_enabled"] = False
            else:
                # stonith-enabled defaults to true in pacemaker
                status["stonith_enabled"] = True

        # Check STONITH configured and running
        success, output = self._execute_check_cmd(
            "pcs stonith status 2>/dev/null", node, method, user
        )
        if success:
            if "NO stonith" in output or "no stonith" in output.lower():
                status["stonith_configured"] = False
                # F-18 (re-review 2026-12-17): the ABSENCE of a device
                # is not the stonith-enabled property - overwriting it
                # here turned a read property into 'disabled'. The
                # property keeps its own value; stonith_configured says
                # the device is missing.
            elif "Started" in output:
                status["stonith_configured"] = True
            elif "Stopped" in output or "disabled" in output.lower():
                # STONITH device exists but is disabled/stopped
                status["stonith_configured"] = False
                status["stonith_disabled"] = True
            else:
                status["stonith_configured"] = False

        # Check HANA installed
        success, output = self._execute_check_cmd(
            "ls -d /usr/sap/*/HDB[0-9][0-9] 2>/dev/null | head -1", node, method, user
        )
        status["hana_installed"] = success and "/usr/sap/" in output

        # Check HANA resources
        success, output = self._execute_check_cmd(
            "pcs resource status 2>/dev/null | grep -i saphana", node, method, user
        )
        status["hana_resources"] = success and "SAPHana" in output

    def _execute_check_cmd(self, cmd: str, node: str, method: str, user: str = None) -> tuple:
        """Execute a command on a node and return (success, output).

        All execution is delegated to the executor: SSH as argv lists,
        local commands (tool-authored, from the installation data)
        through the documented local-shell exception.
        """
        try:
            if method == "ssh":
                ssh_user = user or "root"
                logger.debug("Executing: ssh %s@%s %s", ssh_user, node, cmd)
                # executor.run_ssh passes the command verbatim as a single
                # argv element (no quote escaping) and prefixes 'sudo ' for
                # non-root users
                success, output = executor.run_ssh(node, cmd, user=ssh_user, timeout=30)
                logger.debug("Success: %s, Output: %s...", success, output.strip()[:50])
                return success, output.strip()
            if method == "local":
                logger.debug("Executing locally: %s", cmd)
                success, output = executor.run_local_shell(cmd, timeout=30)
                logger.debug("Success: %s, Output: %s...", success, output.strip()[:50])
                return success, output.strip()
            # B8: an empty output, never a message - callers treat any
            # truthy output as command output and would parse it
            logger.debug("unsupported probe method %r on %s", method, node)
            return False, ""
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("probe via %s on %s failed: %s", method, node, e)
            return False, ""

    def check_install_status(self, node: str = None, method: str = "ssh", user: str = None) -> dict:
        """Check installation status on a node (cached per run).

        P2 (review round 2): the full ~15-command probe chain runs once
        per (node, method, user) per run - several call sites (final
        status, report data, next-steps, install guide) used to re-run
        it. Callers get a deep copy so they cannot corrupt the cache;
        ClusterHealthCheck.reset_run_state clears it (C14 wiring).
        """
        import copy

        if not hasattr(self, "_install_status_cache"):
            self._install_status_cache = {}
        key = (node, method, user)
        if key in self._install_status_cache:
            return copy.deepcopy(self._install_status_cache[key])

        status = self._check_install_status_uncached(node, method, user)
        self._install_status_cache[key] = copy.deepcopy(status)
        return status

    def _check_install_status_uncached(
        self, node: str = None, method: str = "ssh", user: str = None
    ) -> dict:
        """
        Check installation status on a node.
        Returns dict with status of each installation step.
        """
        status = make_status_dict(node, method)

        if not node and not self.access_config:
            return status

        # Use first accessible node if not specified
        if not node and self.access_config:
            for n, info in self.access_config.nodes.items():
                if info.get("preferred_method"):
                    node = n
                    method = info.get("preferred_method", "ssh")
                    user = info.get("ssh_user", "root")
                    break

        if not node:
            return status

        status["node"] = node

        # For sosreport mode, use the sosreport-specific method
        if method == "sosreport" and self.access_config:
            node_info = self.access_config.nodes.get(node, {})
            sosreport_path = node_info.get("sosreport_path")
            if sosreport_path:
                return self.check_install_status_sosreport(node, sosreport_path)
            # B8: no sosreport for this node (saved-config round trip,
            # mixed cluster). The live probe chain cannot answer for
            # method 'sosreport'; the tri-state status stays
            # undeterminable instead of reporting every package missing
            # (which advised reinstalling a healthy cluster).
            logger.debug("install status: method 'sosreport' without a sosreport for %s", node)
            return status

        # Per-domain probes (M2): each fills its status keys
        self._probe_packages(status, node, method, user)
        self._probe_services(status, node, method, user)
        self._probe_cluster(status, node, method, user)

        return status
