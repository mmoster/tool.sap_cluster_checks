"""report_generator facade edge paths and the standalone CLI.

The facade (find_analysis_yamls, generate_health_check_report,
generate_report_from_yaml, load_unified_yaml_report) is the single
YAML-to-PDF seam. The standalone entry
(python -m sap_cluster_checks.report_generator) is kept per maintainer
decision like the discovery CLI - these tests pin that it stays
working, including the -m invocation the epilog documents (running
the FILE directly breaks relative imports, the E8 rule).
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sap_cluster_checks import report_generator
from sap_cluster_checks.report_generator import (
    find_analysis_yamls,
    generate_health_check_report,
    generate_report_from_yaml,
    is_pdf_available,
    load_unified_yaml_report,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TestFindAnalysisYamls:
    def test_missing_directory_is_an_empty_list(self, tmp_path):
        # every caller treats "no reports yet" and "no directory" alike
        assert find_analysis_yamls(tmp_path / "does_not_exist") == []


class TestPdfAvailabilityGuard:
    def test_generate_report_without_fpdf2_is_a_clean_import_error(self, monkeypatch):
        # the guard must fire before any rendering work; the message
        # tells the user the exact fix
        monkeypatch.setattr(report_generator, "FPDF_AVAILABLE", False)
        with pytest.raises(ImportError) as exc:
            generate_health_check_report([], {}, {})
        assert "fpdf2" in str(exc.value)


class TestNonMappingYaml:
    def test_generate_report_from_yaml_rejects_non_mapping(self, tmp_path):
        # a YAML list is valid YAML but not a report: clean ValueError,
        # not an AttributeError deep in the renderer
        bad = tmp_path / "list.yaml"
        bad.write_text("- just\n- a list\n")
        with pytest.raises(ValueError) as exc:
            generate_report_from_yaml(str(bad))
        assert "mapping" in str(exc.value)

    def test_load_unified_yaml_report_rejects_non_mapping(self, tmp_path):
        bad = tmp_path / "list.yaml"
        bad.write_text("- just\n- a list\n")
        with pytest.raises(ValueError) as exc:
            load_unified_yaml_report(str(bad))
        assert "mapping" in str(exc.value)


class TestLegacyFormatLoading:
    def test_legacy_yaml_gets_minimal_cluster_info(self, tmp_path):
        # no version field -> the legacy branch must NOT treat unknown
        # keys as cluster data; it synthesizes the minimal info
        legacy = tmp_path / "legacy.yaml"
        legacy.write_text("results: [{check_id: CHK_X}]\nsummary: {total: 1}\n")
        results, summary, cluster_info, install_status = load_unified_yaml_report(str(legacy))
        assert results == [{"check_id": "CHK_X"}]
        assert summary == {"total": 1}
        assert cluster_info["cluster_name"] == "Unknown"
        assert cluster_info["nodes"] == []
        assert cluster_info["cluster_type"] == "Scale-Up"
        assert cluster_info["data_source"] == "Legacy YAML report"
        assert install_status is None


class TestStandaloneReportCli:
    def _fake_generate(self, monkeypatch, captured):
        def fake_generate(
            results, summary, cluster_info, output_path=None, install_status=None, verbose=False
        ):
            captured.update(
                results=results,
                summary=summary,
                cluster_info=cluster_info,
                install_status=install_status,
                output_path=output_path,
            )
            return output_path or "/tmp/out.pdf"

        monkeypatch.setattr(report_generator, "generate_health_check_report", fake_generate)

    def test_no_args_prints_help_and_exits_1(self, capsys):
        with pytest.raises(SystemExit) as exc:
            report_generator.main([])
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "usage:" in out.lower()
        assert "provide a YAML report file or use --demo" in out

    def test_yaml_report_applies_cluster_and_node_overrides(self, tmp_path, monkeypatch, capsys):
        report = tmp_path / "20260410_120000_clu.yaml"
        report.write_text(
            "version: 1.0.0\n"
            "results: []\n"
            "summary: {total: 3, passed: 1, failed: 2}\n"
            "cluster_name: clu1\n"
        )
        captured = {}
        self._fake_generate(monkeypatch, captured)

        report_generator.main([str(report), "--cluster", "Override", "--nodes", "n1", "n2"])

        assert captured["cluster_info"]["cluster_name"] == "Override"
        assert captured["cluster_info"]["nodes"] == ["n1", "n2"]
        out = capsys.readouterr().out
        assert "Loaded report from:" in out
        assert "3 total, 1 passed, 2 failed" in out

    def test_yaml_report_without_overrides_keeps_loaded_cluster(self, tmp_path, monkeypatch):
        report = tmp_path / "20260410_120000_clu.yaml"
        report.write_text("version: 1.0.0\nresults: []\nsummary: {}\ncluster_name: clu1\n")
        captured = {}
        self._fake_generate(monkeypatch, captured)

        report_generator.main([str(report)])

        assert captured["cluster_info"]["cluster_name"] == "clu1"
        assert "cluster_name" in captured["cluster_info"]
        assert captured["install_status"] is None

    @pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
    def test_demo_generates_a_real_pdf(self, tmp_path, capsys):
        out = tmp_path / "demo.pdf"
        report_generator.main(["--demo", "-o", str(out)])

        assert out.read_bytes()[:5] == b"%PDF-"
        console = capsys.readouterr().out
        assert "Generating demo PDF report" in console
        assert f"PDF report generated: {out}" in console

    @pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
    @pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext not available")
    def test_demo_pdf_is_self_consistent(self, tmp_path):
        """F18 (external audit 2026-12-16): the demo summary claimed
        failed: 2 while both demo findings are warning findings - the
        PDF printed 'Failed: 2' over an empty Failed Checks section
        next to 'No critical issues found', with a NEEDS ATTENTION
        verdict claiming 'installation complete' although the
        installation was never probed."""
        out = tmp_path / "demo.pdf"
        report_generator.main(["--demo", "-o", str(out)])
        text = subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, timeout=60
        ).stdout

        assert "Failed:\n\n0" in text, "both demo findings are warnings, not failures"
        assert "Warnings only, no critical issues" in text, (
            "the verdict must match the counts (it used to be NEEDS ATTENTION over Failed: 0)"
        )
        assert "installation complete" not in text, "the demo never probes the installation"

    @pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
    @pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext not available")
    def test_documentation_references_fit_the_page(self, tmp_path):
        """User report 2026-12-16 (F17 fallout): DejaVu renders wider
        than the former Helvetica core font - the fixed single-line
        cells let the titles run into the URL column and the long URLs
        clip at the right page margin. Every reference wraps now."""
        out = tmp_path / "demo.pdf"
        report_generator.main(["--demo", "-o", str(out)])
        text = subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, timeout=60
        ).stdout

        # Title and URL are separate lines (the title used to run into
        # the URL column: 'SAP HANA System Replicationhttps://...')
        assert "SAP HANA System Replication\nhttps://help.sap.com" in text
        # The long URLs wrap instead of clipping; pdftotext drops
        # off-page content, so a complete reassembled URL proves it fit
        joined = text.replace("\n", "")
        assert "6b94445c94ae495c83a19646e7c3fd56" in joined
        assert "multitarget_system_replication_for_disaster_recovery/" in joined

    @pytest.mark.skipif(not is_pdf_available(), reason="fpdf2 not installed")
    def test_module_invocation_demo_smoke(self, tmp_path):
        """The epilog documents 'python -m sap_cluster_checks.report_generator';
        the smoke run pins that the documented invocation really works
        (the old 'python report_generator.py' examples crashed on the
        relative imports)."""
        out = tmp_path / "smoke.pdf"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "sap_cluster_checks.report_generator",
                "--demo",
                "-o",
                str(out),
            ],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert out.read_bytes()[:5] == b"%PDF-"


class TestReportActionWithoutFpdf2:
    def test_report_action_without_fpdf2_exits_with_a_hint(self, tmp_path, monkeypatch, capsys):
        """Follow-up review (2026-12-17): '--report' without fpdf2
        crashed with a traceback - _action_report caught only
        FileNotFoundError/ValueError and the action table runs outside
        the run's error boundary. It exits 2 with an install hint."""
        import pytest

        from types import SimpleNamespace

        import sap_cluster_checks.report_generator as rg
        from sap_cluster_checks import cli

        def no_fpdf(*a, **kw):
            raise ImportError("PDF generation requires fpdf2. Install with: pip install fpdf2")

        monkeypatch.setattr(rg, "generate_report_from_yaml", no_fpdf)
        with pytest.raises(SystemExit) as exc:
            cli._action_report(SimpleNamespace(report=str(tmp_path / "r.yaml")), None)
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "fpdf2" in err
        assert "Traceback" not in err


class TestN8ReportOutputDefault:
    def test_re_render_lands_next_to_the_yaml(self, tmp_path):
        """N8 (follow-up review 2026-12-17): without -o the re-render
        wrote 'health_check_report_<ts>.pdf' into the CURRENT directory.
        It belongs next to the analysis YAML, named by the writer's
        scheme (cluster name + cluster_id)."""
        import glob

        from sap_cluster_checks.report_generator import generate_report_from_yaml

        src = tmp_path / "results"
        src.mkdir()
        yaml_file = src / "20261217_160728_hana2_cluster_hc_ee3fe9bd.yaml"
        yaml_file.write_text(
            "version: '2.0'\n"
            "cluster_name: hana2_cluster\n"
            "cluster_id: hana2_cluster-ee3fe9bd\n"
            "nodes: [hana-03]\n"
            "results: []\n"
            "summary: {total: 0, passed: 0, failed: 0, skipped: 0, errors: 0,"
            " critical_count: 0, warning_count: 0}\n"
        )
        out = generate_report_from_yaml(str(yaml_file))
        assert str(src) in str(out), "the PDF lands next to the input YAML"
        assert "_hc_ee3fe9bd.pdf" in str(out), "the writer's naming scheme applies"
        assert glob.glob(str(src / "*_health_check_report_*_hc_ee3fe9bd.pdf")), out

    def test_report_yaml_carries_the_cluster_id(self):
        """The analysis YAML stores cluster_id so a re-render (or any
        consumer) can reproduce the filename without guessing from the
        name."""
        from sap_cluster_checks.lib.cluster_report import ClusterReportData

        restored = ClusterReportData.from_dict(
            {"cluster_name": "hana2", "cluster_id": "hana2-ee3fe9bd"}
        )
        assert restored.cluster_id == "hana2-ee3fe9bd"
        assert restored.to_dict()["cluster_id"] == "hana2-ee3fe9bd"
