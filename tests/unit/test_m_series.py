"""M-series (Review Round 2): maintainability fixes.

M7 - one run used to print 2-3 independently computed summaries; the
     second ('Health Check Results' line) counted EVERY FAILED status,
     so it could disagree with the summary section above it (a C28
     family bug repeated). It now comes from the same
     summarize_check_results definition and shows WARN.
M2 - dead code: RuleDefinition.requires (no schema key, no rule, no
     consumer), _run_sos_cmd's unreachable TimeoutExpired handler
     (executor.run_local_shell catches internally), the stale engine
     TODO, the never-filled 'operations' list in resources (the section
     STEERING stays - it stops operation lines polluting attributes).
M8 - the sos-extensions probe key 'sos_extras_installed' checked
     'rpm -q sos' - the BASE package, not a 'sos-extras' package that
     does not exist; the key is renamed sos_installed. The whole
     trio (check/configure/remove) is caller-less - flagged to the
     user for a keep-or-delete decision, not removed unilaterally.
"""

import inspect

from sap_cluster_checks.rules.engine import (
    CheckResult,
    CheckStatus,
    RulesEngine,
    Severity,
)


def _results(profile):
    """Build CheckResults: [('FAILED', 'CRITICAL'), ...]."""
    out = []
    for status, sev in profile:
        out.append(
            CheckResult(
                check_id=f"CHK_{len(out)}",
                description="",
                status=CheckStatus[status],
                severity=Severity[sev],
                message="x",
            )
        )
    return out


class TestM7OneSummary:
    def test_results_count_line_shows_warn_and_matches_primary_summary(self):
        # 2 CRITICAL failures + 1 WARNING failure + 1 pass + 1 error
        profile = [
            ("FAILED", "CRITICAL"),
            ("FAILED", "CRITICAL"),
            ("FAILED", "WARNING"),
            ("PASSED", "INFO"),
            ("ERROR", "CRITICAL"),
        ]
        results = _results(profile)

        from sap_cluster_checks.lib.steps import results_count_line, summarize_check_results

        line = results_count_line(results)
        counts = summarize_check_results(results)

        assert f"FAILED: {counts['failed']:3d}" in line, (
            "the 'Health Check Results' line must use the SAME failed "
            "definition as the summary above it - the old independent "
            "count showed 3 while the summary says 2"
        )
        assert "FAILED:   2" in line
        assert "WARN" in line, "WARNING-severity findings get their own slot"
        assert "PASSED:   1" in line
        assert "ERROR:   1" in line
        # the count agrees with the primary summary definition
        assert counts["failed"] == 2 and counts["warning_count"] == 1

    def test_run_flow_uses_the_shared_definition(self):
        # source pin: the end-of-run summary (finish_run, split out of
        # run_all_checks) computes the second summary via
        # results_count_line, never its own ad-hoc list comprehension
        import sap_cluster_checks.lib.run_summary as run_summary

        source = inspect.getsource(run_summary.finish_run)
        assert "results_count_line(" in source
        assert 'hasattr(r, "status") and r.status == CheckStatus.FAILED' not in source, (
            "no second, drifting status filter in the run flow (M7)"
        )


class TestM2DeadCode:
    def test_ruledefinition_has_no_dead_requires_field(self):
        import dataclasses

        from sap_cluster_checks.rules.engine import RuleDefinition

        names = {f.name for f in dataclasses.fields(RuleDefinition)}
        assert "requires" not in names, (
            "requires was dead config: no schema key, no YAML rule uses it, no consumer enforces it"
        )

    def test_run_sos_cmd_has_no_unreachable_timeout_handler(self):
        # executor.run_local_shell catches TimeoutExpired internally and
        # returns (False, '...timed out...'); the outer except was dead

        source = inspect.getsource(RulesEngine._run_sos_cmd)
        assert "TimeoutExpired" not in source

    def test_engine_todo_is_gone(self):
        # 'TODO: Add CHK_*.yaml health check rules to this directory'
        # over a directory with 20+ rules was stale for months
        import sap_cluster_checks.rules.engine as engine_mod

        source = inspect.getsource(engine_mod)
        assert "TODO: Add CHK_*.yaml" not in source

    def test_resource_dicts_carry_no_never_filled_operations_list(self):
        # the OPERATIONS key was initialized [] and never filled; the
        # section steering (current_section = 'operations') MUST stay -
        # it stops 'interval=10 timeout=20' lines from polluting
        # instance attributes
        from sap_cluster_checks.lib.config_extractor import ConfigExtractor
        import tempfile
        from pathlib import Path

        text = (
            "Resources:\n"
            "  Resource: rsc_SAPHanaCon_S4D_HDB00 (class=ocf provider=heartbeat type=SAPHanaController)\n"
            "    Attributes: inst\n"
            "      SID=S4D\n"
            "    Operations:\n"
            "      monitor: m\n"
            "        interval=10 timeout=700\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pcs_dir = Path(tmp) / "sos_commands" / "pacemaker"
            pcs_dir.mkdir(parents=True)
            (pcs_dir / "pcs_config").write_text(text)
            cfg = ConfigExtractor.from_sosreport(tmp).get_config()

        attrs = cfg["sap_hana"]["controller"]["attributes"]
        assert attrs == {"SID": "S4D"}, (
            "operation lines must not pollute attributes (steering "
            "stays), and no phantom empty operations list ships "
            "anywhere"
        )
        assert "operations" not in cfg["sap_hana"]["controller"]


class TestM8Misnomer:
    def test_probe_key_names_the_base_package(self):
        # 'sos_extras_installed' ran 'rpm -q sos' - there is no
        # sos-extras package; extras.d is a deployed config directory
        import sap_cluster_checks.access.sosreport_ops as ops_mod

        source = inspect.getsource(ops_mod)
        assert "sos_extras_installed" not in source, (
            "the key lied about what it probed (M8): base sos package "
            "vs a nonexistent 'sos-extras' package"
        )
        assert "sos_installed" in source


class TestM6CommentTruth:
    def test_no_sequential_claim_over_parallel_execution(self):
        import sap_cluster_checks.lib.steps as steps_mod

        source = inspect.getsource(steps_mod.run_step)
        assert "parallel or sequential" not in source, (
            "the comment claimed sequential execution while the code "
            "always runs the ThreadPool executor"
        )
