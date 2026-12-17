"""V5 --try-rule and V4 --dispatch-path (review plan): one rule YAML or
one manifest copy is exercised offline, the installation untouched."""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from sap_cluster_checks.lib import try_rule
from sap_cluster_checks.rules.engine import CheckStatus

RULES = Path(try_rule.REPO_ROOT) / "sap_cluster_checks" / "rules"
REPLICATION = RULES / "health_checks" / "CHK_REPLICATION_MODE.yaml"


def _cli(*args, stdin=None):
    return subprocess.run(
        [sys.executable, "-m", "sap_cluster_checks", *args],
        capture_output=True,
        text=True,
        input=stdin,
        cwd=try_rule.REPO_ROOT,
    )


class TestTryRule:
    def test_shipped_rule_cases_hold(self, capsys):
        assert try_rule.run_try_rule(str(REPLICATION)) == 0
        out = capsys.readouterr().out
        assert "3/3 cases as specified" in out

    def test_edited_copy_turns_a_case_red(self, tmp_path, capsys):
        data = yaml.safe_load(REPLICATION.read_text())
        for exp in data["validation_logic"]["expectations"]:
            if exp.get("severity") == "CRITICAL":
                exp["severity"] = "WARNING"
        copy = tmp_path / "CHK_REPLICATION_MODE.yaml"
        copy.write_text(yaml.safe_dump(data, sort_keys=False))
        assert try_rule.run_try_rule(str(copy)) == 1
        out = capsys.readouterr().out
        assert "FAIL async_mode_is_critical" in out
        assert "expected severity CRITICAL, got WARNING" in out

    def test_input_file_cases_resolve_from_the_fixtures(self, tmp_path, capsys):
        src = RULES / "health_checks" / "CHK_MAINTENANCE_MODE.yaml"
        copy = tmp_path / src.name
        copy.write_text(src.read_text())
        assert try_rule.run_try_rule(str(copy)) == 0

    def test_missing_fixture_is_a_failed_case(self, tmp_path, capsys):
        data = yaml.safe_load(REPLICATION.read_text())
        data["acceptance"] = [
            {"case": "x", "input_file": "nope.txt", "expect": {"status": "PASSED"}}
        ]
        copy = tmp_path / "r.yaml"
        copy.write_text(yaml.safe_dump(data))
        assert try_rule.run_try_rule(str(copy)) == 1
        assert "does not exist" in capsys.readouterr().out

    def test_rule_without_cases(self, tmp_path, capsys):
        data = yaml.safe_load(REPLICATION.read_text())
        data.pop("acceptance")
        copy = tmp_path / "r.yaml"
        copy.write_text(yaml.safe_dump(data))
        assert try_rule.run_try_rule(str(copy)) == 1
        assert "no acceptance cases" in capsys.readouterr().out

    def test_unreadable_and_schema_invalid_rules_exit_2(self, tmp_path, capsys):
        assert try_rule.run_try_rule(str(tmp_path / "missing.yaml")) == 2
        data = yaml.safe_load(REPLICATION.read_text())
        data["severity"] = "LOUD"
        bad = tmp_path / "bad.yaml"
        bad.write_text(yaml.safe_dump(data))
        pytest.importorskip("jsonschema")
        assert try_rule.run_try_rule(str(bad)) == 2
        assert "schema: INVALID" in capsys.readouterr().out

    def test_rule_input_file(self, tmp_path, capsys):
        f = tmp_path / "out.txt"
        f.write_text("hana-s4d_site_srmode=async\n")
        assert try_rule.run_try_rule(str(REPLICATION), str(f)) == 0
        out = capsys.readouterr().out
        assert "CHK_REPLICATION_MODE: FAILED (CRITICAL)" in out

    def test_case_mismatches_empty_when_case_holds(self):
        rule = try_rule.rule_from_yaml(yaml.safe_load(REPLICATION.read_text()))
        r = try_rule.run_rule_on_text(rule, "hana-s4d_site_srmode=sync\n")
        assert r.status == CheckStatus.PASSED
        assert try_rule.case_mismatches(r, {"status": "PASSED"}) == []
        assert try_rule.case_mismatches(r, {"status": "FAILED"})

    def test_cli_stdin(self):
        p = _cli("--try-rule", str(REPLICATION), "--rule-input", "-", stdin="x_srmode=async\n")
        assert p.returncode == 0, p.stderr
        assert "FAILED (CRITICAL)" in p.stdout

    def test_cli_rule_input_needs_try_rule(self):
        p = _cli("--rule-input", "x.txt")
        assert p.returncode == 2
        assert "--rule-input requires --try-rule" in p.stderr


class TestDispatchPath:
    def _copy_without_sbd_gate(self, tmp_path):
        d = yaml.safe_load((RULES / "check_dispatch.yaml").read_text())
        for ph in d["steps"]["pacemaker"]["phases"]:
            for c in ph["checks"]:
                if c["check_id"] == "CHK_SBD_WATCHDOG":
                    c.pop("gate", None)
        p = tmp_path / "dispatch.yaml"
        p.write_text(yaml.safe_dump(d, sort_keys=False))
        return p

    def test_health_check_uses_the_given_manifest(self, tmp_path):
        from sap_cluster_checks.cli import ClusterHealthCheck

        manifest = self._copy_without_sbd_gate(tmp_path)
        check = ClusterHealthCheck(config_dir=str(tmp_path / "out"), dispatch_path=str(manifest))
        gates = {
            c.check_id: c.gate
            for ph in check.dispatch.get_step("pacemaker").phases
            for c in ph.checks
        }
        assert gates["CHK_SBD_WATCHDOG"] is None

    def test_missing_manifest_names_the_path(self, tmp_path, capsys):
        from sap_cluster_checks.cli import ClusterHealthCheck

        with pytest.raises(SystemExit) as exc:
            ClusterHealthCheck(config_dir=str(tmp_path), dispatch_path=str(tmp_path / "no.yaml"))
        assert exc.value.code == 1
        assert "no.yaml not found" in capsys.readouterr().out

    def test_yaml_syntax_error_reports_the_position(self, tmp_path, capsys):
        """R1: a broken manifest used to be reported as 'not found'."""
        from sap_cluster_checks.cli import ClusterHealthCheck

        bad = tmp_path / "dispatch.yaml"
        bad.write_text("steps:\n  config:\n    phases: [\n")
        with pytest.raises(SystemExit):
            ClusterHealthCheck(config_dir=str(tmp_path / "out"), dispatch_path=str(bad))
        out = capsys.readouterr().out
        assert "cannot be read" in out
        assert "line" in out and "not found" not in out

    def test_describe_reads_the_given_manifest(self, tmp_path):
        d = yaml.safe_load((RULES / "check_dispatch.yaml").read_text())
        for ph in d["steps"]["pacemaker"]["phases"]:
            ph["checks"] = [c for c in ph["checks"] if c["check_id"] != "CHK_SBD_WATCHDOG"]
        manifest = tmp_path / "dispatch.yaml"
        manifest.write_text(yaml.safe_dump(d, sort_keys=False))
        repo = _cli("--describe", "CHK_SBD_WATCHDOG")
        copy = _cli("--describe", "CHK_SBD_WATCHDOG", "--dispatch-path", str(manifest))
        assert repo.returncode == copy.returncode == 0
        assert "not dispatched" not in repo.stdout
        assert "not dispatched" in copy.stdout


class TestTryRuleNeverExecutes:
    def test_no_subprocess_for_any_shipped_rule(self, monkeypatch, capsys):
        """--try-rule accepts YAML from anywhere; rule YAML is trusted by
        run_local_shell's contract, so try-rule must never execute a
        command - every shipped rule's cases run with subprocess and
        os.system disarmed."""
        import os
        import subprocess

        def boom(*a, **k):
            raise AssertionError(f"--try-rule executed a command: {a[:1]}")

        for name in ("run", "Popen", "check_output", "call"):
            monkeypatch.setattr(subprocess, name, boom)
        monkeypatch.setattr(os, "system", boom)
        for f in sorted((RULES / "health_checks").glob("CHK_*.yaml")):
            assert try_rule.run_try_rule(str(f)) == 0, f.name


class TestCaseMismatches:
    def _result(self, **kw):
        rule = try_rule.rule_from_yaml(yaml.safe_load(REPLICATION.read_text()))
        r = try_rule.run_rule_on_text(rule, "x_srmode=async\n")
        for k, v in kw.items():
            setattr(r, k, v)
        return r

    def test_each_expect_field_is_compared(self):
        r = self._result()
        assert try_rule.case_mismatches(r, {"status": "FAILED", "severity": "CRITICAL"}) == []
        problems = try_rule.case_mismatches(
            r,
            {
                "status": "FAILED",
                "severity": "INFO",
                "parsed": {"async_mode": "sync", "missing_key": 1},
                "message_contains": ["NOPE"],
                "not_message_contains": ["ASYNC"],
            },
        )
        joined = " | ".join(problems)
        assert "expected severity INFO" in joined
        assert "parsed['async_mode'] is 'async', expected 'sync'" in joined
        assert "lacks 'missing_key'" in joined
        assert "lacks 'NOPE'" in joined
        assert "must not contain 'ASYNC'" in joined


class TestSchemaAvailability:
    def test_skipped_without_jsonschema(self, monkeypatch, capsys):
        import builtins

        real_import = builtins.__import__

        def no_jsonschema(name, *a, **k):
            if name == "jsonschema":
                raise ImportError(name)
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", no_jsonschema)
        assert try_rule.run_try_rule(str(REPLICATION)) == 0
        assert "schema: skipped (jsonschema not installed)" in capsys.readouterr().out

    def test_skipped_without_schema_file(self, monkeypatch, tmp_path, capsys):
        pytest.importorskip("jsonschema")
        monkeypatch.setattr(try_rule, "SCHEMA_PATH", tmp_path / "none.json")
        assert try_rule.run_try_rule(str(REPLICATION)) == 0
        assert "not found" in capsys.readouterr().out


class TestF16TryRuleRunsTheRealLoader:
    """F-16: --try-rule mapped the YAML itself and OKed rules the real
    loader drops. The loader now decides (scratch rules dir); with the
    schema file absent (a wheel install), it is the only guard."""

    def _rule(self, tmp_path, body):
        p = tmp_path / "CHK_TRY.yaml"
        p.write_text(body)
        return str(p)

    PARSER = "parser:\n  type: regex\n  search_patterns:\n    - name: k\n      regex: 'k: (\\S+)'\n      group: 1\n"

    def test_rule_the_loader_drops_is_rejected(self, tmp_path, capsys, monkeypatch):
        import sap_cluster_checks.lib.try_rule as tr

        monkeypatch.setattr(tr, "SCHEMA_PATH", tmp_path / "no-schema.json")
        from sap_cluster_checks.lib.try_rule import run_try_rule

        path = self._rule(
            tmp_path,
            "check_id: CHK_TRY\ndescription: d\nversion: '1.0'\nseverity: WARNING\n"
            "enabled: true\nvalidation_logic:\n  scope: node\n"
            f"source_definitions:\n  live_cmd: /usr/bin/true\n{self.PARSER}",
        )
        assert run_try_rule(path) == 2
        out = capsys.readouterr().out
        assert "loader drops this rule" in out
        assert "empty expectations" in out

    def test_unknown_severity_is_rejected(self, tmp_path, capsys, monkeypatch):
        import sap_cluster_checks.lib.try_rule as tr

        monkeypatch.setattr(tr, "SCHEMA_PATH", tmp_path / "no-schema.json")
        from sap_cluster_checks.lib.try_rule import run_try_rule

        path = self._rule(
            tmp_path,
            "check_id: CHK_TRY\ndescription: d\nversion: '1.0'\nseverity: FATAL\n"
            "enabled: true\nvalidation_logic:\n  scope: node\n"
            "  expectations:\n    - key: k\n      operator: exists\n"
            f"source_definitions:\n  live_cmd: /usr/bin/true\n{self.PARSER}",
        )
        assert run_try_rule(path) == 2
        assert "unknown severity" in capsys.readouterr().out

    def test_loadable_rule_still_runs_its_cases(self, tmp_path, capsys):
        from sap_cluster_checks.lib.try_rule import run_try_rule

        path = self._rule(
            tmp_path,
            "check_id: CHK_TRY\ndescription: d\nversion: '1.0'\nseverity: WARNING\n"
            "enabled: true\noptional: false\n"
            "validation_logic:\n  scope: node\n"
            "  expectations:\n    - key: k\n      operator: exists\n"
            f"source_definitions:\n  live_cmd: /usr/bin/true\n{self.PARSER}"
            "acceptance:\n  - case: holds\n    input: 'k: yes'\n    expect:\n"
            "      status: PASSED\n      parsed:\n        k: 'yes'\n",
        )
        assert run_try_rule(path) == 0
        assert "1/1 cases as specified" in capsys.readouterr().out
