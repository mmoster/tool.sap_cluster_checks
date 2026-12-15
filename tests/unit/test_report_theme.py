"""Real-render tests for the PDF theme (report/theme.py).

test_sections_render.py drives section logic against a MOCKED pdf and
the fixture re-render uses an all-pass corpus, so the layout engine's
own branches (fpdf2-absent fallback, two-line header, page-break
guard, badge positioning, command blocks, recommendation boxes) never
execute anywhere else. These tests render real pages and assert on
the extracted text.
"""

import importlib
import shutil
import subprocess
import sys

import pytest

from sap_cluster_checks.report import theme
from sap_cluster_checks.report.theme import HealthCheckPDF, is_pdf_available

NEEDS_PDF = pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
NEEDS_PDFTOTEXT = pytest.mark.skipif(
    not shutil.which("pdftotext"), reason="pdftotext not available"
)


def _extract_text(pdf, tmp_path, name="out.pdf"):
    out = tmp_path / name
    out.write_bytes(bytes(pdf.output()))
    return subprocess.run(
        ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
    ).stdout


def test_module_falls_back_when_fpdf2_is_missing():
    """No fpdf2 -> the module must still import; FPDF_AVAILABLE flips to
    False and the dummy FPDF raises a helpful ImportError."""
    real = sys.modules.get("fpdf")
    sys.modules["fpdf"] = None  # blocks 'from fpdf import ...'
    try:
        reloaded = importlib.reload(theme)
        assert reloaded.FPDF_AVAILABLE is False
        assert reloaded.is_pdf_available() is False
        assert reloaded.XPos is None and reloaded.YPos is None
        with pytest.raises(ImportError) as exc:
            reloaded.HealthCheckPDF(cluster_name="clu")
        assert "fpdf2" in str(exc.value)
    finally:
        if real is None:
            sys.modules.pop("fpdf", None)
        else:
            sys.modules["fpdf"] = real
        importlib.reload(theme)
    # restored for the rest of the session
    assert theme.FPDF_AVAILABLE is True
    assert theme.is_pdf_available() is True


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_two_line_header_for_long_cluster_names(tmp_path):
    # > 20 chars: the header grows and the cluster name moves to a
    # second line instead of overflowing the red bar
    pdf = HealthCheckPDF(cluster_name="an-extremely-long-scaleout-cluster-name")
    pdf.add_page()
    text = _extract_text(pdf, tmp_path)
    assert "Cluster: an-extremely-long-scaleout-cluster-name" in text


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_status_badge_with_explicit_coordinates(tmp_path):
    pdf = HealthCheckPDF(cluster_name="clu")
    pdf.add_page()
    pdf.status_badge("FAILED", x=20, y=100)
    assert abs(pdf.get_y() - 100) < 0.01, "a badge must not move the cursor vertically"
    text = _extract_text(pdf, tmp_path)
    assert "FAILED" in text


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_check_result_row_near_page_bottom_starts_a_fresh_page(tmp_path):
    pdf = HealthCheckPDF(cluster_name="clu")
    pdf.add_page()
    pdf.set_y(pdf.h - pdf.b_margin - 5)
    pdf.check_result_row("CHK_NEAR_BOTTOM", "desc", "PASSED", "a message")
    assert pdf.page_no() == 2, "a row that cannot fit must not straddle the page break"
    text = _extract_text(pdf, tmp_path)
    assert "CHK_NEAR_BOTTOM" in text


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_check_result_row_with_node_but_no_message(tmp_path):
    pdf = HealthCheckPDF(cluster_name="clu")
    pdf.add_page()
    pdf.check_result_row("CHK_NODE_ONLY", "desc", "PASSED", message="", node="hana-03")
    text = _extract_text(pdf, tmp_path)
    assert "Node: hana-03" in text, "node-only rows show the bare node label"


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_command_block_renders_description_and_every_line(tmp_path):
    pdf = HealthCheckPDF(cluster_name="clu")
    pdf.add_page()
    pdf.command_block("pcs status\ncrm_mon -1", description="cluster state")
    text = _extract_text(pdf, tmp_path)
    assert "# cluster state" in text
    assert "pcs status" in text
    assert "crm_mon -1" in text


@NEEDS_PDF
@NEEDS_PDFTOTEXT
def test_recommendation_box_priorities_and_commands(tmp_path):
    pdf = HealthCheckPDF(cluster_name="clu")
    pdf.add_page()
    pdf.recommendation_box("1", "Fix fencing", "Configure STONITH.", ["pcs stonith create"])
    pdf.recommendation_box("9", "Later", "Optional.", [])
    text = _extract_text(pdf, tmp_path)
    assert "Priority 1: Fix fencing" in text
    assert "Priority 9: Later" in text, "unknown priorities fall back to gray, not an error"
    assert "pcs stonith create" in text
