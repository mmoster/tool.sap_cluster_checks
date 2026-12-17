"""--describe: in-tool documentation.

The documentation renders from the installed rule YAMLs at runtime, so
these tests pin the contract against the shipped rule set: the
overview lists every dispatched check grouped by step, a check detail
shows commands/validation/remediation, topics cover cron and
sosreports (incl. -F/-R), and unknown targets exit 1 with a hint.
"""

import pytest

from sap_cluster_checks.lib.describe import run_describe
from sap_cluster_checks.cli import ClusterHealthCheck

RULES_PATH = ClusterHealthCheck.DEFAULT_RULES_PATH


class TestOverview:
    def test_lists_all_checks_grouped_by_step(self, capsys):
        assert run_describe([], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "31 checks, rendered from the installed rule set" in out
        for step in ("Cluster Configuration", "Pacemaker/Corosync", "SAP-Specific"):
            assert step in out, f"step group {step} missing"
        # every rule file must appear
        from pathlib import Path

        for rule_file in Path(RULES_PATH).glob("CHK_*.yaml"):
            assert rule_file.stem in out, f"{rule_file.stem} missing from the overview"

    def test_lists_available_topics(self, capsys):
        run_describe([], RULES_PATH)
        out = capsys.readouterr().out
        assert "cron, sosreports" in out


class TestCheckDetail:
    def test_full_detail_for_a_rule_with_remediation(self, capsys):
        assert run_describe(["CHK_MAINTENANCE_MODE"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "CHK_MAINTENANCE_MODE" in out
        assert "Detect cluster or node maintenance mode" in out
        assert "Severity:   WARNING" in out
        assert "crm_attribute" in out, "live command documented"
        assert "pcs -f {file} property config" in out, "sosreport command documented"
        assert "cluster_maintenance not_exists" in out, "expectation documented"
        assert "Remediation:" in out
        assert "maintenance-mode=false" in out

    def test_informational_check_has_no_remediation_line(self, capsys):
        assert run_describe(["CHK_CLUSTER_TYPE"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "Remediation:" not in out, "optional field: INFO checks carry none"


class TestAcceptanceRendering:
    """Maintainer decision 2026-12-15: --describe <CHECK_ID> shows the
    acceptance cases, so spec and evidence are visible by running the
    tool - no file or AI tool needed to review a rule."""

    def test_acceptance_cases_are_listed_with_outcomes(self, capsys):
        assert run_describe(["CHK_CLUSTER_QUORUM"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "Acceptance cases" in out
        assert "tests/rules/test_acceptance.py" in out
        assert "quorate_hana2" in out
        assert "-> PASSED" in out
        assert "no_quorum" in out
        assert "-> FAILED" in out
        assert "message contains" in out

    def test_every_rule_renders_its_acceptance(self, capsys):
        # the acceptance gate is active: every enabled rule carries
        # cases, and every detail render must show them
        from pathlib import Path

        for rule_file in sorted(Path(RULES_PATH).glob("CHK_*.yaml")):
            capsys.readouterr()
            assert run_describe([rule_file.stem], RULES_PATH) == 0
            out = capsys.readouterr().out
            assert "Acceptance cases" in out, f"{rule_file.stem} renders no acceptance section"


class TestTopics:
    def test_cron_topic(self, capsys):
        assert run_describe(["cron"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "--cron" in out
        assert "Changes since last run" in out
        assert "30 6 * * *" in out, "carries the crontab example"
        assert "Updates are ALWAYS manual" in out

    def test_sosreports_topic_covers_minus_f_and_minus_r(self, capsys):
        assert run_describe(["sosreports"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "-s /path/to/sosreports" in out
        assert "-F clu1" in out, "-F (fetch) is documented"
        assert "-R hana-04" in out, "-R (collect) is documented"
        assert "untrusted input" in out, "the archive-safety note stays"

    def test_update_topic_covers_update_and_fallback(self, capsys):
        assert run_describe(["update"], RULES_PATH) == 0
        out = capsys.readouterr().out
        assert "sap-hc --update" in out, "the primary upgrade path"
        assert "--yes" in out, "the scripted variant is documented"
        assert "never runs automatically" in out, "the security framing stays"
        assert "FALLBACK" in out, "the v2-era manual procedure is included"
        assert "git merge --ff-only" in out
        assert "pip install -e ." in out, "the console-script regeneration"
        assert "tool.sap_cluster_checks" in out, "the v3 breaking change explained"


class TestUnknownTarget:
    def test_unknown_exits_one_with_hint(self, capsys):
        assert run_describe(["CHK_DOES_NOT_EXIST"], RULES_PATH) == 1
        err = capsys.readouterr().err
        assert "unknown check" in err
        assert "cron, sosreports" in err

    def test_unknown_topic_exits_one_with_hint(self, capsys):
        assert run_describe(["gibtsnicht"], RULES_PATH) == 1
        err = capsys.readouterr().err
        assert "unknown check or topic" in err
        assert "cron, sosreports" in err


class TestCliIntegration:
    def _run(self, monkeypatch, argv):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys_module(), "argv", ["p", *argv])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        return exc.value.code

    def test_bare_describe_does_not_open_the_interactive_menu(self, monkeypatch):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--describe"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0

    def test_describe_check_via_cli(self, monkeypatch):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--describe", "CHK_STONITH_CONFIG"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0

    def test_describe_unknown_via_cli(self, monkeypatch, capsys):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--describe", "nope"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1


def sys_module():
    import sys

    return sys


class TestF9CheckGates:
    def test_per_check_gate_is_shown(self, capsys):
        """F-9 (re-review 2026-12-17): only PHASE gates were shown - the
        per-check gate of CHK_SBD_WATCHDOG (sbd_fencing_in_use) never
        appeared, so --describe presented a gated check as ungated."""
        assert run_describe(["CHK_SBD_WATCHDOG"], RULES_PATH) == 0
        filters = [ln for ln in capsys.readouterr().out.splitlines() if "Filters:" in ln]
        assert filters and "check gate: sbd_fencing_in_use" in filters[0]

    def test_broken_manifest_is_reported(self, tmp_path, capsys):
        """F-9: a manifest that fails to load made every check 'not
        dispatched' without a reason - the load_error is printed."""
        broken = tmp_path / "check_dispatch.yaml"
        broken.write_text("{unclosed: [")
        run_describe(["CHK_SBD_WATCHDOG"], RULES_PATH, str(broken))
        err = capsys.readouterr().err
        assert "dispatch manifest not loaded" in err
