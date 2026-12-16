"""Wrong-verdict blockers from the 2026-12-16 five-pillar review
(review/CODE_REVIEW_2026-12-16.md): B1, B2, B8, B9, B10, B11."""

import contextlib
import io
import logging
import re
from types import SimpleNamespace

import pytest

from sap_cluster_checks.lib import drift_report, run_summary
from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity


# ── B1: a transport failure is not a cluster verdict ──────────────────


def _disc(tmp_path, monkeypatch, run_ssh_result=None):
    import sap_cluster_checks.executor as ex
    from sap_cluster_checks.access.discover_access import AccessDiscovery

    if run_ssh_result is not None:
        monkeypatch.setattr(ex, "run_ssh", lambda *a, **kw: run_ssh_result)
    return AccessDiscovery(config_dir=str(tmp_path))


class TestB1TransportFailure:
    def test_timeout_is_undeterminable_not_stopped(self, tmp_path, monkeypatch):
        disc = _disc(tmp_path, monkeypatch, (False, "Command timed out after 7s"))
        pm, cs, msg = disc.check_cluster_services_running("hana-03", "root")
        assert (pm, cs) == (False, False)
        assert msg.startswith("Could not check service status on hana-03")
        assert "timed out" in msg
        assert "NOT running" not in msg

    def test_probe_failure_is_logged(self, tmp_path, monkeypatch, caplog):
        import sap_cluster_checks.executor as ex

        def boom(*a, **kw):
            raise OSError("network unreachable")

        monkeypatch.setattr(ex, "run_ssh", boom)
        disc = _disc(tmp_path, monkeypatch)
        with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.access.ssh_discovery"):
            _, _, msg = disc.check_cluster_services_running("hana-03", "root")
        assert "network unreachable" in msg
        assert "network unreachable" in caplog.text

    def test_local_probe_failure_is_logged_too(self, tmp_path, monkeypatch, caplog):
        import sap_cluster_checks.executor as ex

        monkeypatch.setattr(ex, "run_local_shell", lambda *a, **kw: (False, "boom"))
        disc = _disc(tmp_path, monkeypatch)
        with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.access.ssh_discovery"):
            _, _, msg = disc.check_cluster_services_running()
        assert msg.startswith("Could not check service status locally")
        assert "boom" in caplog.text

    def test_healthy_answer_still_parsed(self, tmp_path, monkeypatch):
        disc = _disc(tmp_path, monkeypatch, (True, "active\nactive\n"))
        assert disc.check_cluster_services_running("hana-03", "root") == (
            True,
            True,
            "Cluster services running",
        )

    def test_discovery_does_not_advise_starting_a_reachable_cluster(
        self, tmp_path, monkeypatch, capsys
    ):
        """The caller must not print 'pcs cluster start --all' when the
        probe itself failed (B1's user-visible half)."""
        disc = _disc(tmp_path, monkeypatch)
        monkeypatch.setattr(
            disc,
            "check_cluster_services_running",
            lambda *a, **kw: (False, False, "Could not check service status on hana-03: timed out"),
        )
        monkeypatch.setattr(disc, "discover_cluster_name", lambda *a, **kw: "clu")
        monkeypatch.setattr(
            disc, "get_nodes_from_corosync_conf", lambda *a, **kw: ["hana-03", "hana-04"]
        )
        monkeypatch.setattr(disc, "discover_hana_info", lambda *a, **kw: {})
        cluster_name, nodes = disc.discover_cluster_nodes("hana-03")
        out = capsys.readouterr().out
        assert "no verdict about the cluster state" in out
        assert "pcs cluster start --all" not in out
        assert nodes == ["hana-03", "hana-04"]


# ── B2: one cluster-type rule, no drift ───────────────────────────────


class TestB2ClusterTypeRule:
    @pytest.mark.parametrize(
        "raw,expected",
        [("3", "Scale-Up"), ("4", "Scale-Out"), (None, "Scale-Up"), ("two", "Scale-Up")],
    )
    def test_shared_helper_matches_the_handler(self, raw, expected, caplog):
        from sap_cluster_checks.rules.handlers.detection import (
            IS_SCALE_OUT_MIN_CLONE_MAX,
            cluster_type_from_clone_max,
        )

        with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.rules.handlers.detection"):
            assert cluster_type_from_clone_max(raw) == expected
        assert IS_SCALE_OUT_MIN_CLONE_MAX == 4
        if raw == "two":
            assert "unreadable clone-max 'two', assuming 2 (Scale-Up)" in caplog.text

    def test_report_fallback_agrees_with_the_check(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        check.access_config = None
        check.check_results = []  # no CHK_CLUSTER_TYPE result -> fallback
        check._extract_cluster_config = lambda name: {"clone_max": 3}
        data = check._build_cluster_report_data(cluster_name="clu")
        assert data.cluster_type == "Scale-Up", "clone_max 3 must be Scale-Up everywhere"


# ── B8: method 'sosreport' without a sosreport stays undeterminable ───


class TestB8SosreportWithoutPath:
    def _status(self, node_info):
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        isc = InstallStatusMixin()
        isc.access_config = SimpleNamespace(nodes={"n1": node_info})
        return isc._check_install_status_uncached("n1", "sosreport", "root")

    def test_no_sosreport_leaves_everything_undeterminable(self):
        status = self._status({"preferred_method": "sosreport", "sosreport_path": None})
        assert status["packages_installed"] is None
        assert status["subscription_registered"] is None
        assert status.get("missing_packages") in (None, [])

    def test_never_advises_reinstall_of_a_healthy_cluster(self):
        from sap_cluster_checks.lib.install_checks import evaluate_install_steps

        status = self._status({"preferred_method": "sosreport"})
        _, _, unknown = evaluate_install_steps(status)
        assert unknown >= 1, "undeterminable, not 'everything missing'"

    def test_unsupported_method_returns_empty_output(self, monkeypatch):
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        checker = InstallStatusMixin()
        monkeypatch.setattr(checker, "_execute_check_cmd", lambda *a: (False, ""))
        ok, output = checker._execute_check_cmd("rpm -q x", "n1", "carrier-pigeon", "root")
        assert (ok, output) == (False, "")
        ok, output = InstallStatusMixin._execute_check_cmd(
            checker, "rpm -q x", "n1", "carrier-pigeon", "root"
        )
        assert (ok, output) == (False, ""), "B8: no truthy message in the output slot"


# ── B9: the repo probe must not match 'Red Ha t' ──────────────────────


class TestB9RepoProbe:
    def _pattern(self):
        src = open("sap_cluster_checks/lib/install_status.py").read()
        line = next(ln for ln in src.splitlines() if "dnf repolist" in ln)
        return re.search(r"grep -iE '([^']+)'", line).group(1)

    def test_bare_ha_alternative_is_gone(self):
        pattern = self._pattern()
        assert pattern == "highavailability|sap"

    @pytest.mark.parametrize(
        "line,match",
        [
            ("rhel-9-for-x86_64-highavailability-rpms", True),
            ("rhel-9-for-x86_64-sap-solutions-sp-rpms", True),
            ("Red Hat Enterprise Linux for x86_64", False),
        ],
    )
    def test_pattern_semantics(self, line, match):
        assert bool(re.search(self._pattern(), line, re.IGNORECASE)) is match


# ── B10: pacemaker-libs is not pacemaker ──────────────────────────────


class TestB10PackageMatch:
    def _status(self, tmp_path, installed_rpms):
        from sap_cluster_checks.lib.install_status import InstallStatusMixin

        (tmp_path / "installed-rpms").write_text(installed_rpms)
        return InstallStatusMixin().check_install_status_sosreport("n1", str(tmp_path))

    def test_libs_subpackage_is_not_the_package(self, tmp_path):
        status = self._status(
            tmp_path,
            "pacemaker-libs-2.1.9-1.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.8-1.el9.x86_64\n",
        )
        assert status["packages_installed"] is False
        assert "pacemaker" in (status.get("missing_packages") or [])

    def test_exact_package_still_counts(self, tmp_path):
        status = self._status(
            tmp_path,
            "pacemaker-2.1.9-1.el9.x86_64\n"
            "corosync-3.1.8-1.el9.x86_64\n"
            "pcs-0.11.8-1.el9.x86_64\n"
            "sap-hana-ha-4.12.1-1.el9.x86_64\n",
        )
        assert status["packages_installed"] is True


# ── B11: exit code, summary and drift agree on 'failed' ────────────────


def _result(cid, status, severity, node="n1", message="m"):
    return CheckResult(check_id=cid, status=status, severity=severity, node=node, message=message)


def _yaml_result(cid, status, severity, node="n1"):
    return {"check_id": cid, "status": status, "severity": severity, "node": node, "message": "m"}


class TestB11SharedDefinition:
    def test_warning_finding_is_not_a_failure(self):
        counts = run_summary.summarize_check_results(
            [_result("CHK_A", CheckStatus.FAILED, Severity.WARNING, message="redundancy missing")]
        )
        assert counts["failed"] == 0
        assert counts["warning_count"] == 1

    def test_critical_failure_is_a_failure(self):
        counts = run_summary.summarize_check_results(
            [_result("CHK_A", CheckStatus.FAILED, Severity.CRITICAL)]
        )
        assert counts["failed"] == 1


class TestB11Drift:
    def test_warning_is_not_a_new_failure(self):
        diff = drift_report.build_run_diff(
            [_yaml_result("CHK_A", "PASSED", "WARNING")],
            [_yaml_result("CHK_A", "FAILED", "WARNING")],
        )
        assert diff["new_failures"] == []
        assert [r["check_id"] for r in diff["new_warnings"]] == ["CHK_A"]

    def test_critical_is_a_new_failure(self):
        diff = drift_report.build_run_diff(
            [_yaml_result("CHK_A", "PASSED", "CRITICAL")],
            [_yaml_result("CHK_A", "FAILED", "CRITICAL")],
        )
        assert [r["check_id"] for r in diff["new_failures"]] == ["CHK_A"]
        assert diff["new_warnings"] == []

    def test_warning_to_passing_leaves_no_warning(self):
        diff = drift_report.build_run_diff(
            [_yaml_result("CHK_A", "FAILED", "WARNING")],
            [_yaml_result("CHK_A", "PASSED", "WARNING")],
        )
        assert diff["new_warnings"] == []

    def test_error_still_fails(self):
        diff = drift_report.build_run_diff([], [_yaml_result("CHK_A", "ERROR", "CRITICAL")])
        assert [r["check_id"] for r in diff["new_failures"]] == ["CHK_A"]


class TestB11FinishRun:
    def _run(self, tmp_path, results):
        check = SimpleNamespace(
            check_results=results,
            access_config=SimpleNamespace(clusters={}, nodes={}),
            rules_engine=None,
            verbose_pdf=False,
            config_dir=tmp_path,
            _hana_resource_state="running",
            dispatch=SimpleNamespace(get_all_check_ids=lambda step: []),
            _print_next_steps=lambda *a, **kw: None,
        )
        orig = run_summary.final_install_status
        run_summary.final_install_status = lambda check: (True, 7, [], 0, {})
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                code = run_summary.finish_run(check, {"sap": True}, [], [])
        finally:
            run_summary.final_install_status = orig
        return code, buf.getvalue()

    def test_warnings_only_still_exits_one_but_message_agrees(self, tmp_path):
        """B11: the exit policy is 'any finding -> 1' (pinned decision),
        but the message must not say FAILED when the summary printed
        'FAILED: 0'."""
        code, out = self._run(
            tmp_path,
            [_result("CHK_A", CheckStatus.FAILED, Severity.WARNING, message="redundancy missing")],
        )
        assert code == 1
        assert "No failed checks, but 1 warning finding(s)" in out
        assert "Some health checks FAILED" not in out

    def test_critical_failure_still_exits_one(self, tmp_path):
        code, _ = self._run(tmp_path, [_result("CHK_A", CheckStatus.FAILED, Severity.CRITICAL)])
        assert code == 1
