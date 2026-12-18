"""Generic result rendering: new checks appear automatically (follow-up
to the 2026-12-18 architecture review).

The analysis YAML is the single source of truth: every CheckResult is
serialized with its own logic (status, severity, message, description,
remediation, details), and the PDF renders purely from that file - no
rule lookup, no recomputation. A check that did not exist when the
report code was written - an ERS/ASCS check, say - must appear in the
Failed/Passed sections AND get a recommendation, without a single
renderer change. These tests pin that contract with checks the
renderer has never heard of.
"""

import shutil
from datetime import datetime

import pytest
import yaml

from sap_cluster_checks.report_generator import (
    generate_report_from_yaml,
    is_pdf_available,
)

PDFTOTEXT = shutil.which("pdftotext")


def _analysis_yaml(tmp_path, results, severity="CRITICAL"):
    """A minimal analysis YAML in the writer's unified format."""
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    warning_count = sum(
        1
        for r in results
        if r["status"] == "FAILED" and r.get("severity", severity) in ("WARNING", "INFO")
    )
    failed = sum(1 for r in results if r["status"] == "FAILED")
    data = {
        "version": "1.0.0",
        "timestamp": datetime(2026, 12, 18, 10, 15, 0).isoformat(),
        "cluster_name": "app_cluster",
        "cluster_id": "testcluster01",
        "cluster_type": "Scale-Up",
        "nodes": ["ascs01", "ers01"],
        "data_source": "Live cluster via SSH",
        "results": results,
        "summary": {
            "total": len(results),
            "passed": counts.get("PASSED", 0),
            "failed": failed,
            "skipped": counts.get("SKIPPED", 0),
            "errors": counts.get("ERROR", 0),
            "critical_count": max(0, failed - warning_count),
            "warning_count": warning_count,
        },
        "install_status": {},
    }
    path = tmp_path / "20261218_101500_app_cluster_hc_00000000.yaml"
    path.write_text(yaml.dump(data, sort_keys=False), encoding="utf-8")
    return path


def _pdf_text(yaml_path, tmp_path):
    import subprocess

    out = tmp_path / "report.pdf"
    generate_report_from_yaml(str(yaml_path), output_path=str(out))
    return subprocess.run(
        ["pdftotext", "-layout", str(out), "-"], capture_output=True, text=True, check=True
    ).stdout


@pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
@pytest.mark.skipif(PDFTOTEXT is None, reason="poppler pdftotext not installed")
class TestUnknownChecksRenderFromTheYaml:
    """ERS/ASCS-style checks the renderer has never heard of flow from
    the analysis YAML into every part of the PDF."""

    def test_failed_unknown_check_gets_a_generic_recommendation(self, tmp_path):
        """A FAILED check no specific box covers must get its own
        recommendation - rendered from the result's own fields - and
        must not be contradicted by 'no critical issues found'."""
        results = [
            {
                "check_id": "CHK_ERS_ENQ_REPLICATION",
                "node": "ers01",
                "status": "FAILED",
                "severity": "CRITICAL",
                "message": "Enqueue replication is not active (ERS standby lock disabled)",
                "description": "Validate ASCS/ERS enqueue replication",
                "remediation": (
                    "Verify the enqueue replication with 'sapcontrol -nr <ERS_INST> "
                    "-function EnqGetStatistic'; a failover loses in-flight locks."
                ),
                "details": {},
            }
        ]
        text = _pdf_text(_analysis_yaml(tmp_path, results), tmp_path)

        assert "CHK_ERS_ENQ_REPLICATION" in text, "the unknown check appears at all"
        assert "Enqueue replication is not active" in text, "its message renders"
        assert "Review CHK_ERS_ENQ_REPLICATION" in text, (
            "the generic recommendation names the check"
        )
        assert "sap-hc --describe CHK_ERS_ENQ_REPLICATION" in text, (
            "the generic box points at the in-tool documentation"
        )
        assert "sapcontrol -nr <ERS_INST>" in text, (
            "the remediation hint travels in the result YAML and renders"
        )
        assert "properly configured" not in text, (
            "a failed check must not be contradicted by the closing text"
        )

    def test_failed_unknown_check_without_remediation_still_renders(self, tmp_path):
        """Older rule without a remediation field (or an old analysis
        YAML): the generic box renders with the describe hint alone."""
        results = [
            {
                "check_id": "CHK_ASCS_MOUNT",
                "node": "ascs01",
                "status": "FAILED",
                "severity": "CRITICAL",
                "message": "/usr/sap/S4D/ASCS00 not mounted on ascs01",
                "description": "Validate ASCS file system mounts",
                "remediation": None,
                "details": {},
            }
        ]
        text = _pdf_text(_analysis_yaml(tmp_path, results), tmp_path)
        assert "Review CHK_ASCS_MOUNT" in text
        assert "sap-hc --describe CHK_ASCS_MOUNT" in text
        assert "properly configured" not in text

    def test_passed_unknown_check_appears_in_the_passed_section(self, tmp_path):
        results = [
            {
                "check_id": "CHK_ASCS_SYSTEMD",
                "node": "ascs01",
                "status": "PASSED",
                "severity": "WARNING",
                "message": "All checks passed",
                "description": "Validate SAPStartSrv systemd integration",
                "remediation": None,
                "details": {},
            },
            {
                "check_id": "CHK_ERS_ENQ_REPLICATION",
                "node": "ers01",
                "status": "PASSED",
                "severity": "WARNING",
                "message": "All checks passed",
                "description": "Validate ASCS/ERS enqueue replication",
                "remediation": None,
                "details": {},
            },
        ]
        text = _pdf_text(_analysis_yaml(tmp_path, results), tmp_path)
        assert "[OK] CHK_ASCS_SYSTEMD" in text
        assert "[OK] CHK_ERS_ENQ_REPLICATION" in text
        assert "Passed Checks (2)" in text

    def test_known_failure_patterns_keep_their_specific_boxes(self, tmp_path):
        """The specific recommendations stay: a STONITH failure gets the
        STONITH box, and (with no other failed check) the generic
        fallback adds nothing, the closing text stays away."""
        results = [
            {
                "check_id": "CHK_STONITH_CONFIG",
                "node": None,
                "status": "FAILED",
                "severity": "CRITICAL",
                "message": "STONITH is disabled",
                "description": "Verify STONITH/fencing is enabled and configured",
                "remediation": None,
                "details": {},
            }
        ]
        text = _pdf_text(_analysis_yaml(tmp_path, results), tmp_path)
        assert "Configure STONITH/Fencing" in text
        assert "Review CHK_STONITH_CONFIG" not in text, (
            "a check with a specific box must not also get the generic one"
        )
        assert "properly configured" not in text


class TestRemediationTravelsIntoTheAnalysisYaml:
    """The writer side of the contract: the rule's remediation hint is
    serialized into each result so the PDF never needs the rules."""

    def test_build_cluster_report_data_serializes_remediation(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck
        from sap_cluster_checks.rules.engine import CheckResult, CheckStatus, Severity
        from sap_cluster_checks.rules.models import RuleDefinition

        check = ClusterHealthCheck(config_dir=str(tmp_path))

        class _FakeEngine:
            rules = [
                RuleDefinition(
                    check_id="CHK_ERS_ENQ_REPLICATION",
                    severity="CRITICAL",
                    remediation="Check the ERS standby lock with sapcontrol.",
                )
            ]

            def get_data_source_info(self):
                return {
                    "access_methods": {},
                    "primary_method": "ssh",
                    "used_cib_xml": False,
                    "description": "Live cluster via SSH",
                }

            def get_cluster_resources_config(self):
                return {"available": False}

        check.rules_engine = _FakeEngine()
        check.check_results = [
            CheckResult(
                check_id="CHK_ERS_ENQ_REPLICATION",
                description="Validate ASCS/ERS enqueue replication",
                status=CheckStatus.FAILED,
                severity=Severity.CRITICAL,
                message="not active",
                node="ers01",
            ),
            CheckResult(
                check_id="CHK_NO_HINT",
                description="A rule without a remediation field",
                status=CheckStatus.PASSED,
                severity=Severity.INFO,
                message="ok",
                node="ascs01",
            ),
        ]

        data = check._build_cluster_report_data(
            cluster_name="app_cluster",
            analysis_timestamp="2026-12-18T10:15:00",
        ).to_dict()

        by_id = {r["check_id"]: r for r in data["results"]}
        assert by_id["CHK_ERS_ENQ_REPLICATION"]["remediation"] == (
            "Check the ERS standby lock with sapcontrol."
        ), "the rule's remediation hint travels into the result"
        assert by_id["CHK_NO_HINT"]["remediation"] is None, (
            "a rule without a remediation field serializes None, not a KeyError"
        )
