"""Scenario branches of the next-steps advice.

The golden-text pins (test_next_steps_text.py) freeze the literals;
these tests drive the DECISION branches: packages missing, essential
commands missing, cluster-not-created, cluster-not-running, and the
context-aware critical-hint matrix. Every branch names the actual
fix command the user must run - a wrong scenario guess sends the
user down the wrong recovery path.
"""

from sap_cluster_checks.rules.engine import CheckStatus, Severity

from test_next_steps_text import _R, _check_with


def _three_errors():
    # >= 3 ERROR results with packages installed is the "many errors"
    # scenario that triggers the install-status probe
    return [_R(CheckStatus.ERROR, Severity.CRITICAL, "probe failed") for _ in range(3)]


class TestInstallationAdvice:
    def test_packages_missing_points_to_suggest_install(self, capsys):
        results = [_R(CheckStatus.FAILED, Severity.WARNING, "pacemaker package not found")]
        _check_with(results)._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "INSTALLATION REQUIRED" in out
        assert "--suggest install" in out

    def test_essential_command_missing_points_to_suggest_install(self, capsys):
        results = [_R(CheckStatus.FAILED, Severity.WARNING, "Command 'pcs' not found")]
        check = _check_with(results)
        # a skipped check must not add the 'commands may not be
        # available' line once an essential command is known missing
        check.check_results.append(_R(CheckStatus.SKIPPED, Severity.INFO, "n/a"))
        check._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "INSTALLATION REQUIRED" in out
        assert "Skipped checks" not in out


class TestClusterStateAdvice:
    def test_cluster_not_created_lists_missing_setup_steps(self, capsys):
        check = _check_with(_three_errors())
        check.check_install_status = lambda: {
            "corosync_conf_exists": False,
            "cib_exists": False,
            "hacluster_password": False,
            "pcsd_running": False,
            "nodes_authenticated": False,
        }
        check._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "CLUSTER NOT YET CREATED" in out
        assert "passwd hacluster" in out
        assert "systemctl enable --now pcsd" in out
        assert "pcs host auth <node1> <node2>" in out
        assert "pcs cluster setup <name> <node1> <node2>" in out
        assert "pcs cluster start --all" in out

    def test_cluster_not_created_with_prereqs_done_lists_only_setup(self, capsys):
        # password set, pcsd running, nodes authenticated: only the two
        # cluster-creation steps remain
        check = _check_with(_three_errors())
        check.check_install_status = lambda: {
            "corosync_conf_exists": False,
            "cib_exists": False,
            "hacluster_password": True,
            "pcsd_running": True,
            "nodes_authenticated": True,
        }
        check._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "CLUSTER NOT YET CREATED" in out
        assert "passwd hacluster" not in out
        assert "pcs cluster setup <name> <node1> <node2>" in out

    def test_cluster_not_running_says_start(self, capsys):
        check = _check_with(_three_errors())
        check.check_install_status = lambda: {
            "corosync_conf_exists": True,
            "cib_exists": True,
            "pacemaker_running": False,
        }
        check._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "CLUSTER NOT RUNNING" in out
        assert "pcs cluster start --all" in out
        # not-created and not-running are different scenarios; the
        # advice must not mix them
        assert "CLUSTER NOT YET CREATED" not in out


class TestCriticalHintMatrix:
    def test_every_hint_family_fires_for_its_check_id(self, capsys):
        ids = [
            "CHK_STONITH_ENABLED",
            "CHK_QUORUM",
            "CHK_HADR_HOOK",
            "CHK_RESOURCE_STATUS",
            "CHK_COROSYNC_CONFIG",
        ]
        results = [_R(CheckStatus.FAILED, Severity.CRITICAL, "failed", check_id=cid) for cid in ids]
        _check_with(results)._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "Address STONITH/fencing issues" in out
        assert "Verify quorum configuration" in out
        assert "Fix HA/DR provider hook configuration in global.ini" in out
        assert "Check Pacemaker resource configuration" in out
        assert "Review Corosync configuration" in out

    def test_critical_count_is_reported(self, capsys):
        results = [
            _R(CheckStatus.FAILED, Severity.CRITICAL, "failed", check_id="CHK_OTHER")
            for _ in range(2)
        ]
        _check_with(results)._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "CRITICAL issues found (2)" in out

    def test_warnings_line_reports_the_count(self, capsys):
        results = [
            _R(CheckStatus.FAILED, Severity.WARNING, "degraded", check_id="CHK_OTHER"),
            _R(CheckStatus.FAILED, Severity.WARNING, "degraded", check_id="CHK_OTHER2"),
        ]
        _check_with(results)._print_next_steps({"access": True})
        out = capsys.readouterr().out
        assert "Warnings found (2)" in out

    def test_info_findings_count_as_warnings_like_the_pdf(self, capsys):
        """F-6 (re-review 2026-12-17): the terminal counted warnings
        privately (WARNING only) while the PDF uses the shared rule
        (is_warning_finding_severity: WARNING and INFO) - the terminal
        showed fewer warnings than the report for the same run."""
        results = [
            _R(CheckStatus.FAILED, Severity.WARNING, "degraded", check_id="CHK_A"),
            _R(CheckStatus.FAILED, Severity.INFO, "note", check_id="CHK_B"),
        ]
        _check_with(results)._print_next_steps({"access": True})
        assert "Warnings found (2)" in capsys.readouterr().out
