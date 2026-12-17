"""--cron drift report: the changes-since-last-run comparison.

Pure comparison logic plus the printing contract: the baseline is the
newest OTHER analysis YAML in the config dir, a missing baseline
degrades to a first-run notice, and the report never raises.
"""

import yaml

from sap_cluster_checks.lib.drift_report import build_run_diff, print_changes_since_last_run


def _res(check_id, status="PASSED", node=None, severity="WARNING", message="ok"):
    return {
        "check_id": check_id,
        "status": status,
        "node": node,
        "severity": severity,
        "message": message,
    }


class TestBuildRunDiff:
    def test_identical_runs_produce_empty_diff(self):
        results = [_res("CHK_A", "PASSED", "n1"), _res("CHK_B", "FAILED", "n1")]
        diff = build_run_diff(results, [dict(r) for r in results])
        assert diff["new_failures"] == []
        assert diff["resolved"] == []
        assert diff["new_checks"] == []
        assert diff["removed_checks"] == []

    def test_duplicate_result_key_keeps_last_and_logs(self, caplog):
        # R-5 (five-pillar review): duplicate (check_id, node) entries
        # must not silently disappear - last-wins stays, but a warning
        # names the duplicate key (E1).
        baseline = [_res("CHK_A", "PASSED", "n1")]
        current = [
            _res("CHK_A", "FAILED", "n1", severity="CRITICAL", message="first"),
            _res("CHK_A", "FAILED", "n1", severity="WARNING", message="second"),
        ]
        with caplog.at_level("WARNING", logger="sap_cluster_checks.lib.drift_report"):
            diff = build_run_diff(baseline, current)
        # The kept result is the LAST one: a warning finding, not a new failure (B11)
        assert diff["new_failures"] == []
        assert diff["new_warnings"][0]["message"] == "second"
        assert any("duplicate result key" in rec.message for rec in caplog.records)

    def test_new_failure_and_resolution(self):
        baseline = [
            _res("CHK_A", "PASSED", "n1", severity="CRITICAL"),
            _res("CHK_B", "FAILED", "n1", severity="CRITICAL"),
        ]
        current = [
            _res("CHK_A", "FAILED", "n1", severity="CRITICAL"),
            _res("CHK_B", "PASSED", "n1", severity="CRITICAL"),
        ]
        diff = build_run_diff(baseline, current)
        assert [r["check_id"] for r in diff["new_failures"]] == ["CHK_A"]
        assert [r["check_id"] for r in diff["resolved"]] == ["CHK_B"]

    def test_error_counts_as_failure(self):
        diff = build_run_diff([_res("CHK_A", "PASSED", "n1")], [_res("CHK_A", "ERROR", "n1")])
        assert [r["check_id"] for r in diff["new_failures"]] == ["CHK_A"]

    def test_per_node_granularity(self):
        # the same check fails on a NEW node while the old node still passes
        baseline = [_res("CHK_A", "PASSED", "n1", severity="CRITICAL")]
        current = [
            _res("CHK_A", "PASSED", "n1", severity="CRITICAL"),
            _res("CHK_A", "FAILED", "n2", severity="CRITICAL"),
        ]
        diff = build_run_diff(baseline, current)
        assert [r["node"] for r in diff["new_failures"]] == ["n2"]

    def test_new_and_removed_checks(self):
        baseline = [_res("CHK_OLD", "PASSED", "n1")]
        current = [_res("CHK_NEW", "FAILED", "n1", severity="CRITICAL")]
        diff = build_run_diff(baseline, current)
        assert [r["check_id"] for r in diff["new_checks"]] == ["CHK_NEW"]
        assert diff["removed_checks"] == ["CHK_OLD"]
        # a brand-new failing check is both a new failure and a new check
        assert [r["check_id"] for r in diff["new_failures"]] == ["CHK_NEW"]

    def test_persistent_failure_is_not_a_change(self):
        baseline = [_res("CHK_A", "FAILED", "n1")]
        current = [_res("CHK_A", "FAILED", "n1")]
        diff = build_run_diff(baseline, current)
        assert diff["new_failures"] == [], "a known failure persists - it is no new change"


class TestPrintChangesSinceLastRun:
    def _write_report(self, path, results, timestamp="2026-12-14T06:30:00"):
        path.write_text(
            yaml.dump({"results": results, "timestamp": timestamp, "cluster_name": "clu1"})
        )

    def test_first_run_establishes_baseline(self, tmp_path, capsys):
        current = tmp_path / "20261214_063000_clu1.yaml"
        self._write_report(current, [_res("CHK_A", "PASSED")])
        print_changes_since_last_run(tmp_path, current)
        out = capsys.readouterr().out
        assert "First scheduled run" in out
        assert "establishes the baseline" in out

    def test_prints_new_failures_with_version_line(self, tmp_path, capsys):
        from sap_cluster_checks.version import __version__

        baseline = tmp_path / "20261214_063000_clu1.yaml"
        self._write_report(baseline, [_res("CHK_A", "PASSED", "n1")])
        current = tmp_path / "20261215_063000_clu1.yaml"
        self._write_report(
            current,
            [_res("CHK_A", "FAILED", "n1", severity="CRITICAL", message="quorum lost")],
            timestamp="2026-12-15T06:30:00",
        )
        print_changes_since_last_run(tmp_path, current)
        out = capsys.readouterr().out
        assert f"tool {__version__}" in out
        assert "NEW FAILURES (1)" in out
        assert "CHK_A (n1)" in out
        assert "quorum lost" in out

    def test_no_changes_line(self, tmp_path, capsys):
        baseline = tmp_path / "20261214_063000_clu1.yaml"
        self._write_report(baseline, [_res("CHK_A", "PASSED", "n1")])
        current = tmp_path / "20261215_063000_clu1.yaml"
        self._write_report(current, [_res("CHK_A", "PASSED", "n1")])
        print_changes_since_last_run(tmp_path, current)
        assert "No changes versus the previous run." in capsys.readouterr().out

    def test_missing_current_report_prints_a_notice(self, tmp_path, capsys):
        """M4: cron mails the stdout - the skip cases print a notice
        now instead of being debug-only."""
        print_changes_since_last_run(tmp_path, None)
        out = capsys.readouterr().out
        assert "No analysis YAML from this run" in out

        print_changes_since_last_run(tmp_path, tmp_path / "does-not-exist.yaml")
        out = capsys.readouterr().out
        assert "not found - no drift comparison" in out

    def test_unreadable_baseline_degrades_to_warning(self, tmp_path, capsys):
        baseline = tmp_path / "20261214_063000_clu1.yaml"
        baseline.write_text("a: [1,")
        current = tmp_path / "20261215_063000_clu1.yaml"
        self._write_report(current, [_res("CHK_A", "PASSED")])
        print_changes_since_last_run(tmp_path, current)
        out = capsys.readouterr().out
        assert "Cannot read previous report" in out

    def test_report_section_cap(self, tmp_path, capsys):
        baseline = tmp_path / "20261214_063000_clu1.yaml"
        self._write_report(baseline, [])
        current = tmp_path / "20261215_063000_clu1.yaml"
        self._write_report(
            current,
            [_res(f"CHK_{i:02d}", "FAILED", f"n{i}") for i in range(20)],
        )
        print_changes_since_last_run(tmp_path, current)
        out = capsys.readouterr().out
        assert "... and 5 more" in out, "sections cap at 15 entries"
