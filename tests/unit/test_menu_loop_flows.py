"""Menu loop flow coverage (improvements plan rev 4, P2 round 2).

run_menu_loop drove every real run's tail (the replays exit through it)
but only through the auto-quit path: 129 statements - the rerun, the
different-hosts factory+temp-file flow, config view, the custom-PDF
branch, suggestions, the confirmed delete - had no direct tests. These
script the menu with scripted stdin like the interactive flows.
"""

import builtins
from pathlib import Path as _P
from types import SimpleNamespace


from sap_cluster_checks.lib.menu import MenuContext, run_menu_loop


def _input(monkeypatch, answers):
    it = iter(answers)
    monkeypatch.setattr(builtins, "input", lambda *a, **kw: next(it))


def _ctx(check, **over):
    ctx = MenuContext()
    ctx.health_check = check
    ctx.config_dir = check.config_dir if hasattr(check, "config_dir") else None
    ctx.generate_pdf = over.pop("generate_pdf", False)
    ctx.skip_steps = over.pop("skip_steps", [])
    ctx.exit_code = over.pop("exit_code", 1)
    ctx.new_check = over.pop("new_check", None)
    for k, v in over.items():
        setattr(ctx, k, v)
    return ctx


class _FakeCheck:
    def __init__(self, tmp_path, results=None, config_dir=None, cluster=None):
        self.config_dir = config_dir or tmp_path
        self.check_results = results or []
        self.call_log = []
        self._get_rhel_major = lambda: 9
        self.access_config = (
            SimpleNamespace(clusters={cluster: None} if cluster else {})
            if cluster is not None
            else None
        )

    def run_all_checks(self, force_rediscover=False, skip_steps=None):
        self.call_log.append(("run_all_checks", force_rediscover, list(skip_steps or [])))
        return 0

    def print_dynamic_install_guide(self):
        self.call_log.append(("install_guide",))


class TestMenuLoopBranches:
    def test_invalid_choice_then_quit(self, tmp_path, monkeypatch, capsys):
        # show_interactive_menu reads via select on real stdin - under
        # pytest it degrades to 'q' (UnsupportedOperation path). To
        # drive choices deterministically we patch the chooser itself.
        choices = iter(["x", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu",
            lambda ctx: next(choices),
        )
        ctx = _ctx(_FakeCheck(tmp_path))
        code = run_menu_loop(ctx)
        out = capsys.readouterr().out
        assert "Invalid choice: x" in out
        assert code == ctx.exit_code

    def test_choice_1_shows_install_guide(self, tmp_path, monkeypatch, capsys):
        choices = iter(["1", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        check = _FakeCheck(tmp_path)
        run_menu_loop(_ctx(check))
        assert ("install_guide",) in check.call_log

    def test_choice_2_reruns_and_adopts_new_exit_code(self, tmp_path, monkeypatch, capsys):
        choices = iter(["2", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        check = _FakeCheck(tmp_path)
        ctx = _ctx(check, exit_code=1)
        code = run_menu_loop(ctx)
        assert ("run_all_checks", False, []) in check.call_log
        assert code == 0, "the rerun's exit code wins"

    def test_choice_3_uses_factory_and_cleans_temp_hosts_file(self, tmp_path, monkeypatch, capsys):
        choices = iter(["3", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, ["new-01 new-02"])

        factory_calls = []
        contents_at_factory = []

        def factory(hosts_file):
            factory_calls.append(hosts_file)
            contents_at_factory.append(_P(hosts_file).read_text())
            spawned = _FakeCheck(tmp_path, cluster="clu1")
            spawned.hosts_file = hosts_file
            return spawned

        ctx = _ctx(_FakeCheck(tmp_path), new_check=factory)
        run_menu_loop(ctx)

        assert len(factory_calls) == 1, "the menu builds ONE new check"
        assert factory_calls[0].endswith(".txt"), "hosts go through a temp file"
        assert contents_at_factory == ["new-01\nnew-02"], (
            "the temp hosts file carries the typed hosts (no trailing newline)"
        )
        assert not _P(factory_calls[0]).exists(), (
            "the temp hosts file is deleted after use (the E4 wiring)"
        )
        out = capsys.readouterr().out
        assert "new-01, new-02" in out

    def test_choice_3_empty_hosts_cancels(self, tmp_path, monkeypatch, capsys):
        choices = iter(["3", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, [""])
        factory_calls = []

        ctx = _ctx(_FakeCheck(tmp_path), new_check=lambda hf: factory_calls.append(hf))
        run_menu_loop(ctx)
        assert not factory_calls, "no hosts typed -> no new check built"

    def test_choice_4_shows_config(self, tmp_path, monkeypatch, capsys):
        choices = iter(["4", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text("clusters: {}\n")
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert "Configuration" in capsys.readouterr().out

    def test_choice_5_without_pdf_capability_is_info_and_loops(self, tmp_path, monkeypatch, capsys):
        choices = iter(["5", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        run_menu_loop(_ctx(_FakeCheck(tmp_path), generate_pdf=False))
        assert "not available (fpdf2 not installed)" in capsys.readouterr().out

    def test_choice_5_with_pdf_renders_custom_name(self, tmp_path, monkeypatch, capsys):
        choices = iter(["5"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, ["my-report"])
        rendered = []

        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu._render_pdf_from_saved_yaml",
            lambda ctx, pdf_file: rendered.append(pdf_file) or True,
        )
        check = _FakeCheck(tmp_path, results=[SimpleNamespace()])
        run_menu_loop(_ctx(check, generate_pdf=True))
        assert rendered[0].name == "my-report.pdf", "custom name gains .pdf"
        assert rendered[0].parent == tmp_path
        assert "Goodbye" in capsys.readouterr().out

    def test_choice_5_enter_keeps_default_path(self, tmp_path, monkeypatch, capsys):
        choices = iter(["5"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, [""])
        rendered = []
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu._render_pdf_from_saved_yaml",
            lambda ctx, pdf_file: rendered.append(pdf_file) or True,
        )
        check = _FakeCheck(tmp_path, results=[SimpleNamespace()])
        run_menu_loop(_ctx(check, generate_pdf=True))
        out = capsys.readouterr().out
        assert "Default filename:" in out

    def test_choice_6_unknown_topic_of_letters(self, tmp_path, monkeypatch, capsys):
        choices = iter(["6", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, ["zzz-unknown"])
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert "Unknown topic" in capsys.readouterr().out

    def test_choice_7_confirmed_delete_removes_config(self, tmp_path, monkeypatch, capsys):
        choices = iter(["7", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, ["y"])
        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text("clusters: {}")
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert not config_file.exists()
        assert "Configuration deleted" in capsys.readouterr().out

    def test_choice_7_declined_keeps_config(self, tmp_path, monkeypatch, capsys):
        choices = iter(["7", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        _input(monkeypatch, [""])
        config_file = tmp_path / "cluster_access_config.yaml"
        config_file.write_text("clusters: {}")
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert config_file.exists()
        assert "Cancelled" in capsys.readouterr().out

    def test_choice_7_without_config_file(self, tmp_path, monkeypatch, capsys):
        choices = iter(["7", "q"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        run_menu_loop(_ctx(_FakeCheck(tmp_path)))
        assert "No configuration file found" in capsys.readouterr().out

    def test_choice_p_saves_and_quits(self, tmp_path, monkeypatch, capsys):
        choices = iter(["p"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        opened = []
        rendered = []
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu._render_pdf_from_saved_yaml",
            lambda ctx, pdf_file: rendered.append(pdf_file) or True,
        )
        check = _FakeCheck(tmp_path, results=[SimpleNamespace()])
        ctx = _ctx(check, generate_pdf=True)
        ctx.open_pdf = lambda pdf: opened.append(pdf)
        run_menu_loop(ctx)
        assert rendered, "the PDF renders from the saved YAML"
        assert opened, "the opener is told about the file"
        assert "Goodbye" in capsys.readouterr().out

    def test_choice_p_without_results_quits_without_pdf(self, tmp_path, monkeypatch, capsys):
        choices = iter(["p"])
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu.show_interactive_menu", lambda ctx: next(choices)
        )
        rendered = []
        monkeypatch.setattr(
            "sap_cluster_checks.lib.menu._render_pdf_from_saved_yaml",
            lambda ctx, pdf_file: rendered.append(pdf_file) or True,
        )
        check = _FakeCheck(tmp_path, results=[])
        run_menu_loop(_ctx(check, generate_pdf=True))
        assert not rendered, "no check results -> no PDF attempt (finding 29)"


class TestMenuChooserUnderSelect:
    def test_chooser_degrades_to_quit_on_pseudoterminal(self, tmp_path, capsys):
        # pytest's captured stdin is a pseudofile select() cannot handle:
        # the chooser's documented fallback is 'q' (ValueError/OSError)
        from sap_cluster_checks.lib.menu import show_interactive_menu

        assert show_interactive_menu(_ctx(_FakeCheck(tmp_path))) == "q"
