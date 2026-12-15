"""Remaining menu branches (coverage round 6).

The timed chooser (select on stdin), the real PDF render from the saved
report YAML, and the Ctrl-D / error exits of the menu options - each a
path a user can hit at the end of every interactive run.
"""

import builtins
import io
import sys
from types import SimpleNamespace

import sap_cluster_checks.lib.menu as menu_mod
from sap_cluster_checks.lib.menu import MenuContext, run_menu_loop

from test_menu_loop_flows import _ctx, _FakeCheck, _input


def _choices(monkeypatch, *seq):
    it = iter(seq)
    monkeypatch.setattr(menu_mod, "show_interactive_menu", lambda ctx: next(it))


def _eof(monkeypatch):
    def raise_eof(*a, **kw):
        raise EOFError

    monkeypatch.setattr(builtins, "input", raise_eof)


class TestTimedChooser:
    def _menu(self, monkeypatch, ready, line="", generate_pdf=False):
        monkeypatch.setattr(
            "select.select", lambda r, w, x, t: ([sys.stdin] if ready else [], [], [])
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(line))
        ctx = MenuContext()
        ctx.generate_pdf = generate_pdf
        return menu_mod.show_interactive_menu(ctx)

    def test_typed_choice_is_read(self, monkeypatch):
        assert self._menu(monkeypatch, ready=True, line=" 4 \n") == "4"

    def test_timeout_without_pdf_quits(self, monkeypatch, capsys):
        assert self._menu(monkeypatch, ready=False) == "q"
        out = capsys.readouterr().out
        assert "(5) Save PDF report (requires fpdf2)" in out
        assert "No response, exiting." in out

    def test_timeout_with_pdf_saves_and_quits(self, monkeypatch, capsys):
        assert self._menu(monkeypatch, ready=False, generate_pdf=True) == "p"
        assert "No response, saving PDF and exiting." in capsys.readouterr().out


class TestRenderFromSavedYaml:
    def test_missing_report_yaml_is_an_error(self, capsys):
        ctx = SimpleNamespace(
            health_check=SimpleNamespace(last_report_yaml=None), verbose_pdf=False
        )
        assert menu_mod._render_pdf_from_saved_yaml(ctx, "/tmp/x.pdf") is False
        assert "No report YAML from this run" in capsys.readouterr().out

    def test_renders_through_the_single_yaml_path(self, monkeypatch, tmp_path):
        seen = {}

        def fake_render(yaml_path, output_path=None, verbose=False):
            seen.update(yaml=yaml_path, out=output_path, verbose=verbose)

        monkeypatch.setattr(
            "sap_cluster_checks.report_generator.generate_report_from_yaml", fake_render
        )
        ctx = SimpleNamespace(
            health_check=SimpleNamespace(last_report_yaml=tmp_path / "r.yaml"), verbose_pdf=True
        )
        assert menu_mod._render_pdf_from_saved_yaml(ctx, tmp_path / "r.pdf") is True
        assert seen == {
            "yaml": str(tmp_path / "r.yaml"),
            "out": str(tmp_path / "r.pdf"),
            "verbose": True,
        }


class TestPdfOptionFailures:
    def _run_5(self, monkeypatch, tmp_path, render):
        _choices(monkeypatch, "5", "q")
        _input(monkeypatch, ["name"])
        monkeypatch.setattr(menu_mod, "_render_pdf_from_saved_yaml", render)
        run_menu_loop(_ctx(_FakeCheck(tmp_path, results=[SimpleNamespace()]), generate_pdf=True))

    def test_missing_fpdf2(self, monkeypatch, tmp_path, capsys):
        def no_fpdf(ctx, f):
            raise ImportError("fpdf")

        self._run_5(monkeypatch, tmp_path, no_fpdf)
        assert "PDF generation requires fpdf2" in capsys.readouterr().out

    def test_render_failure(self, monkeypatch, tmp_path, capsys):
        def boom(ctx, f):
            raise RuntimeError("disk full")

        self._run_5(monkeypatch, tmp_path, boom)
        assert "PDF generation failed: disk full" in capsys.readouterr().out

    def test_ctrl_d_at_the_filename_prompt(self, monkeypatch, tmp_path, capsys):
        _choices(monkeypatch, "5", "q")
        _eof(monkeypatch)
        run_menu_loop(_ctx(_FakeCheck(tmp_path, results=[SimpleNamespace()]), generate_pdf=True))
        assert "Cancelled." in capsys.readouterr().out

    def test_save_and_quit_render_failure_still_quits(self, monkeypatch, tmp_path, capsys):
        _choices(monkeypatch, "p")

        def boom(ctx, f):
            raise RuntimeError("no yaml")

        monkeypatch.setattr(menu_mod, "_render_pdf_from_saved_yaml", boom)
        run_menu_loop(_ctx(_FakeCheck(tmp_path, results=[SimpleNamespace()]), generate_pdf=True))
        out = capsys.readouterr().out
        assert "Could not save PDF: no yaml" in out
        assert "Goodbye!" in out


class TestCtrlDAndErrorExits:
    def test_different_hosts_ctrl_d(self, monkeypatch, tmp_path, capsys):
        _choices(monkeypatch, "3", "q")
        _eof(monkeypatch)
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert "Cancelled." in capsys.readouterr().out

    def test_temp_hosts_file_removal_failure_is_not_fatal(self, monkeypatch, tmp_path):
        _choices(monkeypatch, "3", "q")
        _input(monkeypatch, ["new-01"])

        def failing_unlink(path):
            raise PermissionError("busy")

        monkeypatch.setattr(menu_mod.os, "unlink", failing_unlink)
        ctx = _ctx(_FakeCheck(tmp_path), new_check=lambda hosts: _FakeCheck(tmp_path))
        assert run_menu_loop(ctx) == 0, "the rerun's exit code survives the cleanup failure"

    def test_suggestion_topic_is_printed(self, monkeypatch, tmp_path):
        _choices(monkeypatch, "6", "q")
        _input(monkeypatch, ["1"])
        printed = []
        monkeypatch.setattr(
            "sap_cluster_checks.lib.installation.print_suggestions",
            lambda t, rhel: printed.append((t, rhel)),
        )
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert printed and printed[0][1] == 9

    def test_suggestions_ctrl_d(self, monkeypatch, tmp_path, capsys):
        _choices(monkeypatch, "6", "q")
        _eof(monkeypatch)
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert "Unknown topic" not in capsys.readouterr().out

    def test_reset_config_ctrl_d_keeps_the_file(self, monkeypatch, tmp_path, capsys):
        _choices(monkeypatch, "7", "q")
        _eof(monkeypatch)
        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text("clusters: {}")
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert config_file.exists()
        assert "Cancelled." in capsys.readouterr().out
