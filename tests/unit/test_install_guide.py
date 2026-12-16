"""Unit tests for lib/install_guide.py.

The step decision logic is extracted into pure functions
(determine_needed_steps, select_check_target) and tested directly;
the print rendering is pinned with capsys over a minimal host object
(check_install_status is faked - no node is contacted).
"""

from types import SimpleNamespace

from sap_cluster_checks.lib.install_guide import (
    InstallGuideMixin,
    determine_needed_steps,
    select_check_target,
)


class _Host(InstallGuideMixin):
    """Minimal host: access config + faked install status probe."""

    def __init__(self, status=None, nodes=None):
        self.access_config = SimpleNamespace(nodes=nodes if nodes is not None else {})
        self._status = status
        self._get_rhel_major = lambda: 9  # real impl returns int

    def check_install_status(self, node, method, user):
        return self._status


def _full_status(**overrides):
    """A fully installed, running, healthy cluster - no steps needed."""
    status = {
        "subscription_registered": True,
        "firewall_configured": True,
        "packages_installed": True,
        "missing_packages": [],
        "hacluster_password": True,
        "pcsd_running": True,
        "pcsd_enabled": True,
        "nodes_authenticated": True,
        "cluster_name": "s4h-cluster",
        "corosync_conf_exists": True,
        "cib_exists": True,
        "cluster_configured": True,
        "corosync_running": True,
        "pacemaker_running": True,
        "cluster_enabled": True,
        "cluster_online": True,
        "cluster_nodes": ["hana-03", "hana-04"],
        "standby_nodes": [],
        "offline_nodes": [],
        "stonith_enabled": True,
        "stonith_configured": True,
        "hana_installed": True,
        "hana_resources": True,
    }
    status.update(overrides)
    return status


# --------------------------------------------------------------------------
# determine_needed_steps (pure decision matrix)
# --------------------------------------------------------------------------


def test_complete_cluster_needs_nothing():
    assert determine_needed_steps(_full_status()) == []


def test_fresh_nodes_need_all_phase_one():
    status = _full_status(
        cluster_configured=False,
        pacemaker_running=False,
        corosync_running=False,
        cluster_online=False,
        subscription_registered=False,
        firewall_configured=False,
        packages_installed=False,
        hacluster_password=False,
        pcsd_running=False,
        nodes_authenticated=False,
        hana_installed=False,
    )
    assert determine_needed_steps(status) == [
        "subscription",
        "firewall",
        "packages",
        "hacluster",
        "pcsd",
    ]


def test_running_cluster_never_revisits_prerequisites():
    """A running cluster proves phase 1 done even if those probes read
    False (e.g. an offline subscription check after the fact)."""
    status = _full_status(
        subscription_registered=False,
        firewall_configured=False,
        packages_installed=False,
        hacluster_password=False,
        nodes_authenticated=False,
        stonith_enabled=False,
    )
    assert determine_needed_steps(status) == ["stonith"]


def test_authenticate_offered_when_pcsd_up_but_nodes_unknown():
    status = _full_status(
        cluster_configured=False,
        pacemaker_running=False,
        corosync_running=False,
        cluster_online=False,
        nodes_authenticated=False,
        hana_installed=False,
    )
    assert "authenticate" in determine_needed_steps(status)
    assert "cluster_setup" not in determine_needed_steps(status)


def test_cluster_setup_offered_when_authenticated_but_absent():
    status = _full_status(
        cluster_configured=False,
        pacemaker_running=False,
        corosync_running=False,
        cluster_online=False,
        hana_installed=False,
    )
    steps = determine_needed_steps(status)
    assert steps == ["cluster_setup"]


def test_cluster_start_when_configured_but_corosync_down():
    status = _full_status(corosync_running=False)
    assert determine_needed_steps(status) == ["cluster_start"]


def test_stonith_and_hana_steps_gated_on_cluster_online():
    status = _full_status(stonith_enabled=False, hana_resources=False)
    assert determine_needed_steps(status) == ["stonith", "hana"]

    # Asymmetry is deliberate: stonith needs a reachable cluster to
    # configure, HANA resources can be prepared offline
    offline = _full_status(stonith_enabled=False, hana_resources=False, cluster_online=False)
    assert determine_needed_steps(offline) == ["hana"]


def test_unknown_none_never_triggers_a_step():
    """None = probe could not run; only a checked False suggests work."""
    status = _full_status(
        cluster_configured=False,
        pacemaker_running=False,
        corosync_running=False,
        cluster_online=False,
        subscription_registered=None,
        firewall_configured=None,
        packages_installed=None,
        hacluster_password=None,
        pcsd_running=None,
        nodes_authenticated=None,
        hana_installed=None,
    )
    assert determine_needed_steps(status) == []


# --------------------------------------------------------------------------
# select_check_target (pure)
# --------------------------------------------------------------------------


def test_select_check_target_from_access_config():
    assert select_check_target(None) == (None, "ssh", "root")

    empty = SimpleNamespace(nodes={})
    assert select_check_target(empty) == (None, "ssh", "root")

    unreachable = SimpleNamespace(nodes={"n1": {"preferred_method": None}})
    assert select_check_target(unreachable) == (None, "ssh", "root")

    nodes = {
        "n1": {"preferred_method": None},
        "n2": {"preferred_method": "ssh", "ssh_user": "sapadm"},
        "n3": {"preferred_method": "sosreport"},
    }
    assert select_check_target(SimpleNamespace(nodes=nodes)) == ("n2", "ssh", "sapadm")

    sparse = {"n1": {"preferred_method": "ansible"}}
    assert select_check_target(SimpleNamespace(nodes=sparse)) == ("n1", "ansible", "root")


# --------------------------------------------------------------------------
# print_dynamic_install_guide rendering (capsys)
# --------------------------------------------------------------------------


def test_guide_without_accessible_nodes_shows_full_guide(capsys):
    host = _Host(nodes={})
    host.print_dynamic_install_guide()
    out = capsys.readouterr().out
    assert "[WARNING] No accessible nodes found. Showing full guide." in out


def test_guide_local_and_ssh_headers(tmp_path, capsys):
    local = _Host(status=_full_status(), nodes={"thishost": {"preferred_method": "local"}})
    local.print_dynamic_install_guide()
    assert "Checking: LOCAL execution (this machine)" in capsys.readouterr().out

    ssh = _Host(
        status=_full_status(), nodes={"hana-03": {"preferred_method": "ssh", "ssh_user": "root"}}
    )
    ssh.print_dynamic_install_guide()
    assert "Checking: hana-03 via SSH (user=root)" in capsys.readouterr().out


def test_guide_all_steps_completed(capsys):
    host = _Host(status=_full_status())
    host.print_dynamic_install_guide(node="hana-03")
    out = capsys.readouterr().out
    assert "All installation steps completed!" in out
    assert "NEXT STEP" not in out


def test_guide_fresh_install_starts_with_subscription(capsys):
    status = _full_status(
        cluster_configured=False,
        pacemaker_running=False,
        corosync_running=False,
        cluster_online=False,
        subscription_registered=False,
        firewall_configured=False,
        packages_installed=False,
        missing_packages=["pacemaker", "pcs"],
        hacluster_password=False,
        pcsd_running=False,
        nodes_authenticated=False,
        hana_installed=False,
        stonith_enabled=None,
    )
    host = _Host(status=status)
    host.print_dynamic_install_guide(node="hana-03")
    out = capsys.readouterr().out

    assert "NEXT STEP: SUBSCRIPTION" in out
    assert "Remaining steps (5): subscription, firewall, packages, hacluster, pcsd" in out
    # Step numbering follows the needed steps, and the missing package
    # list flows into the packages step text
    assert "STEP 1: REGISTER SUBSCRIPTION" in out
    assert "STEP 3: INSTALL CLUSTER PACKAGES" in out
    assert "dnf install -y pacemaker pcs" in out
    # Unknown (None) statuses render as [?], missing packages are listed
    assert "[?] STONITH enabled" in out
    assert "Missing: pacemaker, pcs" in out
    # No dead cluster_enable step block is ever printed
    assert "ENABLE CLUSTER ON BOOT" not in out


def test_guide_stopped_cluster_prompts_start_and_fencing(capsys):
    status = _full_status(
        pacemaker_running=False,
        corosync_running=False,
        cluster_enabled=False,
        stonith_enabled=False,
    )
    host = _Host(status=status)
    host.print_dynamic_install_guide(node="hana-03")
    out = capsys.readouterr().out

    assert "CLUSTER NOT RUNNING" in out
    assert "pcs cluster start --all" in out
    assert "NEXT STEP: CLUSTER START" in out
    assert "Remaining steps (2): cluster_start, stonith" in out
    assert "STEP 2: CONFIGURE STONITH/FENCING" in out
    assert "Cluster enabled on boot (optional)" in out


def test_guide_online_footnote_and_standby_lists(capsys):
    status = _full_status(
        standby_nodes=["hana-04"],
        offline_nodes=["hana-05"],
    )
    host = _Host(status=status)
    host.print_dynamic_install_guide(node="hana-03")
    out = capsys.readouterr().out
    assert "Online: hana-03, hana-04" in out
    assert "Standby: hana-04" in out
    assert "Offline: hana-05" in out
    assert "Run health check to verify configuration" in out


class TestClusterSetupPcsSyntax:
    """C40 (Review Round 2): the guide's cluster-setup example drifted
    from the installation text - obsolete pcs spellings (role=Slave,
    'with master') and a colocation score of 4000 that no captured
    cluster uses. The guide must match installation.py, the reference
    walkthrough (modern pcs: Unpromoted/Promoted, colocation 2000 -
    the score seen in every real capture)."""

    def test_guide_uses_modern_role_spelling(self):
        import inspect

        from sap_cluster_checks.lib import guide_blocks, install_guide

        # M1.5: the command text lives in guide_blocks now
        source = inspect.getsource(guide_blocks) + inspect.getsource(install_guide)
        assert "role=Slave" not in source, (
            "pacemaker/pcs spells the states Unpromoted/Promoted since "
            "RHEL 8; Slave/Master are the removed legacy spellings"
        )
        assert "with master " not in source
        assert "role=Unpromoted" in source
        assert "with Promoted " in source

    def test_guide_colocation_score_matches_reference_and_reality(self):
        import inspect

        from sap_cluster_checks.lib import guide_blocks

        source = inspect.getsource(guide_blocks)
        assert "with Promoted SAPHana_<SID>_<INST>-clone 2000" in source, (
            "every captured cluster colocation uses score 2000; the "
            "guide's 4000 was unsupported by any real configuration"
        )


class TestSuggestionsAreData:
    """M2 (five-pillar review): the suggestion text lives in
    guides/suggestions/*.txt; print_suggestions renders from there."""

    STEPS = ["access", "config", "pacemaker", "sap", "install"]

    def test_every_step_file_exists_and_renders(self, capsys):
        from sap_cluster_checks.lib.installation import print_suggestions

        for step in self.STEPS:
            print_suggestions(step, 9)
            out = capsys.readouterr().out
            assert len(out) > 500, f"{step} rendered suspiciously short"
            assert "No suggestions available" not in out

    def test_no_unreplaced_placeholders_survive(self, capsys):
        from sap_cluster_checks.lib.installation import print_suggestions

        for step in self.STEPS + ["all"]:
            print_suggestions(step, 9)
            out = capsys.readouterr().out
            for token in (
                "{STONITH_OPTION_B}",
                "{SAPHANA_RESOURCES}",
                "{url_scale_up}",
                "{url_scale_out}",
                "{rhel_major}",
            ):
                assert token not in out, f"{step}: placeholder {token} unreplaced"

    def test_unknown_step_keeps_the_old_fallback(self, capsys):
        from sap_cluster_checks.lib.installation import print_suggestions

        print_suggestions("does-not-exist")
        assert "No suggestions available for 'does-not-exist'" in capsys.readouterr().out

    def test_rhel_version_changes_the_doc_urls(self, capsys):
        from sap_cluster_checks.lib import installation
        from sap_cluster_checks.lib.installation import print_suggestions

        print_suggestions("install", 8)
        out8 = capsys.readouterr().out
        print_suggestions("install", 9)
        out9 = capsys.readouterr().out
        assert "(RHEL 8):" in out8 and "(RHEL 9):" in out9
        assert installation.get_redhat_doc_urls(8)["sap_scale_up"] in out8
        assert installation.get_redhat_doc_urls(9)["sap_scale_up"] in out9
        assert (
            installation.get_redhat_doc_urls(8)["sap_scale_up"]
            != installation.get_redhat_doc_urls(9)["sap_scale_up"]
        )

    def test_canonical_blocks_are_in_the_rendered_install_guide(self, capsys):
        from sap_cluster_checks.lib.installation import print_suggestions

        print_suggestions("install", 9)
        out = capsys.readouterr().out
        assert "promoted-max=1" in out
        assert "symmetrical=false" in out
        assert "with Promoted SAPHana_<SID>_<INST>-clone 2000" in out
        assert "OPTION B: Test/Dev cluster" in out
