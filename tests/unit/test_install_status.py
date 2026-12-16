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
        # Nice-to-have (external audit 2026-12-16): a standby node runs
        # pacemaker and counts as online; only offline nodes break
        # 'all nodes online'
        bool(status["cluster_nodes"] or status["standby_nodes"]) and not status["offline_nodes"]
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
        assert result["cluster_online"] is True, (
            "a standby node runs pacemaker and counts as online "
            "(external audit: requiring zero standby nodes made a healthy "
            "cluster show '[--] All nodes online')"
        )
        assert result["cluster_nodes"] == ["node1", "node2"]
        assert result["standby_nodes"] == ["node3"]

    def test_standby_node_space_format(self):
        output = "Pacemaker Nodes:\n Online: node1 node2 node3\n Standby: node4 node5\n"
        result = _parse_node_status(output)
        assert result["cluster_online"] is True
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


def _live_status(monkeypatch, responses, node="node1"):
    """Drive check_install_status over a faked live executor.

    `responses` maps a command substring to (success, output); the first
    matching substring wins, everything else answers (False, "") - the
    honest 'command unavailable' shape.
    """
    from sap_cluster_checks.lib.install_status import InstallStatusMixin

    checker = InstallStatusMixin()

    def fake_exec(cmd, node_, method, user=None):
        for key, resp in responses.items():
            if key in cmd:
                return resp
        return False, ""

    monkeypatch.setattr(checker, "_execute_check_cmd", fake_exec)
    return checker.check_install_status(node=node, method="ssh")


def _all_installed_rpm_output():
    return (
        "pacemaker-2.1.7-5.el9.x86_64\n"
        "corosync-3.1.8-1.el9.x86_64\n"
        "pcs-0.11.8-1.el9.x86_64\n"
        "sap-hana-ha-2.3.0-1.el9.x86_64\n"
    )


RPMS = {"rpm -q pacemaker": (True, _all_installed_rpm_output())}


class TestLiveProbeTruthfulness:
    """Batch 4 (Review Round 2): the live install probes must DETECT the
    broken/misconfigured states - every older bug here claimed a working
    setup from a false-positive substring match.

    C21: cluster_enabled - both units must be enabled, not either one.
    C22: subscription_registered - 'Overall Status: Unknown' is NOT
         registration, and a stray .repo file proves nothing.
    C36: hana_installed - see the sosreport class below (live probe uses
         ls /usr/sap/*/HDB* which is already the honest marker).
    """

    def test_cluster_enabled_probe_requires_both_units(self):
        # negative pin: the shipped probe must demand BOTH units enabled.
        # The logic lives in the remote shell command, so the command
        # text IS the contract: 'grep -q enabled' was satisfied by a
        # single enabled unit while pacemaker sat disabled.
        import inspect

        from sap_cluster_checks.lib import install_status as mod

        # M2: the probe moved into _probe_cluster
        source = inspect.getsource(mod.InstallStatusMixin._probe_cluster)
        # getsource returns the raw file text: the shell escapes appear
        # verbatim
        assert 'grep -c \'^enabled\')\\" = \\"2\\" ]' in source, (
            "the is-enabled probe must count 'enabled' lines for BOTH "
            "corosync and pacemaker, not grep for any single one"
        )

    def test_cluster_enabled_when_both_enabled(self, monkeypatch):
        # runtime: the probe's echo is the contract
        status = _live_status(
            monkeypatch,
            {
                **RPMS,
                "is-enabled corosync pacemaker": (True, "enabled\n"),
            },
        )
        assert status["cluster_enabled"] is True

    def test_cluster_disabled_when_echo_absent(self, monkeypatch):
        # runtime negative: no 'enabled' echo (some unit disabled) -> False
        status = _live_status(
            monkeypatch,
            {
                **RPMS,
                "is-enabled corosync pacemaker": (False, ""),
            },
        )
        assert status["cluster_enabled"] is False

    def test_subscription_unknown_status_is_not_registered(self, monkeypatch):
        # negative: unregistered box - 'Overall Status: Unknown' must not
        # count as registered (the old bare 'Overall Status:' grep did)
        def exec_unknown(cmd, node_, method, user=None):
            if "rpm -q pacemaker" in cmd:
                # HANA/HA packages NOT installed - only then does the
                # subscription probe run (installed packages short-circuit)
                return (
                    True,
                    "package sap-hana-ha is not installed\n"
                    "package resource-agents-sap-hana is not installed\n",
                )
            # simulate an unregistered box: the chain must NOT echo
            # 'registered' for 'Overall Status: Unknown'
            return False, ""

        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        checker = InstallStatusMixin()
        monkeypatch.setattr(checker, "_execute_check_cmd", exec_unknown)
        status = checker.check_install_status(node="node1", method="ssh")
        assert status["subscription_registered"] is not True, (
            "subscription-manager reports 'Overall Status: Unknown' - a "
            "bare 'Overall Status:' grep treated that as registered"
        )

    def test_subscription_probe_has_no_repo_file_fallback(self, monkeypatch):
        # negative pin: a stray .repo file must not prove subscription.
        # The probe command must not contain that fallback clause at all.
        import inspect

        from sap_cluster_checks.lib import install_status as mod

        source = inspect.getsource(mod.InstallStatusMixin._check_install_status_uncached)
        assert "test -f /etc/yum.repos.d" not in source, (
            "the 'test -f *.repo && echo registered' clause claims "
            "subscription from any vendored repo file"
        )

    def test_subscription_probe_matches_only_registered_statuses(self):
        # the shipped status clause must catch Current (and other
        # registered-but-needing-attention states) but not Unknown
        import inspect
        import re

        from sap_cluster_checks.lib import install_status as mod

        source = inspect.getsource(mod.InstallStatusMixin._probe_packages)
        m = re.search(r"Overall Status: \(([^)]*)\)", source)
        assert m, "the status clause must enumerate its accepted statuses"
        for good in ("Overall Status: Current", "Overall Status: Invalid"):
            assert re.search(m.group(0), good), f"{good!r} must count as registered"
        assert not re.search(m.group(0), "Overall Status: Unknown"), (
            "'Overall Status: Unknown' must not count as registered"
        )

    def test_subscription_registered_via_identity(self, monkeypatch):
        # positive: identity information is genuine proof
        status = _live_status(
            monkeypatch,
            {
                **RPMS,
                "system identity": (True, "registered\nsystem identity: 12345\n"),
            },
        )
        assert status["subscription_registered"] is True


class TestSosreportProbeTruthfulness:
    """C20: a STONITH device in Stopped state (with unrelated resources
    Started) is NOT 'configured and running' - the old check matched
    'stonith:' anywhere plus ANY 'Started' line from the full pcs
    status. C36: a /hana/ mount alone (shared filesystem, mounted on
    every node including majority makers) is not a HANA installation -
    /usr/sap/ is the marker, matching the live probe."""

    def _sosreport_with(self, tmp_path, pcs_status=None, proc_mounts=None):
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        pcs_dir = tmp_path / "sos_commands" / "pacemaker"
        pcs_dir.mkdir(parents=True)
        if pcs_status is not None:
            (pcs_dir / "pcs_status_--full").write_text(pcs_status)
        if proc_mounts is not None:
            mnt = tmp_path / "proc"
            mnt.mkdir()
            (mnt / "mounts").write_text(proc_mounts)
        return InstallStatusMixin().check_install_status_sosreport("node1", str(tmp_path))

    def test_stopped_fence_with_started_vip_is_not_configured(self, tmp_path):
        # negative: fence device Stopped, unrelated vip Started
        status = self._sosreport_with(
            tmp_path,
            pcs_status=(
                "Cluster name: clu\n"
                "Full List of Resources:\n"
                "  * rsc_vip_primary\t(ocf:heartbeat:IPaddr2):\t Started node1\n"
                "  * myfence\t(stonith:fence_xvm):\t Stopped node2\n"
            ),
        )
        assert status["stonith_configured"] is False, (
            "the old check matched 'stonith:' + the VIP's 'Started' line "
            "and reported fencing as configured while the fence is down"
        )
        assert status["stonith_disabled"] is True

    def test_started_fence_is_configured(self, tmp_path):
        status = self._sosreport_with(
            tmp_path,
            pcs_status=(
                "Cluster name: clu\n"
                "Full List of Resources:\n"
                "  * myfence\t(stonith:fence_xvm):\t Started node1\n"
            ),
        )
        assert status["stonith_configured"] is True

    def test_hana_shared_mount_is_not_a_hana_install(self, tmp_path):
        # negative: /hana/shared is mounted cluster-wide (majority
        # makers included) - it is not evidence of a local HANA install
        status = self._sosreport_with(
            tmp_path,
            proc_mounts=(
                "/dev/mapper/vg_hana_shared-lv_shared /hana/shared xfs rw,relatime 0 0\n"
                "/dev/mapper/vg01-lv_root / xfs rw,relatime 0 0\n"
            ),
        )
        assert status["hana_installed"] is not True, (
            "any /hana/ mount flipped hana_installed on non-HANA nodes "
            "(majority makers mount the shared filesystem too)"
        )

    def test_usr_sap_mount_is_a_hana_install(self, tmp_path):
        status = self._sosreport_with(
            tmp_path,
            proc_mounts=(
                "/dev/mapper/vg_hana_shared-lv_shared /hana/shared xfs rw,relatime 0 0\n"
                "/dev/mapper/vg01-lv_usrsap /usr/sap xfs rw,relatime 0 0\n"
            ),
        )
        assert status["hana_installed"] is True

    def test_collected_usrsap_with_hdb_dirs_is_installed(self, tmp_path):
        # positive: archive collected /usr/sap/S4D/HDB00 - a real HANA
        # instance
        hdb = tmp_path / "usr" / "sap" / "S4D" / "HDB00"
        hdb.mkdir(parents=True)
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        status = InstallStatusMixin().check_install_status_sosreport("node1", str(tmp_path))
        assert status["hana_installed"] is True

    def test_collected_usrsap_ascs_only_is_not_hana(self, tmp_path):
        # negative: a /usr/sap tree with only an ASCS instance is an app
        # server, not a HANA node
        ascs = tmp_path / "usr" / "sap" / "S4D" / "ASCS00"
        ascs.mkdir(parents=True)
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        status = InstallStatusMixin().check_install_status_sosreport("node1", str(tmp_path))
        assert status["hana_installed"] is not True, (
            "an ASCS-only /usr/sap collection is an app server - only "
            "HDB instance directories prove a HANA installation"
        )
