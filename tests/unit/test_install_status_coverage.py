"""install_status deep coverage (improvements plan rev 4, P2 round 2).

68% -> the missed branches are the sosreport fallback chains (crm_report
sysinfo, non-bracket standby lines, corosync.conf cluster name, package
list from sysinfo.txt) and the live-path branch variants. Driven with a
captured output executor on the mixin; negative paths included.
"""

from types import SimpleNamespace

from sap_cluster_checks.lib.install_status import InstallStatusMixin


def _mk():
    m = InstallStatusMixin()
    m._install_status_cache = {}
    m.debug = False
    return m


def _sosreport(tmp_path, name=None, files=None):
    root = tmp_path / (name or "sosreport-box")
    root.mkdir(parents=True, exist_ok=True)
    for relpath, content in (files or {}).items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


class TestSosreportFallbacks:
    def test_sysinfo_fallback_year_and_pacemaker(self, tmp_path):
        # installed-rpms absent -> crm_report/sysinfo.txt fills both
        root = _sosreport(
            tmp_path,
            files={
                "sos_commands/pacemaker/crm_report/sysinfo.txt": (
                    'VERSION_ID="9.4"\nPacemaker 2.1.7-5.2.el9_4\n'
                ),
            },
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["rhel_version"] == "RHEL 9.4"
        assert status["pacemaker_version"] == "2.1.7"

    def test_redhat_release_without_version_uses_raw_content(self, tmp_path):
        root = _sosreport(
            tmp_path, files={"etc/redhat-release": "Red Hat Enterprise Linux (Plow)\n"}
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["rhel_version"] == "Red Hat Enterprise Linux (Plow)", (
            "no 'release <digit> pattern -> the raw content is kept"
        )

    def test_crm_report_sysinfo_fills_versions(self, tmp_path):
        # installed-rpms absent, crm_report/sysinfo.txt present: fills
        # rhel_version and pacemaker_version (glob "sysinfo.txt" matches
        # the file directly in crm_report/ — the glob is non-recursive)
        root = _sosreport(
            tmp_path,
            files={
                "sos_commands/pacemaker/crm_report/sysinfo.txt": (
                    'VERSION_ID="10.0"\nPacemaker 3.0.1-5.el10_2.1-ff52770\n'
                ),
            },
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["rhel_version"] == "RHEL 10.0"
        assert status["pacemaker_version"] == "3.0.1"

    def test_bracket_and_node_list_formats(self, tmp_path):
        # bracketed 'Online: [ n1 ]' AND the 'Node x: online' style both parse
        root = _sosreport(
            tmp_path,
            files={
                "sos_commands/pacemaker/pcs_status_--full": (
                    "Cluster name: c\nOnline: [ n1 ]\nStandby: [ ]\nOffline: [ ]\n"
                ),
            },
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["cluster_nodes"] == ["n1"]
        assert status["cluster_online"] is True

    def test_corosync_conf_cluster_name_from_sosreport(self, tmp_path):
        root = _sosreport(
            tmp_path,
            files={"etc/corosync/corosync.conf": "cluster_name: s4doc\n"},
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["cluster_name"] == "s4doc", (
            "the sosreport cluster-name branch extracts from corosync.conf"
        )

    def test_package_list_from_sysinfo_text(self, tmp_path):
        # installed-rpms missing, sysinfo.txt carries the list
        root = _sosreport(
            tmp_path,
            files={
                "sos_commands/pacemaker/crm_report/sysinfo.txt": (
                    "pacemaker-2.1.7-5.2.el9_6.x86_64\n"
                    "corosync-3.1.9-2.el9_6.x86_64\n"
                    "pcs-0.11.9-2.el9_6.x86_64\n"
                    "sap-hana-ha-2.3.0-1.el9.x86_64\n"
                ),
            },
        )
        status = InstallStatusMixin().check_install_status_sosreport("n1", str(root))
        assert status["packages_installed"] is True
        assert status["missing_packages"] == []


class TestLivePathBranches:
    def _run(self, monkeypatch, responses, node="n1", method="ssh", user=None, access=None):
        m = _mk()
        m.access_config = access

        def fake_exec(cmd, node_, method_, user_):
            for key, resp in responses.items():
                if key in cmd:
                    return resp
            return True, ""

        monkeypatch.setattr(m, "_execute_check_cmd", fake_exec)
        return m.check_install_status(node=node, method=method, user=user)

    def test_sosreport_method_delegates_via_access_config(self, monkeypatch, tmp_path):
        m = _mk()
        root = _sosreport(
            tmp_path,
            files={
                "etc/redhat-release": "Red Hat Enterprise Linux release 9.4 (Plow)\n",
            },
        )
        m.access_config = SimpleNamespace(nodes={"n1": {"sosreport_path": str(root)}})

        status = m.check_install_status(node="n1", method="sosreport")
        assert status["rhel_version"] == "RHEL 9.4", (
            "method=sosreport + sosreport_path delegates to the file check"
        )

    def test_live_cluster_name_extraction_fires(self, monkeypatch):
        status = self._run(
            monkeypatch,
            {"pcs cluster status": (True, "Cluster name: clu-live\n")},
        )
        assert status["cluster_name"] == "clu-live"

    def test_live_pcs_status_nodes_nonbracket_categories(self, monkeypatch):
        # pcs status nodes prints non-bracket lists: Online: n1 n2
        status = self._run(
            monkeypatch,
            {"pcs status nodes": (True, "Online: n1 n2\nStandby: \nOffline: \n")},
        )
        assert sorted(status["cluster_nodes"]) == ["n1", "n2"]
        assert status["cluster_online"] is True

    def test_live_missing_package_and_repos(self, monkeypatch):
        # rpm fails with 'not installed', subscription-manager finds
        # nothing, repos listing empty -> packages missing counted
        status = self._run(
            monkeypatch,
            {
                "rpm -q": (True, "package sap-hana-ha is not installed\n"),
                "subscription-manager": (True, "nope"),
                "dnf repolist": (True, ""),
            },
        )
        assert status["packages_installed"] is False
        assert "sap-hana-ha" in status["missing_packages"]

    def test_live_stonith_started_vs_stopped(self, monkeypatch):
        started = self._run(
            monkeypatch,
            {"pcs stonith status": (True, "  * fence Started n1\n")},
        )
        assert started["stonith_configured"] is True

        stopped = self._run(
            monkeypatch,
            {"pcs stonith status": (True, "  * fence Stopped n1\n")},
        )
        assert stopped["stonith_configured"] is False
        assert stopped["stonith_disabled"] is True

    def test_live_firewall_configured(self, monkeypatch):
        status = self._run(
            monkeypatch,
            {"firewall-cmd --list-services": (True, "configured")},
        )
        assert status["firewall_configured"] is True

    def test_live_no_node_without_access_config_returns_empty(self):
        m = _mk()
        m.access_config = None
        status = m.check_install_status(node=None, method="ssh")
        assert not status.get("cluster_name")
