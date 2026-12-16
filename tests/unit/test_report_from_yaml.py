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

from sap_cluster_checks.report_generator import (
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
        "sap_cluster_checks.report_generator.generate_health_check_report",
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
def test_from_yaml_rerender_identical(tmp_path, monkeypatch):
    """Rendering twice from the same YAML produces identical PDF text.

    The PDF header carries the RENDER time at minute granularity
    (theme.HealthCheckPDF.report_date) - two renders straddling a minute
    boundary made this test fail in CI roughly once every ~50 runs. The
    render clock is frozen here: the identity contract covers every
    data-driven part of the text, not the wall clock.
    """
    import subprocess
    from datetime import datetime as _real_dt

    from sap_cluster_checks.report import theme as theme_mod

    class _Frozen:
        @classmethod
        def now(cls):
            return _real_dt(2026, 12, 14, 10, 15, 0)

    monkeypatch.setattr(theme_mod, "datetime", _Frozen)

    def render(n):
        out = tmp_path / f"report_{n}.pdf"
        generate_report_from_yaml(str(FIXTURE), output_path=str(out))
        return subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
        ).stdout

    assert render(1) == render(2)


@pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
@pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext not available")
def test_from_yaml_pdf_layout_fits_the_page(tmp_path):
    """F17 fallout (user report 2026-12-16): DejaVu renders wider than the
    former Helvetica core font. Both layout bugs it caused are pinned here
    against the real hana2 report YAML - rendered exactly like a
    re-render from a saved analysis (the single YAML-to-PDF path):

    - the 78mm title overlapped the cluster-name cell (fixed x=70); the
      header is measured now and the name sits in the gap before the date
    - 'Duplicate Primary Timeout:' exceeded the fixed 50mm label column
      and collided with its value; the column adapts to the longest
      label and values wrap instead of clipping at the margin
    """
    import subprocess

    out = tmp_path / "layout.pdf"
    generate_report_from_yaml(str(FIXTURE), output_path=str(out))
    text = subprocess.run(
        ["pdftotext", "-layout", str(out), "-"], capture_output=True, text=True, timeout=60
    ).stdout

    line = text.splitlines()[0]
    assert "SAP HANA Cluster Health Check Report" in line
    title_idx = line.find("Cluster:")
    assert title_idx > 0 and line[:title_idx].rstrip().endswith("Report"), (
        "the 78mm title must not run into the cluster name"
    )
    assert line[title_idx:].startswith("Cluster: hana2_cluster")

    assert "Duplicate Primary Timeout: 7200" in text, (
        "the longest label sits beside its value instead of colliding"
    )
