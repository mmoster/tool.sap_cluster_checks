"""Report truthfulness (Review Round 2, Batch 3: C27/C28/C29/M4/C32/C33/C34).

Every test also pins the NEGATIVE side: missing data, undeterminable
steps, bogus IPs, stale or foreign files must be detected and reported
honestly - never a wrong claim, a silent pass, or a crash.
"""

from datetime import datetime


# ---------------------------------------------------------------------------
# C28: executive summary Failed counter vs the report's own sections
# ---------------------------------------------------------------------------


class TestFindingPartition:
    """FAILED status with WARNING or INFO severity is a warning, not a
    failure. The executive summary counted every FAILED status while the
    Failed Checks section filtered WARNING out - the numbers contradicted
    each other in the same document, and INFO-severity findings leaked
    into the Failed list."""

    MIXED = [
        {"check_id": "A", "status": "FAILED", "severity": "CRITICAL"},
        {"check_id": "B", "status": "FAILED", "severity": "CRITICAL"},
        {"check_id": "C", "status": "FAILED", "severity": "WARNING"},
        {"check_id": "D", "status": "FAILED", "severity": "WARNING"},
        {"check_id": "E", "status": "FAILED", "severity": "INFO"},
        {"check_id": "F", "status": "PASSED", "severity": "INFO"},
        {"check_id": "G", "status": "ERROR", "severity": "CRITICAL"},
        {"check_id": "H", "status": "SKIPPED", "severity": "INFO"},
    ]

    def test_partition_matches_report_sections_definition(self):
        from sap_cluster_checks.lib.cluster_report import partition_check_findings

        parts = partition_check_findings(self.MIXED)
        assert [r["check_id"] for r in parts["failed"]] == ["A", "B"], (
            "only non-WARNING/INFO FAILED results are failures"
        )
        assert [r["check_id"] for r in parts["warnings"]] == ["C", "D", "E"], (
            "WARNING and INFO severity findings both belong to warnings - "
            "INFO must not leak into the Failed list like it used to"
        )
        assert [r["check_id"] for r in parts["errors"]] == ["G"]
        assert [r["check_id"] for r in parts["skipped"]] == ["H"]
        assert [r["check_id"] for r in parts["passed"]] == ["F"]

    def test_steps_summary_counts_failures_like_the_report(self):
        from sap_cluster_checks.lib.steps import summarize_check_results
        from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity

        results = [
            CheckResult(
                check_id="A",
                description="",
                status=CheckStatus.FAILED,
                severity=Severity.CRITICAL,
                message="boom",
            ),
            CheckResult(
                check_id="C",
                description="",
                status=CheckStatus.FAILED,
                severity=Severity.WARNING,
                message="meh",
            ),
            CheckResult(
                check_id="E",
                description="",
                status=CheckStatus.FAILED,
                severity=Severity.INFO,
                message="fyi",
            ),
        ]
        s = summarize_check_results(results)
        assert s["failed"] == 1, (
            "the summary the executive summary renders from must count "
            "only real failures - not 3 like the old len(FAILED) count"
        )
        assert s["warning_count"] == 2

    def test_all_passed_yields_zero_failures(self):
        # negative: a clean run must not invent failures
        from sap_cluster_checks.lib.steps import summarize_check_results
        from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity

        results = [
            CheckResult(
                check_id="A",
                description="",
                status=CheckStatus.PASSED,
                severity=Severity.CRITICAL,
                message="ok",
            )
        ]
        s = summarize_check_results(results)
        assert s["failed"] == 0
        assert s["warning_count"] == 0
        assert s["passed"] == 1


# ---------------------------------------------------------------------------
# C27: re-rendered reports must show the ANALYSIS date
# ---------------------------------------------------------------------------


class TestAnalysisDateLabel:
    def test_saved_analysis_timestamp_shows_in_report(self):
        from sap_cluster_checks.report.sections import analysis_date_label

        # A report saved on a fixed past date, re-rendered today: the
        # label must carry the analysis date, not today
        info = {"timestamp": "2026-10-01T14:30:00"}
        label = analysis_date_label(info, now=lambda: datetime(2026, 12, 11, 9, 0))
        assert "2026" in label and "14:30" in label, (
            "the label must render the saved analysis timestamp - "
            "re-rendered reports used to show the render date"
        )
        assert not label.startswith("11 December 2026")

    def test_missing_timestamp_falls_back_to_now(self):
        # negative: legacy YAML without a timestamp must still render
        from sap_cluster_checks.report.sections import analysis_date_label

        label = analysis_date_label({}, now=lambda: datetime(2026, 12, 11, 9, 0))
        assert "11 December 2026" in label

    def test_garbage_timestamp_falls_back_to_now(self):
        # negative: unparseable timestamps must not crash the render
        from sap_cluster_checks.report.sections import analysis_date_label

        label = analysis_date_label(
            {"timestamp": "not-a-date"}, now=lambda: datetime(2026, 12, 11, 9, 0)
        )
        assert "11 December 2026" in label


# ---------------------------------------------------------------------------
# C29/M4: the renderer reuses the terminal's install-step evaluation
# ---------------------------------------------------------------------------


class TestRendererInstallSteps:
    def test_renderer_install_complete_uses_shared_evaluation(self):
        # The PDF inlines a naive 'if v' count; the shared three-state
        # evaluation treats None as not-determined
        from sap_cluster_checks.lib.install_checks import evaluate_install_steps
        from sap_cluster_checks.report.sections import install_completion

        status = {
            "subscription_registered": True,
            "repos_enabled": True,
            "packages_installed": True,
            "pcsd_running": True,
            "cluster_configured": True,
            "stonith_configured": None,  # probe returned early
            "hana_resources": True,
        }
        steps_done, missing, unknown = evaluate_install_steps(status)
        complete, done, miss, unk = install_completion(status)
        assert (done, miss, unk) == (steps_done, missing, unknown), (
            "renderer and terminal must come from the SAME evaluation (M4)"
        )
        assert complete is (steps_done >= 7 and not unknown)
        assert unk == 1, "the undeterminable stonith step must surface as unknown, not missing"

    def test_fully_installed_cluster_is_complete(self):
        from sap_cluster_checks.report.sections import install_completion

        ok = {
            k: True
            for k in [
                "subscription_registered",
                "repos_enabled",
                "packages_installed",
                "pcsd_running",
                "cluster_configured",
                "stonith_configured",
                "hana_resources",
            ]
        }
        complete, done, missing, unknown = install_completion(ok)
        assert complete is True and done == 7 and missing == [] and unknown == 0

    def test_all_unknown_probes_do_not_claim_missing(self):
        # negative: an empty/failed status probe must not claim every
        # step is MISSING - it could not determine them (finding 19)
        from sap_cluster_checks.report.sections import install_completion

        complete, done, missing, unknown = install_completion({})
        assert missing == [], "undetermined steps are not missing"
        assert unknown == 7
        assert complete is False


# ---------------------------------------------------------------------------
# C32: node labels by SR role (from sr_topology), never by discovery order
# ---------------------------------------------------------------------------


class TestNodeRoleLabel:
    def test_primary_site_role_from_sr_topology(self):
        from sap_cluster_checks.report.sections import node_role_label

        info = {
            "hana_db_status": {
                "sr_topology": {
                    "sites": [
                        {"name": "DC1", "role": "primary", "hosts": ["hana-a", "hana-b"]},
                        {"name": "DC2", "role": "secondary", "hosts": ["hana-c"]},
                    ]
                }
            }
        }
        assert node_role_label("hana-a", info) == "(Primary Site)"
        assert node_role_label("hana-c", info) == "(Secondary Site)"

    def test_unknown_node_gets_no_role_claim(self):
        # negative: a node absent from sr_topology (majority maker, app
        # server) must not inherit any site role - the old label claimed
        # 'Node 1 (Primary Site)' from discovery ORDER alone
        from sap_cluster_checks.report.sections import node_role_label

        info = {
            "hana_db_status": {
                "sr_topology": {"sites": [{"name": "DC1", "role": "primary", "hosts": ["hana-a"]}]}
            }
        }
        assert node_role_label("tiebreaker01", info) == ""

    def test_no_topology_no_crash_no_claim(self):
        # negative: stopped HANA / legacy YAML without sr_topology
        from sap_cluster_checks.report.sections import node_role_label

        assert node_role_label("hana-a", {}) == ""
        assert node_role_label("hana-a", {"hana_db_status": None}) == ""

    def test_unknown_role_is_not_a_site_claim(self):
        from sap_cluster_checks.report.sections import node_role_label

        info = {
            "hana_db_status": {
                "sr_topology": {"sites": [{"name": "DC1", "role": "unknown", "hosts": ["hana-a"]}]}
            }
        }
        assert node_role_label("hana-a", info) == ""


# ---------------------------------------------------------------------------
# C33: IPv6 validation accepts compressed forms, rejects garbage
# ---------------------------------------------------------------------------


class TestIsValidIp:
    def test_compressed_ipv6_forms_accepted(self):
        from sap_cluster_checks.report.sections import is_valid_ip

        for ip in (
            "2001:db8::1",
            "fd00:1::a:b",
            "fe80::1",
            "::1",
            "::",
            "1:2:3:4:5:6:7:8",
            "2001:0db8:0000:0000:0000:ff00:0042:8329",
        ):
            assert is_valid_ip(ip), f"{ip} must validate (compressed IPv6 is legal)"

    def test_ipv4_still_valid(self):
        from sap_cluster_checks.report.sections import is_valid_ip

        assert is_valid_ip("10.1.2.3")
        assert is_valid_ip("192.168.100.124")

    def test_garbage_rejected(self):
        # negative: validation must not wave anything through
        from sap_cluster_checks.report.sections import is_valid_ip

        for bad in (
            "",
            "abc",
            "999.999.1.1",
            "1.2.3",
            "10",  # ipaddress would read this as 0.0.0.10 - must NOT pass
            "::gg::",
            "12345::",
            "1:2:3",
            "1:2:3:4:5:6:7:8:9",
            "2001:db8::1:",
        ):
            assert not is_valid_ip(bad), f"{bad!r} must be rejected"


# ---------------------------------------------------------------------------
# C34: report YAML reader and writer share one naming scheme
# ---------------------------------------------------------------------------


class TestFindAnalysisYamls:
    def _write(self, tmp_path, name):
        p = tmp_path / name
        p.write_text("results: []\n")
        return p

    def test_finds_reports_newest_first(self, tmp_path):
        from sap_cluster_checks.report_generator import find_analysis_yamls

        self._write(tmp_path, "20261211_101500_s4doc.yaml")
        self._write(tmp_path, "20261101_080000_s4doc.yaml")

        found = find_analysis_yamls(tmp_path)
        assert [f.name for f in found] == [
            "20261211_101500_s4doc.yaml",
            "20261101_080000_s4doc.yaml",
        ], "analysis YAMLs must be found by the writer's naming scheme"

    def test_config_snapshots_and_state_files_excluded(self, tmp_path):
        # negative: config snapshots ('..._config.yaml'), state files and
        # unrelated YAMLs must NEVER be read as analysis reports - the
        # rerun 'packages missing' pre-check reads whatever matches
        from sap_cluster_checks.report_generator import find_analysis_yamls

        self._write(tmp_path, "20261211_101500_s4doc_config.yaml")
        self._write(tmp_path, "last_run_status.yaml")
        self._write(tmp_path, "cluster_access_config.yaml")
        self._write(tmp_path, "notes.yaml")

        assert find_analysis_yamls(tmp_path) == [], (
            "the reader globbed 'health_check_report_*.yaml', a name the "
            "writer never wrote, so the packages-missing pre-check could "
            "never see the last report"
        )

    def test_old_wrong_glob_pattern_finds_nothing_anymore(self, tmp_path):
        # negative pin: even files named like the old reader's glob must
        # not leak in (they are not analysis reports from this writer)
        from sap_cluster_checks.report_generator import find_analysis_yamls

        self._write(tmp_path, "health_check_report_20261211.yaml")
        assert find_analysis_yamls(tmp_path) == []


# ---------------------------------------------------------------------------
# C32 second half: one timestamp per run, not three datetime.now() calls
# ---------------------------------------------------------------------------


class TestSingleRunTimestamp:
    def test_report_data_uses_passed_timestamp(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        check = ClusterHealthCheck(config_dir=str(tmp_path))
        fake_run_dt = datetime(2026, 12, 11, 10, 15, 0)

        # _build_cluster_report_data without checks is a corner case:
        # give it minimal state
        check.access_config = None
        report_data = check._build_cluster_report_data(analysis_timestamp=fake_run_dt.isoformat())
        assert report_data.timestamp == "2026-12-11T10:15:00", (
            "the analysis YAML must carry THE run timestamp - the PDF "
            "filename, YAML filename and data timestamp came from "
            "independent now() calls and could straddle a minute boundary"
        )


class TestNextStepsAccessSkip:
    """C35 (Review Round 2): '--skip access' runs on a saved config and
    succeeds, but print_next_steps saw an absent 'access' key and
    claimed 'Access discovery failed' - a false failure about a step the
    user deliberately skipped."""

    def _print(self, capsys, results, skip_steps=None, tmp_path=None):
        from sap_cluster_checks.cli import ClusterHealthCheck
        from sap_cluster_checks.lib.next_steps import print_next_steps

        assert tmp_path is not None, "test needs a tmp_path for the real check object"
        check = ClusterHealthCheck(config_dir=str(tmp_path))
        print_next_steps(check, results, skip_steps=skip_steps)
        return capsys.readouterr().out

    def test_skipped_access_does_not_claim_failure(self, capsys, tmp_path):
        out = self._print(capsys, {}, skip_steps=["access"], tmp_path=tmp_path)
        assert "Access discovery failed" not in out, "an explicitly skipped step is not a failure"

    def test_real_access_failure_still_advertises_help(self, capsys, tmp_path):
        # negative: a genuine failure must keep the hint
        out = self._print(capsys, {}, skip_steps=[], tmp_path=tmp_path)
        assert "Access discovery failed" in out
