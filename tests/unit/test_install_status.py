"""Tests for install_status package detection and node status parsing."""

import re

from sap_cluster_checks.lib.install_checks import make_status_dict


def _parse_node_status(output):
    """Simulate the node status parsing from InstallStatusMixin (SSH path)."""
    status = make_status_dict("test", "ssh")
    for category, key in [
        ("Online", "cluster_nodes"),
        ("Standby", "standby_nodes"),
        ("Offline", "offline_nodes"),
    ]:
        match = re.search(rf"{category}:\s*\[\s*(.*?)\s*\]", output)
        if match:
            status[key] = [n.strip() for n in match.group(1).split() if n.strip()]
        else:
            match = re.search(rf"{category}:[ \t]*(.+?)(?:\n|$)", output)
            if match:
                status[key] = [
                    n.strip() for n in match.group(1).split() if n.strip() and ":" not in n
                ]
    status["cluster_online"] = (
        bool(status["cluster_nodes"])
        and not status["standby_nodes"]
        and not status["offline_nodes"]
    )
    return status


class TestNodeStatusParsing:
    """Test node status parsing handles standby/offline nodes correctly."""

    def test_all_nodes_online_bracket_format(self):
        output = "Pacemaker Nodes:\n Online: [ node1 node2 node3 ]\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is True
        assert result["cluster_nodes"] == ["node1", "node2", "node3"]
        assert result["standby_nodes"] == []

    def test_standby_node_bracket_format(self):
        output = "Pacemaker Nodes:\n Online: [ node1 node2 ]\n Standby: [ node3 ]\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is False
        assert result["cluster_nodes"] == ["node1", "node2"]
        assert result["standby_nodes"] == ["node3"]

    def test_standby_node_space_format(self):
        output = "Pacemaker Nodes:\n Online: node1 node2 node3\n Standby: node4 node5\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is False
        assert result["cluster_nodes"] == ["node1", "node2", "node3"]
        assert result["standby_nodes"] == ["node4", "node5"]

    def test_offline_node(self):
        output = "Pacemaker Nodes:\n Online: [ node1 ]\n Offline: [ node2 ]\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is False
        assert result["offline_nodes"] == ["node2"]

    def test_no_nodes_online(self):
        output = "Pacemaker Nodes:\n Offline: [ node1 node2 ]\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is False
        assert result["cluster_nodes"] == []

    def test_empty_standby_not_parsed_as_nodes(self):
        """Regression: empty Standby/Offline must not cross newlines into
        'Standby with resource(s)...' or 'Pacemaker Remote Nodes:' headers."""
        output = (
            "Pacemaker Nodes:\n"
            " Online: dc1hana1 dc1hana2 dc2hana1 dc2hana2 dc3mm\n"
            " Standby:\n"
            " Standby with resource(s) running on them:\n"
            " Maintenance:\n"
            " Offline:\n"
            "Pacemaker Remote Nodes:\n"
            " Online:\n"
            " Standby:\n"
            " Standby with resource(s) running on them:\n"
            " Maintenance:\n"
            " Offline:\n"
        )
        result = _parse_node_status(output)
        assert result["cluster_online"] is True
        assert result["cluster_nodes"] == [
            "dc1hana1",
            "dc1hana2",
            "dc2hana1",
            "dc2hana2",
            "dc3mm",
        ]
        assert result["standby_nodes"] == []
        assert result["offline_nodes"] == []


def _parse_rpm_output(output):
    """Simulate the package detection logic from InstallStatusMixin.check_install_status."""
    required_packages = ["pacemaker", "corosync", "pcs"]
    sap_packages = [
        "sap-hana-ha",
        "resource-agents-sap-hana",
        "resource-agents-sap-hana-scaleout",
    ]
    missing_packages = []

    if output:
        lines = output.strip().splitlines()
        for pkg in required_packages:
            installed = any(
                line.startswith(f"{pkg}-") and "is not installed" not in line for line in lines
            )
            if not installed:
                missing_packages.append(pkg)
        sap_pkg_found = any(
            any(line.startswith(f"{pkg}-") and "is not installed" not in line for line in lines)
            for pkg in sap_packages
        )
        if not sap_pkg_found:
            missing_packages.append("sap-hana-ha")
        packages_installed = len(missing_packages) == 0
    else:
        packages_installed = False
        missing_packages = required_packages + ["sap-hana-ha"]

    return {
        "packages_installed": packages_installed,
        "missing_packages": missing_packages,
    }


class TestPackageDetection:
    def test_all_packages_installed(self):
        rpm_out = (
            "pacemaker-2.1.7-5.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.7-2.el9.x86_64\n"
            "sap-hana-ha-1.0.2-3.el9.x86_64\n"
            "package resource-agents-sap-hana is not installed\n"
            "package resource-agents-sap-hana-scaleout is not installed\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is True
        assert len(result["missing_packages"]) == 0

    def test_pacemaker_not_installed(self):
        rpm_out = (
            "package pacemaker is not installed\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.7-2.el9.x86_64\n"
            "sap-hana-ha-1.0.2-3.el9.x86_64\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is False
        assert "pacemaker" in result["missing_packages"]

    def test_no_sap_package_installed(self):
        rpm_out = (
            "pacemaker-2.1.7-5.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.7-2.el9.x86_64\n"
            "package sap-hana-ha is not installed\n"
            "package resource-agents-sap-hana is not installed\n"
            "package resource-agents-sap-hana-scaleout is not installed\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is False
        assert "sap-hana-ha" in result["missing_packages"]

    def test_legacy_resource_agents_detected(self):
        rpm_out = (
            "pacemaker-2.1.7-5.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.7-2.el9.x86_64\n"
            "package sap-hana-ha is not installed\n"
            "resource-agents-sap-hana-0.162.3-1.el9.x86_64\n"
            "package resource-agents-sap-hana-scaleout is not installed\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is True

    def test_scaleout_agents_detected(self):
        rpm_out = (
            "pacemaker-2.1.7-5.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.7-2.el9.x86_64\n"
            "package sap-hana-ha is not installed\n"
            "package resource-agents-sap-hana is not installed\n"
            "resource-agents-sap-hana-scaleout-0.180.0-1.el9.x86_64\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is True

    def test_empty_output_marks_not_installed(self):
        result = _parse_rpm_output("")
        assert result["packages_installed"] is False
        assert len(result["missing_packages"]) == 4

    def test_no_false_positive_from_substring_match(self):
        """Ensure 'pcs' doesn't match inside 'resource-agents-sap-hana-scaleout'."""
        rpm_out = (
            "pacemaker-2.1.7-5.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "package pcs is not installed\n"
            "sap-hana-ha-1.0.2-3.el9.x86_64\n"
        )
        result = _parse_rpm_output(rpm_out)
        assert result["packages_installed"] is False
        assert "pcs" in result["missing_packages"]


class TestSosreportOfflineNodes:
    """C3 (Review Round 2): the sosreport install-status path must parse
    'Offline:' - otherwise a cluster with offline nodes is reported as
    'all nodes online'. Shapes from the corpus:

    - bracket form (pcs status nodes): 'Offline: [ node3 ]'
    - non-bracket form: 'Offline: node3'
    - RHEL 10 'pcs status --full' Node List: '* Node tdc1hana01 (1): online'
      with offline peers as '* Node X (N): offline'
    - PCSD Status lines ('tdc1hana01: Online') are pcsd daemon states and
      must never be counted as cluster node states.
    """

    def _status(self, tmp_path, pcs_status_text, filename="pcs_status_--full"):
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        pcs_dir = tmp_path / "sos_commands" / "pacemaker"
        pcs_dir.mkdir(parents=True)
        (pcs_dir / filename).write_text(pcs_status_text)
        return InstallStatusMixin().check_install_status_sosreport("node1", str(tmp_path))

    def test_offline_bracket_format_breaks_cluster_online(self, tmp_path):
        status = self._status(
            tmp_path,
            "Cluster name: test\nPacemaker Nodes:\n Online: [ node1 node2 ]\n Offline: [ node3 ]\n",
        )
        assert status["offline_nodes"] == ["node3"], (
            "the sosreport path must parse 'Offline: [ ... ]' like the live path does"
        )
        assert status["cluster_online"] is False, (
            "a cluster with an offline node must not be reported as 'all nodes online'"
        )

    def test_offline_nonbracket_format_parsed(self, tmp_path):
        status = self._status(
            tmp_path,
            "Cluster name: test\n Online: node1 node2\n Standby: \n Offline: node3\n",
        )
        assert status["offline_nodes"] == ["node3"]
        assert status["cluster_online"] is False

    def test_rhel10_node_list_offline_variant(self, tmp_path):
        # RHEL 10 'pcs status --full' shape (TDC capture, 2026-12-11):
        # Node List lines carry the cluster node state, PCSD Status lines
        # below must not be mistaken for them.
        status = self._status(
            tmp_path,
            "Cluster name: tdc\n"
            "  * 7 nodes configured\n"
            "\n"
            "Node List:\n"
            "  * Node tdc1hana01 (1): online, feature set 3.20.1\n"
            "  * Node tdc2hana01 (4): online, feature set 3.20.1\n"
            "  * Node tdcmm01 (7): offline\n"
            "\n"
            "PCSD Status:\n"
            "  tdc1hana01: Online\n"
            "  tdcmm01: Online\n",
        )
        assert status["cluster_nodes"] == ["tdc1hana01", "tdc2hana01"]
        assert status["offline_nodes"] == ["tdcmm01"], (
            "'Node X (N): offline' lines must populate offline_nodes"
        )
        assert status["cluster_online"] is False

    def test_all_online_stays_online(self, tmp_path):
        # regression guard: an all-online cluster must stay 'online' after
        # the Offline parsing is added - including on the RHEL 10 shape,
        # where PCSD Status lines must not create phantom offline entries
        status = self._status(
            tmp_path,
            "Cluster name: tdc\n"
            "Node List:\n"
            "  * Node tdc1hana01 (1): online\n"
            "  * Node tdcmm01 (7): online\n"
            "\n"
            "PCSD Status:\n"
            "  tdc1hana01: Online\n"
            "  tdcmm01: Online\n",
        )
        assert status["cluster_nodes"] == ["tdc1hana01", "tdcmm01"]
        assert status["offline_nodes"] == []
        assert status["cluster_online"] is True
