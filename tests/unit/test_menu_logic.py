"""Tests for the pure menu logic (humble-object extraction).

pdf_filename, first_cluster_name, and resolve_suggestion_topic are the
decision/naming half of the post-run menu, split from the input()/print()
shell so they can be tested without a terminal.
"""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from sap_cluster_checks.lib.menu import (
    MenuContext,
    first_cluster_name,
    normalize_menu_line,
    pdf_filename,
    resolve_suggestion_topic,
)


class TestPdfFilename:
    def test_pattern_with_fixed_timestamp(self):
        name = pdf_filename("s4doc", datetime(2026, 12, 8, 14, 23))
        assert name == "20261208_health_check_report_s4doc_1423.pdf"

    def test_special_characters_are_sanitized(self):
        # space, slash, and bang each become underscores (trailing _ plus
        # the timestamp separator gives the double underscore)
        name = pdf_filename("S4H R94B/Clu!", datetime(2026, 12, 8, 9, 5))
        assert name == "20261208_health_check_report_S4H_R94B_Clu__0905.pdf"

    def test_hyphens_and_alphanumerics_survive(self):
        name = pdf_filename("S4H-R94B-Clu", datetime(2026, 12, 8, 23, 59))
        assert name == "20261208_health_check_report_S4H-R94B-Clu_2359.pdf"

    def test_empty_and_none_become_unknown(self):
        for empty in ("", None, "(unknown)"):
            name = pdf_filename(empty, datetime(2026, 12, 8, 1, 2))
            assert name == "20261208_health_check_report_unknown_0102.pdf", empty


class TestFirstClusterName:
    def _hc(self, clusters):
        access_config = SimpleNamespace(clusters=clusters) if clusters is not None else None
        return SimpleNamespace(access_config=access_config)

    def test_first_real_cluster_name(self):
        assert first_cluster_name(self._hc({"s4_doc_clus": {}, "other": {}})) == "s4_doc_clus"

    def test_unknown_placeholder_is_skipped(self):
        assert first_cluster_name(self._hc({"(unknown)": {}, "real": {}})) == "real"

    def test_no_access_config(self):
        assert first_cluster_name(self._hc(None)) == "(unknown)"

    def test_empty_clusters(self):
        assert first_cluster_name(self._hc({})) == "(unknown)"


class TestResolveSuggestionTopic:
    def test_numeric_choices_map(self):
        assert resolve_suggestion_topic("1") == ["install"]
        assert resolve_suggestion_topic("5") == ["sap"]

    def test_named_topics_pass_through(self):
        assert resolve_suggestion_topic("pacemaker") == ["pacemaker"]

    def test_all_expands_to_every_topic(self):
        topics = resolve_suggestion_topic("a")
        assert topics == ["install", "access", "config", "pacemaker", "sap"]

    def test_back_variants_return_empty(self):
        for back in ("q", "back", ""):
            assert resolve_suggestion_topic(back) == []

    def test_unknown_returns_none(self):
        assert resolve_suggestion_topic("xyz") is None


class TestMenuContextDefaults:
    def test_defaults(self):
        ctx = MenuContext()
        assert ctx.health_check is None
        assert ctx.generate_pdf is False
        assert ctx.exit_code == 1
        assert ctx.new_check is None
        # no-op callables must be safely callable
        ctx.cleanup()
        ctx.open_pdf(Path("/tmp/x.pdf"))


class TestNormalizeMenuLine:
    def test_eof_quits_instead_of_defaulting(self):
        """Closed stdin (pipelines, CI) must quit, not spin on option 1."""
        assert normalize_menu_line("") == "q"

    def test_blank_line_quits(self):
        """Enter defaults to quit (finding 28): impatient Enter presses
        must not re-run the installation status in a loop."""
        assert normalize_menu_line("\n") == "q"

    def test_choice_is_stripped_and_lowered(self):
        assert normalize_menu_line("  Q \n") == "q"
        assert normalize_menu_line("3\n") == "3"
        assert normalize_menu_line(" P \n") == "p"


def test_menu_dispatch_p_saves_pdf_and_quits(tmp_path, monkeypatch, capsys):
    """C12 regression (review round 2): 'p' was shadowed by the custom-
    filename option ('5', 'p') and dead as save-and-quit; the 20s
    auto-save path returned 'p' and landed in the filename prompt
    instead. 'p' must now reach the save-and-quit branch; '5' keeps
    the custom-filename flow."""
    import sap_cluster_checks.lib.menu as menu_mod

    answers = iter(["p"])
    monkeypatch.setattr(menu_mod, "show_interactive_menu", lambda ctx: next(answers))
    ctx = SimpleNamespace(
        exit_code=0,
        generate_pdf=True,
        health_check=SimpleNamespace(check_results=[], config_dir=Path(tmp_path)),
        cleanup=lambda: None,
    )

    assert menu_mod.run_menu_loop(ctx) == 0
    out = capsys.readouterr().out
    assert "Goodbye!" in out
    # The '5' branch's results warning proves 'p' did NOT go there
    assert "No health check results available" not in out


def test_menu_dispatch_5_keeps_custom_filename_flow(tmp_path, monkeypatch, capsys):
    import sap_cluster_checks.lib.menu as menu_mod

    answers = iter(["5", "q"])
    monkeypatch.setattr(menu_mod, "show_interactive_menu", lambda ctx: next(answers))
    ctx = SimpleNamespace(
        exit_code=0,
        generate_pdf=True,
        health_check=SimpleNamespace(check_results=[], config_dir=Path(tmp_path)),
        cleanup=lambda: None,
    )

    menu_mod.run_menu_loop(ctx)
    out = capsys.readouterr().out
    assert "No health check results available" in out  # the 5 flow ran
