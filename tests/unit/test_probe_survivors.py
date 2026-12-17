"""Behavior tests for the probes that survived the full suite (S-2,
re-review 2026-12-17, section 4): deleting the guarded code kept every
test green. Each test below executes the guarded behavior directly.
"""

import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sap_cluster_checks.lib import menu
from sap_cluster_checks.report import sections as S


class TestMenuPdfPathClamp:
    def test_custom_name_cannot_escape_the_config_dir(self, tmp_path, monkeypatch):
        """M5: '../../x.pdf' used to escape config_dir - nothing fed a
        traversal name, so removing the clamp stayed green."""
        captured = {}
        monkeypatch.setattr(menu, "prompt_choice", lambda *a, **kw: "../../escape")
        monkeypatch.setattr(
            menu,
            "_render_pdf_from_saved_yaml",
            lambda ctx, pdf_file: captured.setdefault("path", pdf_file) and True,
        )
        cfg = tmp_path / "results"
        cfg.mkdir()
        ctx = SimpleNamespace(
            generate_pdf=True,
            verbose_pdf=False,
            health_check=SimpleNamespace(
                check_results=[object()], config_dir=cfg, access_config=None
            ),
        )

        action, _ = menu._menu_save_pdf(ctx)

        assert action == "exit"
        assert captured["path"] == cfg / "escape.pdf", "the name is clamped into config_dir"
        assert captured["path"].resolve().parent == cfg.resolve()


class TestCappedListBoundary:
    def _drawn(self, pdf):
        return "\n".join(
            a
            for c in pdf.mock_calls
            for a in list(c.args) + list(c.kwargs.values())
            if isinstance(a, str)
        )

    def test_exactly_cap_items_has_no_overflow_notice(self):
        pdf = MagicMock()
        S._capped_list(pdf, [f"item{i}" for i in range(5)], 5, "lines")
        out = self._drawn(pdf)
        assert "item4" in out
        assert "more" not in out

    def test_cap_plus_one_shows_the_overflow_and_hides_the_rest(self):
        pdf = MagicMock()
        S._capped_list(pdf, [f"item{i}" for i in range(6)], 5, "lines")
        out = self._drawn(pdf)
        assert "item4" in out
        assert "item5" not in out, "items beyond the cap are not printed"
        assert "... and 1 more lines" in out


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="poppler pdftotext not installed")
class TestPdfSecretRedaction:
    def test_rendered_pdf_text_carries_no_secret(self, tmp_path):
        """SEC-3 at the PDF seam: deleting the redaction in
        generate_health_check_report kept the suite green - no test
        read the rendered PDF. The secret goes in through results and
        cluster info; the PDF text must not contain it."""
        pytest.importorskip("fpdf")
        from sap_cluster_checks.report_generator import generate_health_check_report

        secret = "Sup3rS3cretFence"
        results = [
            {
                "check_id": "CHK_STONITH_CONFIG",
                "description": "STONITH",
                "status": "FAILED",
                "severity": "WARNING",
                "message": f"fence resource carries passwd={secret}",
                "node": "n1",
                "details": {"raw": f"password={secret}"},
            }
        ]
        summary = {
            "total": 1,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "errors": 0,
            "critical_count": 0,
            "warning_count": 1,
        }
        cluster_info = {
            "cluster_name": "lab",
            "nodes": ["n1"],
            "stonith_params": {"passwd": secret, "ip": "10.0.0.9"},
        }
        out = generate_health_check_report(
            results, summary, cluster_info, output_path=str(tmp_path / "r.pdf"), verbose=True
        )
        text = subprocess.run(
            ["pdftotext", "-layout", out, "-"], capture_output=True, text=True, check=True
        ).stdout
        assert "fence resource carries" in text, "the finding itself renders"
        assert secret not in text, "the PDF must not carry the credential"
