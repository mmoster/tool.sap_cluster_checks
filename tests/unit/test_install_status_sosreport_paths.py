"""check_install_status_sosreport: the installed-rpms, systemctl, and
unreadable-file paths (coverage round 5).

The existing install-status tests pin the sysinfo.txt fallbacks and
node-list formats; these pin the primary archive sources a standard
sos run carries (installed-rpms, systemctl list-units) and the E1-Rest
contract that an unreadable archive file is skipped with a debug line,
never an aborted status probe.
"""

import logging

from sap_cluster_checks.lib.install_status import InstallStatusMixin

LOGGER = "sap_cluster_checks.lib.install_status"

RPMS_COMPLETE = (
    "corosync-3.1.9-2.el9_6.x86_64\n"
    "pacemaker-2.1.9-1.2.el9_6.x86_64\n"
    "pcs-0.11.9-1.el9.x86_64\n"
    "sap-hana-ha-1.2.10-1.el9_6.noarch\n"
)


def _sosreport(tmp_path, files):
    root = tmp_path / "sosreport-hana-03"
    root.mkdir(parents=True, exist_ok=True)
    for relpath, content in files.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def _status(root):
    return InstallStatusMixin().check_install_status_sosreport("hana-03", str(root))


class TestInstalledRpms:
    def test_complete_package_set(self, tmp_path):
        status = _status(_sosreport(tmp_path, {"installed-rpms": RPMS_COMPLETE}))
        assert status["pacemaker_version"] == "2.1.9"
        assert status["missing_packages"] == []
        assert status["packages_installed"] is True

    def test_missing_pcs_and_sap_agents(self, tmp_path):
        rpms = "corosync-3.1.9-2.el9_6.x86_64\npacemaker-2.1.9-1.2.el9_6.x86_64\n"
        status = _status(_sosreport(tmp_path, {"installed-rpms": rpms}))
        assert status["missing_packages"] == ["pcs", "sap-hana-ha"]
        assert status["packages_installed"] is False


class TestSystemctlAndStonith:
    def test_running_services_from_systemctl_list_units(self, tmp_path):
        units = (
            "corosync.service   loaded active running Corosync Cluster Engine\n"
            "pacemaker.service  loaded active running Pacemaker High Availability\n"
            "pcsd.service       loaded active running PCS GUI and remote configuration\n"
        )
        status = _status(
            _sosreport(tmp_path, {"sos_commands/systemd/systemctl_list-units_--all": units})
        )
        assert status["corosync_running"] is True
        assert status["pacemaker_running"] is True
        assert status["pcsd_running"] is True

    def test_disabled_stonith_and_new_node_format(self, tmp_path):
        pcs = (
            "Cluster name: hana2_cluster\n"
            "  * 2 nodes configured\n"
            "Node hana-03 (1): online\n"
            "Node hana-04 (2): standby\n"
            "stonith-enabled=false\n"
            "  * fence\t(stonith:fence_kubevirt):\t Stopped\n"
            "  * rsc_SAPHanaCon (promotable)\n"
        )
        status = _status(_sosreport(tmp_path, {"sos_commands/pacemaker/pcs_status": pcs}))
        assert status["cluster_configured"] is True
        assert status["cluster_nodes"] == ["hana-03"]
        assert status["standby_nodes"] == ["hana-04"]
        assert status["cluster_online"] is True, (
            "a standby node runs pacemaker and counts as online "
            "(external audit 2026-12-16); only offline breaks it"
        )
        assert status["stonith_enabled"] is False
        assert status["stonith_configured"] is False
        assert status["stonith_disabled"] is True
        assert status["hana_resources"] is True

    def test_proc_mounts_without_usr_sap_directory(self, tmp_path):
        mounts = "/dev/mapper/sap /usr/sap xfs rw 0 0\n"
        status = _status(_sosreport(tmp_path, {"proc/mounts": mounts}))
        assert status["hana_installed"] is True


class TestLiveProbeBranches:
    def _run(self, monkeypatch, responses):
        m = InstallStatusMixin()
        m._install_status_cache = {}
        m.debug = False
        m.access_config = None

        def fake_exec(cmd, node, method, user):
            for needle, resp in responses.items():
                if needle in cmd:
                    return resp
            return True, ""

        monkeypatch.setattr(m, "_execute_check_cmd", fake_exec)
        return m.check_install_status(node="n1", method="ssh")

    def test_unparseable_pacemaker_version_keeps_a_short_raw_value(self, monkeypatch):
        # display-value fallback (not a diagnostic): an unexpected rpm
        # answer is kept, capped for the report's version field
        raw = "pacemaker-custom-build-from-vendor-without-numeric-version"
        status = self._run(monkeypatch, {"rpm -q pacemaker": (True, raw)})
        assert status["pacemaker_version"] == raw[:30]

    def test_bracket_node_lists_and_explicit_stonith_off(self, monkeypatch):
        status = self._run(
            monkeypatch,
            {
                "pcs status nodes": (True, "Online: [ hana-03 ]\nStandby: [ hana-04 ]\n"),
                "stonith-enabled": (True, "stonith-enabled: false"),
                "pcs stonith status": (True, "NO stonith devices and stonith-enabled is not false"),
            },
        )
        assert status["cluster_nodes"] == ["hana-03"]
        assert status["standby_nodes"] == ["hana-04"]
        assert status["stonith_configured"] is False
        assert status["stonith_enabled"] is False


class TestUnreadableArchiveFiles:
    """E1-Rest: every unreadable source is skipped with a debug line;
    the probe still returns a status dict."""

    def test_unreadable_files_degrade_to_debug_lines(self, tmp_path, caplog):
        files = {
            "etc/redhat-release": "Red Hat Enterprise Linux release 9.6\n",
            "installed-rpms": RPMS_COMPLETE,
            "etc/corosync/corosync.conf": "totem {\n cluster_name: hana2\n}\n",
            "sos_commands/pacemaker/pcs_status": "Cluster name: hana2\n",
            "sos_commands/systemd/systemctl_list-units_--all": "pacemaker.service running\n",
            "proc/mounts": "/dev/x /usr/sap xfs rw 0 0\n",
        }
        root = _sosreport(tmp_path, files)
        for relpath in files:
            (root / relpath).chmod(0o000)

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            status = _status(root)

        assert status["node"] == "hana-03"
        assert status["corosync_conf_exists"] is True, "existence needs no read"
        logged = "\n".join(r.getMessage() for r in caplog.records)
        for fragment in (
            "redhat-release failed",
            "installed-rpms for pacemaker failed",
            "corosync.conf cluster-name parse failed",
            "reading installed-rpms failed",
            "pcs status parse",
            "systemctl unit parse failed",
            "proc/mounts hana-install parse failed",
        ):
            assert fragment in logged, f"missing debug line: {fragment}"


class TestF18StonithPropertyVsDevice:
    def test_no_device_does_not_unset_the_property(self, monkeypatch):
        """F-18: 'NO stonith device' overwrote the separately-read
        stonith-enabled property with False - device-absent and
        property-off are different facts."""
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        m = InstallStatusMixin()
        m._install_status_cache = {}
        m.debug = False
        m.access_config = None

        def fake_exec(cmd, node, method, user):
            if "stonith-enabled" in cmd:
                return True, "stonith-enabled: true"
            if "pcs stonith status" in cmd:
                return True, "NO stonith devices and stonith-enabled is not false"
            return True, ""

        monkeypatch.setattr(m, "_execute_check_cmd", fake_exec)
        status = m.check_install_status(node="n1", method="ssh")
        assert status["stonith_enabled"] is True, "the property keeps its own value"
        assert status["stonith_configured"] is False, "the device is absent"
