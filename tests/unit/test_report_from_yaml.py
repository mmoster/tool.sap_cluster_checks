"""Report-from-YAML tests (Stage 4 of the consolidation).

generate_report_from_yaml is the single YAML-to-PDF path: the PDF is
always rendered from the saved analysis YAML, so the on-disk analysis
and the PDF can never diverge, and the report can be re-rendered on any
system with the package + fpdf2. The cluster info is EVERYTHING in the
YAML except results/summary/install_status - not a hand-maintained key
list (which silently dropped new fields like node_hardware).
"""

import shutil
from pathlib import Path

import pytest

from tool.sap_cluster_checks.report_generator import (
    generate_report_from_yaml,
    is_pdf_available,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "hana2_cluster_report.yaml"


def test_from_yaml_carries_all_cluster_fields(monkeypatch):
    """cluster_info = the whole YAML minus results/summary/install_status.

    Guards the hand-list regression: node_hardware (with IPs) must
    survive the split.
    """
    captured = {}

    def fake_generate(
        results,
        summary,
        cluster_info,
        output_path=None,
        install_status=None,
        verbose=False,
    ):
        captured.update(
            results=results,
            summary=summary,
            cluster_info=cluster_info,
            install_status=install_status,
        )
        return output_path or "/tmp/out.pdf"

    monkeypatch.setattr(
        "tool.sap_cluster_checks.report_generator.generate_health_check_report",
        fake_generate,
    )

    out = generate_report_from_yaml(str(FIXTURE), output_path="/tmp/out.pdf")

    assert out == "/tmp/out.pdf"
    assert captured["results"], "results must be passed through"
    assert captured["summary"].get("total") == 35
    assert captured["install_status"], "install_status must be passed through"
    hw = captured["cluster_info"].get("node_hardware")
    assert hw and "hana-03" in hw, "node_hardware must survive the split"
    assert hw["hana-03"].get("ip"), "the live-collected IP must survive"
    assert "results" not in captured["cluster_info"]


@pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
def test_from_yaml_renders(tmp_path):
    out = generate_report_from_yaml(str(FIXTURE))
    try:
        assert Path(out).exists()
        assert Path(out).read_bytes()[:5] == b"%PDF-"
    finally:
        Path(out).unlink(missing_ok=True)


@pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
@pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext not available")
def test_from_yaml_rerender_identical(tmp_path):
    """Rendering twice from the same YAML produces identical PDF text."""
    import subprocess

    def render(n):
        out = tmp_path / f"report_{n}.pdf"
        generate_report_from_yaml(str(FIXTURE), output_path=str(out))
        return subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
        ).stdout

    assert render(1) == render(2)
